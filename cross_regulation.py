"""Fixed-BOM min/max resistive-load corner estimates for SSR flyback.

No synthetic zero-load bleeder, ideal-ratio answer, or assumed worst corner.
Only DC switched-matrix solutions passing the existing charge/energy tests
enter the observed envelope. A failed corner makes that envelope incomplete.
"""
import copy
from itertools import product
import math

NOTE = ('固定频率 SSR 反激的逐对耦合矩阵实验模型；固定磁芯、整数匝数、线径、DCR、kij、钳位与控制参数。'
        '输出及负载功率在防反管后，反馈在所选路防反管前；各路以含整流/防反压降的匝比参考电压和所选功耗换算恒阻负载。'
        '仅主反馈路理想直流稳压；结果是最小/最大负载组合及输入端点的稳态采样包络，'
        '不是连续区间的严格极值，也不是负载阶跃过冲；不含 Coss/Cj、控制器跳周期与完整寄生谐振。'
        '0 W 真空载缺少泄放/预负载模型，不给出有限电压承诺。')
SOURCE = 'https://www.ti.com/document-viewer/lit/html/SSZTCW3/GUID-9BE5B4A2-3166-4329-A3F0-4F836580FCC7'
QR_NOTE = ('QR SSR 多路反激的矩阵换流与离散谷底稳态模型；固定同一套磁芯、整数匝数、线径、DCR、kij、'
           '电容、器件及钳位参数，仅改变输入和声明的各路恒阻负载。主反馈在防反管前，输出范围在防反管后。'
           '各路二极管电流独立求解，周期由导通、实际退磁及允许的谷底等待共同确定；不按功率比例分配。'
           '参考点由Kc选定RCD后固定同一阻容，角点联立钳位电荷与电阻功耗平衡求平均钳位；不逐点重选R。'
           '恒定Coss的理想无损谷底时序与稳态消隐近似不等于完整L6565芯片或寄生瞬态模型；'
           '实际ZCD、非线性电容、轻载突发/失调及动态稳定性仍需电路仿真和样机复核。'
           '0 W 真空载缺少明确泄放和间歇控制时不计算，不以微小假负载替代。')
QR_SOURCE = 'https://www.st.com/resource/en/application_note/an1326-l6565-quasiresonant-controller-stmicroelectronics.pdf'


def load_label(case):
    return '；'.join(f'OUT{i+1}={v:g}W' for i,v in enumerate(case['powers']))


def summarize(rails, cases, feedback):
    valid = [c for c in cases if c.get('status') == 'ok']
    complete = bool(cases) and len(valid) == len(cases)
    summary = []
    for j, rail in enumerate(rails):
        item = dict(id=rail['id'], name=rail['name'], feedback=rail['id']==feedback,
                    V_reference=rail['V_out'], P_min=rail['P_out_min'], P_max=rail['P_out'],
                    complete=complete, V_min=None, V_max=None, min_case=None, max_case=None,
                    deviation_min_pct=None, deviation_max_pct=None, span_pct=None,
                    cross_only_pct=None)
        if valid:
            lo = min(valid, key=lambda c:c['voltages'][j]); hi = max(valid, key=lambda c:c['voltages'][j])
            vmin,vmax = lo['voltages'][j],hi['voltages'][j]
            ref = rail['V_out']
            groups = {}
            for c in valid:
                # Hold this rail's load AND Vin fixed: other loads only.
                groups.setdefault((c['V_in'],c['powers'][j]),[]).append(c['voltages'][j])
            item.update(V_min=vmin,V_max=vmax,min_case=lo['id'],max_case=hi['id'],
                        deviation_min_pct=100*(vmin/ref-1),deviation_max_pct=100*(vmax/ref-1),
                        span_pct=100*(vmax-vmin)/ref,
                        cross_only_pct=max((max(v)-min(v))/ref*100 for v in groups.values()))
        summary.append(item)
    return summary


