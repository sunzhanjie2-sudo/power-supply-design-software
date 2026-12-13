"""Run a two-pulse, warm-initialized QR stress bench using exported device models."""

import json
from pathlib import Path
import math
import re

import numpy as np
from scipy.signal import find_peaks

from calculation_scheduler import CalculationCancelled
from engineering_acceptance import input_fingerprint
from qr_bias import auxiliary_export, rectifier_probes
from qr_stress_evidence import _edges, comparison_row, observe_edge
from spice_boundary import endpoint_cases
from spice_export import project_files
from spice_runtime import TransientRaw, _run, find_ltspice, read_log
from spice_white_box import prepare as white_box_probes
from switching_stress import QR_GATE_COMMAND_RISE_S


SCHEMA = 'powerdesign-qr-stress-bench-1'
SCOPE = ('额定设计点的开环双脉冲。预充输出电容和 RCD，先通过单脉冲识别实际退磁与自然谷底，'
         '再复现该谷底开通；固定计算周期的开通结果单列。磁件、寄生、吸收及器件库沿用正式电路。')
_SCHEDULED_SCOPE = '按计算周期命令开通的双脉冲观察，适用于定位谷底时序导致的额外应力。'
_RISE_S = QR_GATE_COMMAND_RISE_S
_STEP_S = 2e-9


def _positive(value, name):
    if not isinstance(value,(int,float)) or not math.isfinite(value) or value <= 0:
        raise ValueError('开关应力台架缺少有效 '+name)
    return float(value)