def _corner(common, job, op=None):
    from calculation_scheduler import CalculationCancelled
    from power_stage import compute_operating_point
    fixed, include_flyback_stress = common
    index, vin, powers = job
    case = dict(id=f'X{index:03d}', V_in=float(vin), powers=list(powers),
                status='unavailable', error=None, voltages=None, actual_powers=None, D=None, modes=None)
    if any(v<=0 for v in powers):
        case['error']='包含 0 W 真空载；未指定泄放/预负载，当前恒阻周期模型不计算此角点。'
    else:
        from design_engine.snapshot_copy import snapshot_copy
        q = snapshot_copy(fixed)
        q['V_in']=float(vin)
        for rail, power in zip(q['outputs'],powers):
            rail.update(P_out=power,P_out_min=min(rail['P_out_min'],power))
        q['P_out']=sum(powers)
        try:
            op = op if op is not None else compute_operating_point(q)
            if op.get('coupled_solution') is None and op.get('acf_solution') is None:
                raise ValueError('没有物理耦合解，不使用理想匝比替代')
            if q['topology']=='QR-FLYBACK' and not (op.get('qr_coupled_model') or {}).get('converged'):
                raise ValueError('QR角点缺少已验证的变频矩阵/谷底稳态解，不使用标称匝比电压代替')
            children = op['output_ops']
            values = [float(r['V_out']) for r in children]
            if any(not math.isfinite(v) or v<=0 for v in values):
                raise ValueError('解算电压无效')
            case.update(status='ok',voltages=values,D=float(op['D']),
                        f_sw=float(op['f_sw']) if op.get('f_sw') else None,
                        actual_powers=[float(r['P_out']) for r in children],
                        modes=[r.get('branch_mode',r['mode']) for r in children],
                        residual=(op.get('coupled_model') or op['acf_model'])['normalized_residual'])
            if q['topology']=='QR-FLYBACK':
                model=op['qr_coupled_model']
                case['qr_timing']={key:copy.deepcopy(model[key]) for key in
                    ('timing_policy','valley_index','T_on','T_demag','T_ring','off_blanking_s',
                     'frequency_hz','energy_balance_relative','design_frequency_limit_hz',
                     'design_frequency_limit_exceeded','rcd_policy','rcd_hardware',
                     'clamp_voltage','rcd_power_balance_W','rcd_ripple_upper_relative') if key in model}
            if include_flyback_stress and op['topology']=='FLYBACK':
                from flyback_clamp import rcd_components
                clamp=rcd_components(op,q)
                case['stress']=dict(vds=float(op['V_sw_max']),peak=float(op['I_sw_pk']),
                    vrrm=[float(r['V_d_max']) for r in children],
                    sense_loss=q['Rs']*float(op['I_sw_rms'])**2,
                    clamp_loss=float(clamp['P_res']),rcd_c=float(clamp['C_snub']),
                    rcd_r=float(clamp['R_snub']) if math.isfinite(clamp['R_snub']) else None)
        except CalculationCancelled:
            raise
        except Exception as exc:
            case.update(status='failed',error=str(exc))
    return case