def _fixture(files, case, *, free_ring=False, valley_time_s=None):
    """Keep the shared stage and replace Q1's driver with a frozen test excitation."""
    files = dict(files)
    meta = json.loads(files['manifest.json'])
    probes = {row['ref']:row for row in white_box_probes(files,case,vendor_models=meta.get('vendor_models'))
              if not row.get('startup_only')}
    result = case['result']
    op = result['op']
    ton = _positive(op.get('T_on'),'计算导通时间')
    period = _positive(op.get('Ts'),'计算周期')
    demag = _positive(op.get('T_demag'),'计算退磁时间')
    if period <= ton+_RISE_S or min(ton,demag) <= 20*_STEP_S:
        raise ValueError('计算周期无法分离两个受控换流窗口')
    first_on = 100e-9
    turnoff = first_on+ton
    scheduled = first_on+period
    turnon = scheduled if valley_time_s is None else valley_time_s
    if turnon <= turnoff+_RISE_S:
        raise ValueError('应力台架第二脉冲到达时间早于第一个脉冲关断')
    # Observe the early peak, then leave the second pulse on long enough for
    # a separate settled-platform test. A moving platform is kept as missing.
    hold = min(3e-6,ton*.8)
    natural_delay = max(_STEP_S, float(op.get('T_ring') or 0.))
    if free_ring:
        ring = float((op.get('qr_coupled_model') or {}).get('first_valley_delay_s') or natural_delay)
        finish = scheduled + max(5e-6, 3*ring)
        kind = 'free_ring_single_pulse'
        scope = '单脉冲自由振铃，确认退磁后自然谷底。'
    else:
        finish = turnon+hold
        kind = 'valley_aligned_two_pulse' if valley_time_s is not None else 'forced_gate_two_pulse'
        scope = SCOPE if valley_time_s is not None else _SCHEDULED_SCOPE
    clamp = _positive(op.get('V_sw_recommended') or op.get('V_sw_max'),'初始 RCD 节点电压')
    bus = _positive(op.get('V_in_bus',case['voltage']),'母线初始电压')
    outputs = result.get('outputs') or [result]
    caps = {f'cap{i}': _positive(rail['op'].get('V_out_cap',rail['op'].get('V_out')),'初始输出电压')
            for i,rail in enumerate(outputs,1)}
    temperature = 27.
    metadata = dict(scope=scope,kind=kind,temperature_C=temperature,
                    switch_on_s=first_on,mos_turnoff_s=turnoff,scheduled_turn_on_s=scheduled,
                    rectifier_turnoff_s=None if free_ring else turnon,
                    rise_s=_RISE_S,end_s=finish,maximum_step_s=_STEP_S,
                    plateau_windows_s={'Q1':[turnoff+.18*demag,turnoff+.30*demag],
                                       'rectifier':[finish-min(2e-7,(finish-turnon)/4),finish]},
                    init_voltages_V={'vin_bus':bus,'clamp':clamp,**caps},
                    clamp_initialization='V_sw_recommended / V_sw_max from the same rated design point',
                    controller='fixed_external_gate_pulses',gate_driver_ohm=meta['resolved_controller']['RDRV'],
                    expected_mos_turnoff_A=op.get('I_sw_off',op.get('I_sw_pk')))
    params = files['design_params.inc'].decode('ascii')
    params = re.sub(r'(?m)^\.step [^\r\n]*','',params)
    params = re.sub(r'(?m)^\.param VIN=[^\r\n]*',f'.param VIN={case["voltage"]:.12g}',params)
    files['design_params.inc'] = params.encode('ascii')
    stage = files['power_stage.inc'].decode('ascii')
    stage, replaced = re.subn(r'(?m)^(?:XU_CTRL|XZCD) [^\r\n]*\n','',stage)
    if replaced!=2:
        raise ValueError('应力台架未找到唯一的控制器及 ZCD 电路')
    files['power_stage.inc'] = stage.encode('ascii')
    states = ' '.join(f'V({node})={voltage:.12g}' for node,voltage in metadata['init_voltages_V'].items())
    gate = (f'VBENCH gd sense PWL(0 0 {first_on:.12g} 0 {first_on+_RISE_S:.12g} {{VG}} '
            f'{turnoff:.12g} {{VG}} {turnoff+_RISE_S:.12g} 0')
    if not free_ring:
        gate += f' {turnon:.12g} 0 {turnon+_RISE_S:.12g} {{VG}}'
    gate += ')'
    signals = ['V(drain)','V(sense)','V(gate)','V(clamp)','V(vin_bus)','I(LP)']
    for i in range(1,len(outputs)+1):
        signals.extend((f'V(cap{i})',f'V(rect{i})',f'I(LS{i})'))
        cathode, anode = rectifier_probes(i, probes.get(f'D_O{i}'), auxiliary=auxiliary_export(meta))
        for terminal in (cathode, anode):
            if terminal not in (f'v(cap{i})', f'v(rect{i})'):
                signals.append(terminal)
        trace = (meta.get('current_observation',{}).get('outputs',{}).get(f'OUT{i}',{}).get('rectifier_terminal'))
        if trace:signals.append(trace)
    qtrace = meta.get('current_observation',{}).get('mos_terminal')
    if qtrace:signals.append(qtrace)
    cards = ['* Forced gate two-pulse device stress bench.',
             '.options threads=1 plotwinsize=0 method=gear reltol=.003 abstol=2e-9 vntol=30u',
             f'.temp {temperature:g}', '.ic '+states,gate,'RBENCH gd gate {RDRV}',
             f'.tran 0 {finish:.12g} 0 {_STEP_S:.12g} uic','.save '+' '.join(signals)]
    files['analysis.inc'] = ('\n'.join(cards)+'\n').encode('ascii')
    # Only the CIR entry corresponds to this special test. Its copied library
    # files retain the byte identities of the normal export.
    files = {name:content for name,content in files.items() if name.endswith(('.cir','.inc','.lib'))}
    files['manifest.json'] = (json.dumps(dict(setup=metadata,vendor_models=meta.get('vendor_models',{})),
                                        ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    return files, metadata, probes, meta


def _find_valley(raw, case, setup, meta):
    """Identify the requested natural trough after the measured transfer interval."""
    result = case['result']
    op = result['op']
    coupled = op.get('qr_coupled_model') or {}
    index = int(coupled.get('valley_index') or 1)
    timing = dict(status='谷底待确认', requested_index=index,
                  scheduled_turn_on_s=setup['scheduled_turn_on_s'])
    time = raw.time
    sense = raw.trace('v(sense)')
    vds = raw.trace('v(drain)')-sense
    vgs = raw.trace('v(gate)')-sense
    drive = _positive(meta['resolved_controller']['VG'],'门极驱动幅值')
    if (len(time)<12 or time[-1]<setup['end_s']-2*_STEP_S or
            not np.isfinite(time).all() or not np.isfinite(vds).all() or not np.isfinite(vgs).all() or
            np.any(np.diff(time)<0)):
        return dict(timing,reason='单脉冲自由振铃波形不完整')
    transitions = np.flatnonzero(vgs>=.5*drive)
    if not transitions.size or transitions[-1]>=len(time)-1:
        return dict(timing,reason='未确认第一脉冲的门极开通及关断')
    first, last = int(transitions[0]), int(transitions[-1])
    if np.any(vgs[first:last+1]<.5*drive):
        return dict(timing,reason='单脉冲波形存在额外的门极切换')
    off = float(np.interp(.5*drive, [vgs[last+1],vgs[last]], [time[last+1],time[last]]))
    windings = len(result.get('outputs') or [None])
    _, _, demag = _edges(raw,dict(start_s=setup['switch_on_s'],ton_s=off-setup['switch_on_s'],
                                end_s=float(time[-1])),windings)
    if demag is None:
        return dict(timing,reason='副边绕组电流未确认退磁结束')
    timing['demagnetization_end_s'] = demag
    timing['actual_first_turn_off_s'] = off
    bus = float(setup['init_voltages_V']['vin_bus'])
    reflected = abs(float(op.get('V_r') or 0.))
    prominence = max(2., .1*reflected)
    # A valid trough is resolved after demagnetization, below the input bus,
    # with appreciable recovery on both sides and with the gate held low.
    begin = int(np.searchsorted(time,demag))
    peaks, _ = find_peaks(-vds[begin:],prominence=prominence)
    valleys = [begin+int(peak) for peak in peaks
               if vds[begin+peak]<bus-prominence/2 and abs(vgs[begin+peak])<.1*drive]
    timing['detected_valleys'] = len(valleys)
    if index<1 or len(valleys)<index:
        return dict(timing,reason=f'退磁后未识别到第 {index} 个完整自然谷底')
    selected = valleys[index-1]
    valley_time = float(time[selected])
    if valley_time < off + float(coupled.get('off_blanking_s') or 0.):
        return dict(timing,reason=f'第 {index} 个自然谷底仍在设计关断消隐时间内')
    # Recheck all ports at the trough so an early gap between secondary
    # commutations is insufficient to produce a comparable turn-on.
    off_index = int(np.searchsorted(time,off))
    for port in range(1,windings+1):
        winding = raw.trace(f'i(ls{port})')
        cutoff = max(.002,.01*float(np.max(winding[off_index:])))
        if not np.isfinite(winding[off_index:]).all() or winding[selected]>cutoff:
            return dict(timing,reason=f'第 {port} 路绕组在谷底仍有正向传能电流')
    return dict(timing,status='待验证谷底回放',valley_index=index, valley_time_s=valley_time,
                valley_V=float(vds[selected]),delay_s=valley_time-setup['scheduled_turn_on_s'])


def _result_rows(raw, case, setup, probes, meta, *, valley_aligned=False):
    op = case['result']['op']
    predictions = {row['ref']:row for row in (op.get('switching_stress') or {}).get('rows',())}
    off,on = setup['mos_turnoff_s'],setup['rectifier_turnoff_s']
    q_limit = min(off+1e-6,off+op['T_demag'],on)
    time = raw.time
    sense = raw.trace('v(sense)')
    vds = raw.trace('v(drain)')-sense
    vgs = raw.trace('v(gate)')-sense
    drive = _positive(meta['resolved_controller']['VG'],'门极驱动幅值')
    if time[-1] < setup['end_s']-2*_STEP_S or not np.isfinite(vds).all() or not np.isfinite(vgs).all():
        raise ValueError('开关应力台架 RAW 未达到计划结束时间')
    if (np.interp((setup['switch_on_s']+off)/2,time,vgs) < .5*drive or
        np.interp((off+on)/2,time,vgs) > .5*drive or
        np.interp((on+setup['end_s'])/2,time,vgs) < .5*drive):
        raise ValueError('RAW 门极电压未形成两个预期脉冲')
    prior = np.searchsorted(time,on,side='left')-1
    nearby = np.searchsorted(time,max(off,on-1.5e-6),side='left')
    valley = nearby+int(np.argmin(vds[nearby:prior+1])) if prior>=nearby else prior
    observations = dict(q1_pre_second_gate_Vds_V=float(vds[prior]),
                        q1_pre_second_gate_min_Vds_V=float(vds[valley]),
                        q1_pre_second_gate_min_s=float(time[valley]),
                        q1_valley_observed_before_second_gate=bool(nearby<valley<prior and vds[prior]-vds[valley]>1.),
                        q1_pre_turnoff_primary_current_A=float(np.interp(off,time,raw.trace('i(lp)'))))
    definitions = [('Q1','mos_turnoff','v(drain)','v(sense)','i(lp)',off,q_limit,
                    setup['plateau_windows_s']['Q1'])]
    for i in range(1,len(case['result'].get('outputs') or [None])+1):
        cathode, anode = rectifier_probes(i, probes.get(f'D_O{i}'), auxiliary=auxiliary_export(meta))
        definitions.append((f'D_O{i}','diode_reverse',cathode,anode,f'i(ls{i})',on,
                            min(setup['end_s'],on+1e-6),setup['plateau_windows_s']['rectifier']))
    rows = []
    for ref,event,pos,neg,current,edge,end,platform in definitions:
        probe = probes.get(ref,{})
        prediction = predictions.get(ref,{})
        observed = observe_edge(raw,pos,neg,edge,end,current=current,guard_s=60e-9,plateau_window_s=platform,
                                reference='gate_command_start' if event=='diode_reverse' else 'gate_command_turnoff')
        row = comparison_row(ref,event,prediction,observed,comparable=event=='mos_turnoff' or valley_aligned,
            parameters=case['p'],initial_condition_diagnostic=True,
            tolerance=meta['settings']['comparison_tolerance_pct'],vendor_model=meta.get('vendor_models',{}).get(ref),
            limit_V=probe.get('voltage_limit'),rating_V=probe.get('voltage_rating'),event_count=int(bool(observed)),
            require_plateau=event!='diode_reverse')
        row.update(positive=pos,negative=neg)
        if event=='diode_reverse' and not valley_aligned:
            row['comparison'].update(status='固定时序观察，谷底对照待确认',scope=_SCHEDULED_SCOPE)
        else:
            row['comparison']['scope'] = ('同一谷底首峰差异；阻断平台待复核'
                if observed and observed.get('plateau_V') is None else '双脉冲台架诊断差异')
        if event=='diode_reverse' and observed:
            predicted_initial = (prediction.get('parameters') or {}).get('initial_voltage_V')
            actual_initial = observed.get('initial_voltage_V')
            boundary_tolerance = max(3.,.07*(prediction.get('plateau_V') or 0.))
            if prediction.get('status')=='outside_curve':
                row['next_check'] = '补齐预计首峰范围内的 Cj 电压曲线，重新计算该整流管。'
            elif (predicted_initial is not None and actual_initial is not None and
                  abs(predicted_initial-actual_initial)>boundary_tolerance):
                row['next_check'] = '开通前反压与计算起点不同。先用实测或独立退磁波形核对谷底，再复查 Cj 和副边换流漏感。'
            elif observed.get('plateau_V') is None:
                row['next_check'] = '当前窗口余振尚明显。保留测得的峰值，另核对稳定阻断平台。'
        rows.append(row)
    return rows,observations


def _run_deck(executable, target, deck, setup, meta, cancelled):
    target.mkdir(exist_ok=True)
    for name, content in deck.items():
        (target/name).write_bytes(content)
    elapsed = _run(executable,target,meta['settings']['simulation_timeout_s'],cancelled,
                   simulation_end=setup['end_s'])
    _,_,errors,_ = read_log(target/'Flyback.log')
    if errors:
        raise RuntimeError('；'.join(errors[:3]))
    return elapsed


def _measure_deck(target, case, setup, probes, meta, *, valley_aligned=False):
    raw = TransientRaw(target/'Flyback.raw')
    try:
        return _result_rows(raw,case,setup,probes,meta,valley_aligned=valley_aligned)
    finally:
        raw.close()


def _valley_replay(executable, target, files, case, cancelled, alignment):
    ring_deck, ring_setup, _, ring_meta = _fixture(files,case,free_ring=True)
    ring_target = target/'free_ring'
    ring_elapsed = _run_deck(executable,ring_target,ring_deck,ring_setup,ring_meta,cancelled)
    raw = TransientRaw(ring_target/'Flyback.raw')
    try:
        alignment.update(_find_valley(raw,case,ring_setup,ring_meta))
    finally:
        raw.close()
    alignment.update(free_ring_elapsed_s=ring_elapsed, free_ring_folder=ring_target.name)
    if 'valley_time_s' not in alignment:
        raise ValueError(alignment['reason'])
    deck, setup, probes, meta = _fixture(files,case,valley_time_s=alignment['valley_time_s'])
    elapsed = _run_deck(executable,target,deck,setup,meta,cancelled)
    rows, measurements = _measure_deck(target,case,setup,probes,meta,valley_aligned=True)
    actual = measurements['q1_pre_second_gate_Vds_V']
    reflected = abs(float(case['result']['op'].get('V_r') or 0.))
    alignment.update(replayed_pre_gate_Vds_V=actual,replay_elapsed_s=elapsed)
    if abs(actual-alignment['valley_V']) > max(1., .02*reflected):
        raise ValueError('谷底回放开通前的 VDS 与自由振铃谷值不符')
    if not all(row['observed'] for row in rows):
        raise ValueError('谷底回放有换流窗口缺少可用样点')
    alignment['status'] = '已确认同一自然谷底'
    return setup, rows, measurements, elapsed+ring_elapsed


def run_stress_bench(run, output_dir, *, executable=None, cancelled=None, progress=None):
    """Export a reproducible bench and run both frozen hardware endpoint cases."""
    bundle = run.runtime_bundle() if not isinstance(run,dict) else run
    p = bundle['base_spec']
    if p.get('topology')!='QR-FLYBACK':
        raise ValueError('开关应力双脉冲台架适用于准谐振反激')
    if not (p.get('parasitic_config') or {}).get('vendor_models'):
        raise ValueError('请先绑定至少一个功率器件的原厂 SPICE 模型')
    executable = executable or find_ltspice()
    if not executable:
        raise ValueError('未检测到 LTspice，请先在仿真配置中选择可执行程序')
    cancelled = cancelled or (lambda:False)
    if cancelled():raise CalculationCancelled()
    cases = endpoint_cases(p,bundle['cases'])
    files = project_files(p,bundle=bundle)
    folder = Path(output_dir).resolve()
    folder.mkdir(parents=True,exist_ok=True)
    evidence_path = folder/'switching_stress_bench.json'
    if evidence_path.exists() or any((folder/case['id']).exists() for case in cases):
        raise ValueError('请选择新目录以保留上一轮应力台架结果')
    evidence = dict(schema=SCHEMA,kind='valley_aligned_two_pulse',scope=SCOPE,complete=False,
                    topology='QR-FLYBACK',input_fingerprint=input_fingerprint(p),cases=[])
    for index,case in enumerate(cases):
        if cancelled():raise CalculationCancelled()
        case_id = case['id']
        if progress:progress(index,len(cases),f'{case_id} · 开关应力双脉冲台架')
        target = folder/case_id
        target.mkdir()
        stress = dict(schema='powerdesign-qr-stress-evidence-1',scope=SCOPE,kind='valley_aligned_two_pulse',
                      rows=[],status='双脉冲台架未完成')
        alignment = dict(status='谷底未完成')
        record = dict(id=case_id,voltage=case['voltage'],complete=False,
                      relative_folder=f'{case_id}/scheduled',switching_stress=stress,valley_alignment=alignment)
        evidence['cases'].append(record)
        try:
            deck, setup, probes, meta = _fixture(files,case)
            record.update(setup=setup,scheduled_setup=setup,vendor_models=meta.get('vendor_models',{}))
            scheduled_target = target/'scheduled'
            record['elapsed_s'] = _run_deck(executable,scheduled_target,deck,setup,meta,cancelled)
            rows, measurements = _measure_deck(scheduled_target,case,setup,probes,meta)
            record.update(measurements=measurements,scheduled_measurements=measurements)
            stress.update(rows=rows,status='保留固定时序观察，谷底对照待确认')
            record['scheduled_switching_stress'] = dict(stress,kind='forced_gate_two_pulse',scope=_SCHEDULED_SCOPE)
            setup, rows, measurements, replay_elapsed = _valley_replay(executable,target,files,case,cancelled,alignment)
            record.update(setup=setup,measurements=measurements,relative_folder=case_id,complete=True)
            record['elapsed_s'] += replay_elapsed
            stress.update(rows=rows,status='双脉冲同一自然谷底对照完成')
        except CalculationCancelled:
            raise
        except (OSError,RuntimeError,ValueError,KeyError) as error:
            record['error'] = str(error)
            alignment.update(status='谷底待确认',reason=str(error))
        if progress:progress(index+1,len(cases),f'{case_id} · '+('完成' if record['complete'] else '未完成'))
    evidence['complete'] = all(case['complete'] for case in evidence['cases'])
    evidence_path.write_text(json.dumps(evidence,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    return evidence