def scan_cross_regulation(p, *, reference_result=None, voltages=None,
                          known_ops=None, cancelled=None, progress=None, include_flyback_stress=False):
    from input_voltage_range import normalize_input_voltage_spec, _cancellation_scope
    from calculation_scheduler import check_calculation_cancelled, CalculationCancelled
    from isolated_outputs import output_specs
    from loss_model import compute_design
    from analysis_workflows import pin_hardware
    base = normalize_input_voltage_spec(p)
    rails = output_specs(base)
    from qr_bias import internal_port
    rails=[dict(rail,P_out_min=rail['P_out']) if internal_port(base,rail['id']) else rail for rail in rails]
    result = dict(supported=False,complete=False,feedback_output=int(base.get('feedback_output',1)),
                  rails=copy.deepcopy(rails),cases=[],summary=[],note=NOTE,source=SOURCE,
                  scope='min-max-load-corners-and-input-endpoints',error=None)
    if (base['topology'] not in ('FLYBACK','QR-FLYBACK','ACF-FORWARD') or base.get('feedback_mode','SSR')!='SSR' or len(rails)<2
            or not base.get('coupling_config',{}).get('enabled')):
        result['error']='需要至少两路输出、反激/准谐振反激/有源钳位正激 SSR，并启用非理想绕组耦合矩阵。'
        return result
    if base['topology']=='QR-FLYBACK':
        result.update(note=QR_NOTE,source=QR_SOURCE,model='qr-coupled-valley-steady-state')
    if base['topology']=='ACF-FORWARD':
        result['note']='正激物理周期/各路电荷平衡；固定同一硬件与完整 kij，单路主反馈，端口恒阻负载。包含钳位和恒定 Coss/Cj，不包含真实芯片 PSM、温度及非线性电容。高频电流网格敏感不等于直流电压包络未收敛；两项独立标注。'
        result['source']='https://www.ti.com/lit/an/slua535a/slua535a.pdf'
    from winding_coupling import resolve_winding_model
    if resolve_winding_model(base,rails)['ideal']:
        result['error']='全部 kij=1 是理想回退，不具备交叉调整率物理模型；请填写实际正定耦合矩阵。'
        return result
    vins = sorted(set(voltages if voltages is not None else (base['V_in_min'],base['V_in_max'])))
    if not vins or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<=0 for v in vins):
        raise ValueError('交叉调整率输入电压必须为有限正数')
    combinations = list(product(*(tuple(dict.fromkeys((r['P_out'],r['P_out_min']))) for r in rails)))
    with _cancellation_scope(cancelled):
        check_calculation_cancelled()
        try:
            reference_p = dict(base,V_in=base['V_in_min'],input_voltage_case='min')
            reference = reference_result if reference_result is not None else compute_design(reference_p)
            fixed = pin_hardware(reference_p,reference)
        except CalculationCancelled:
            raise
        except Exception as exc:
            result['error']='固定硬件参考设计失败：'+str(exc)
            return result
        result.update(supported=True,fixed_hardware=True,voltages=vins,
                      hardware_reference_voltage=base['V_in_min'],total_cases=len(vins)*len(combinations))
        result['varied_outputs']=[r['id'] for r in rails if r['P_out_min']!=r['P_out']]
        if not result['varied_outputs']:
            result['note']+='所有最小功耗等于最大功耗，未覆盖轻载变化；单点跨度为 0 不代表全负载交叉调整率为 0。'
        from batch_execution import ordered_units
        from contextlib import closing
        common = fixed, include_flyback_stress
        # Consume cached nominal solutions locally. Their large waveform arrays
        # are never serialized to a worker. Do not submit unsupported no-loads.
        scheduled, ready = [], {}
        for index, (vin, powers) in enumerate(product(vins, combinations), 1):
            check_calculation_cancelled()
            job = index, vin, powers
            op = (known_ops or {}).get(vin) if powers == combinations[0] else None
            if op is not None or min(powers) <= 0:
                ready[index] = _corner(common, job, op)
            else:
                scheduled.append(job)
        with closing(ordered_units(_corner, common, scheduled)) as solved:
            for index in range(1, result['total_cases']+1):
                check_calculation_cancelled()
                case = ready[index] if index in ready else next(solved)
                result['cases'].append(case)
                if progress:
                    progress(index, result['total_cases'], case['id'])
        result['summary']=summarize(rails,result['cases'],result['feedback_output'])
        result['successful_cases']=sum(c['status']=='ok' for c in result['cases'])
        result['complete']=result['successful_cases']==result['total_cases']
        return result


def for_input(result, voltage):
    selected = dict(result)
    selected['cases']=[c for c in result['cases'] if c['V_in']==voltage]
    selected['summary']=summarize(result['rails'],selected['cases'],result['feedback_output'])
    selected['total_cases']=len(selected['cases'])
    selected['successful_cases']=sum(c['status']=='ok' for c in selected['cases'])
    selected['complete']=bool(selected['cases']) and selected['successful_cases']==selected['total_cases']
    selected['voltages']=[voltage]
    return selected


def attach_to_endpoints(bundle, *, cancelled=None, progress=None):
    p=bundle['base_spec']
    if len(p.get('outputs',[]))<2:return bundle
    cases=bundle['cases'];reference=cases[0].get('result')
    if reference is None:
        return bundle
    result=scan_cross_regulation(bundle.get('fixed_spec') or p,reference_result=reference,
        known_ops={c['voltage']:c['result']['op'] for c in cases if c.get('result') and not c.get('error')},
        cancelled=cancelled,progress=progress)
    bundle['cross_regulation']=result
    for case in cases:
        if case.get('result') is not None:
            # Equal Vin endpoints may share a result object; identical slice.
            case['result']['cross_regulation']=for_input(result,case['voltage'])
    return bundle
