"""A separate short LTspice run on the exported power stage.

Only this deck substitutes the library devices. The regular controller tests
and their evidence remain independent. No geometry or design limits are edited.
"""
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from tempfile import mkdtemp

import vendor_library as bank
from vendor_spice_models import prepare_models


def _hash_file(path):
    digest = sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _number(text, key, default=0.):
    match = re.search(r'(?im)^\.param '+key+r'=([0-9.eE+-]+)\s*$',text)
    return float(match[1]) if match else default


def _bridge_drive(p, tag, command, source):
    # LLC/COT controller pins are 0...1 commands. Drive the physical Vgs
    # relative to the actual source, also for both floating upper switches.
    vg = float(p['Vgs'])
    ron,roff = [float(p.get('Rg_drive',0.))+float(p.get(k,0.)) for k in ('Rs_on','Rs_off')]
    if not all(math.isfinite(x) and x>0 for x in (vg,ron,roff)):
        raise ValueError('核对栅极驱动电压和外部开通、关断电阻。')
    return [f'EVM{tag} drv_{tag} {source} {command} 0 {vg:.12g}',
            f'RVM{tag} drv_{tag} vg_{tag} R=if(V({command})>.5,{ron:.12g},{roff:.12g})']


def stage_mapping(p, models, *, llc, cot):
    """Map active BOM IDs one-to-one, except for explicit per-phase expansion."""
    mapping = {}
    for ref in models:
        if cot and ref in ('Q1','Q2'):
            for i in range(1,int(p['buck_phases'])+1):
                mapping[('SH' if ref=='Q1' else 'SL')+str(i)] = ref
        elif llc:
            if ref.startswith('Q'):
                mapping[('SH1','SL1','SH2','SL2')[int(ref[1:])-1]] = ref
            else:
                mapping[{'D_IN':'DBLOCKIN','D_OUT':'DBLOCKOUT'}.get(ref,'DR'+ref[1:])] = ref
        else:
            card = {'Q2':'QA','D1':'D_O1','D2':'D_F1','D_OUT':'D_OUT1'}.get(ref,ref)
            mapping['X'+card.replace('D_B','D_OUT')] = ref
    if not mapping:
        raise ValueError('无可用的原厂模型。')
    return mapping


def _stages(p, stage, params, models, matches, *, llc, cot):
    mapping = stage_mapping(p, models, llc=llc, cot=cot)
    probes = {}
    seen = set()
    remove = set()
    for card,ref in mapping.items():
        if card.startswith('S'):
            tag = card[1:]
            remove.update(('DB'+tag,'COSS'+tag) if llc else ('D'+tag,'C'+tag))
        elif llc and card.startswith('DR'):
            remove.add('CJR'+card[2:])
    result = []
    for line in stage.splitlines():
        words = line.split()
        card = words[0] if words else ''
        if card in remove or card.lower() in ('.save','.options','.meas','.measure'):
            continue
        if card not in mapping:
            result.append(line)
            continue
        if card in seen:
            raise ValueError('功率级重复位号 '+card)
        seen.add(card)
        ref = mapping[card]
        kind = matches[ref]['part']['kind']
        mos = ref.startswith('Q')
        if (kind=='diode')==mos:
            raise ValueError(ref+' 的 SPICE 器件类别不符。')
        if mos:
            needs_p = (p['topology']=='ACF-FORWARD' and ref=='Q2'
                       or p['topology']=='BUCK' and not cot and ref=='Q1')
            if (kind=='pmos')!=needs_p:
                raise ValueError(ref+' 的 N/P 沟道类型与拓扑不匹配。')
        if card.startswith('S'):
            drain,source,cmd = words[1:4]
            result += _bridge_drive(p,card,cmd,source)
            pins = [drain,'vg_'+card,source]
        else:
            count = 3 if mos else 2
            pins = words[1:count+1]
            if card.startswith('X') and words[count+1] not in (
                    'GPWR_DIODE','GPWR_MOS','GNISO_NMOS','GNISO_PMOS','GACF_PMOS'):
                raise ValueError('目标器件有独立配置，未覆盖 '+card)
            if 'ACT={' in line:
                key = re.search(r'ACT=\{(\w+)\}',line)[1]
                if _number(params,key)!=1:
                    raise ValueError(ref+' 未使能，不能替换旁路支路。')
        name = 'XV_'+card
        result.append(f"{name} {' '.join(pins)} {models[ref]['wrapper']}")
        probes.setdefault(ref,{})[card] = dict(pins=pins,kind=kind,probe='i('+name.lower()+':vprobe)')
    if set(mapping)!=seen:
        raise ValueError('功率级缺少器件 '+', '.join(sorted(set(mapping)-seen)))
    return '\n'.join(result)+'\n', probes


def _precharged_pwm(case, stage, params):
    """Exercise every rectifier under load, including output blocking diodes.

    Fixed-frequency isolated examples have slow soft-start and large banks.
    Replay eight design-duty periods instead of probing idle capacitors.
    """
    r = case['result']
    op = r['op']
    acf = case['p']['topology']=='ACF-FORWARD'
    period = float(op['Ts'])
    on = float(op['D'])*period
    edge = min(5e-9,on/10)
    states = {'vin_bus':op['V_in_bus']}
    for n,output in enumerate(r.get('outputs') or [r],1):
        states['cap'+str(n)] = output['op']['V_out_cap']
    lines = [line for line in stage.splitlines() if not line.startswith('XU_CTRL ')]
    if len(lines)+1!=len(stage.splitlines()):
        raise ValueError('控制器接口不唯一，无法生成额定占空比验证。')
    lines += [f'VMAIN vm_gate 0 PULSE(0 {{VG}} 100n {edge:g} {edge:g} {on-edge:.12g} {period:.12g})',
              'RMAIN vm_gate gate {RDRV}']
    if acf:
        dead = _number(params,'TDEAD')
        aux = period-on-2*dead-edge
        if min(aux,dead)<=0:
            raise ValueError('钳位管导通窗口或死区无效。')
        states.update(drain=op['V_clamp'],aclamp=0.)
        lines += [f'VAUX va_gate 0 PULSE(0 {{-VG}} {100e-9+on+dead:.12g} {edge:g} {edge:g} {aux:.12g} {period:.12g})',
                  'RAUX va_gate auxgate {RSYNC}']
    else:
        states['clamp'] = op.get('V_sw_recommended') or op['V_sw_max']
    lines.append('.ic '+' '.join(f'V({node})={value:.12g}' for node,value in states.items()))
    return '\n'.join(lines)+'\n', 100e-9+8*period


def deck(p, case, generic, matches):
    from cot_settings import active
    llc = p['topology']=='LLC'
    cot = active(p)
    if (p.get('parasitic_config') or {}).get('vendor_models'):
        raise ValueError('该工程已单独绑定原厂文件。请沿用已有的开关应力复核，或在工程副本取消绑定后使用统一库。')
    prefix = case['id']+'/' if llc else ''
    files = {k[len(prefix):]:v for k,v in generic.items()
             if k.startswith(prefix) and k.endswith(('.lib','.inc','.cir'))}
    library = bank.selected_models(matches)
    models,libs = prepare_models(library,len(p.get('outputs') or [1]), bank=True,
                                 component_items=p['component_management']['items'])
    if set(libs).intersection(files):
        raise ValueError('原厂模型库与已有仿真文件重名。')
    files.update(libs)
    key = 'llc_stage.inc' if llc else 'power_stage.inc'
    signals = set()
    stage = files[key].decode('ascii')
    params = stage if llc else files['design_params.inc'].decode('ascii')
    # New LLC projects keep the drawn power devices separate from shared controls.
    # Flatten only this private validation deck so replacements occur exactly once.
    if llc and 'llc_power.inc' in files:
        stage += '\n'+files.pop('llc_power.inc').decode('ascii')
        files['Flyback.cir'] = b''.join(line for line in files['Flyback.cir'].splitlines(True)
                                        if line.strip() != b'.include llc_power.inc')
    stage, probes = _stages(p,stage,params,models,matches,llc=llc,cot=cot)
    files[key] = stage.encode('ascii')
    vin = float(case['voltage'])
    qr = p['topology']=='QR-FLYBACK'
    pwm = p['topology'] in ('FLYBACK','ACF-FORWARD')
    if llc:
        if not math.isclose(_number(params,'VIN'),vin,rel_tol=1e-9):
            raise ValueError('LLC 工况与输入端点不一致')
        stop = _number(params,'TEN')+16/_number(params,'FMAX')
    else:
        lines = [x for x in params.splitlines() if not x.startswith(('.param VIN=','.step '))]
        lines.append(f'.param VIN={vin:.12g}')
        files['design_params.inc'] = ('\n'.join(lines)+'\n').encode('ascii')
        if pwm:
            stage,stop = _precharged_pwm(case,stage,params)
            files[key] = stage.encode('ascii')
        elif qr:
            stop = _number(params,'TSTART')+12/_number(params,'FSW')
        else:
            stop = _number(params,'TSTART' if cot else 'TEN')+32/_number(params,'FREF' if cot else 'FSW')
        if p['topology']=='BOOST':
            # Passive input feedthrough can hold the error below zero until SS rises.
            stop += _number(params,'TSS')
            if _number(params,'TEN') == 0:
                stop += 1e-6
    if not 0<stop<=10:
        raise ValueError('请核对验证时间。')
    for devices in probes.values():
        for info in devices.values():
            signals.add(info['probe'])
            signals.update('v('+pin.lower()+')' for pin in info['pins'] if pin!='0')
    signals.add('v(out)' if llc else 'v(out1)')
    entry = files['Flyback.cir'].decode('ascii').splitlines()
    entry.insert(1,'.include VendorSwitchDevices.lib')
    tran = ' '.join(x for x in (entry if llc else files['analysis.inc'].decode('ascii').splitlines())
                    if x.lower().startswith('.tran '))
    extra = []
    note = '控制器使能后的短时开关验证'
    if pwm:
        note = '输出及钳位预充，按计算占空比开环激励 8 个周期'
    elif qr and _number(params,'AUXVCC')>0:
        bias = _number(params,'UVON')+.2
        extra.append(f'.ic V(cap2)={bias:.12g} V(vcc)={bias:.12g} V(vin_bus)={vin:.12g}')
        note = f'保留 OUT2 供电，初始 VCC 预充至 {bias:g} V'
    step = min(50e-9, 1/(60*_number(params, 'FMAX' if llc else 'FREF' if cot else 'FSW')))
    options = 'solver=alt abstol=1n vntol=1u itl1=300 itl4=300 reltol=.0003'
    extra.extend(['.temp 27',f'.options threads=1 method=gear {options} plotwinsize=0',
                  f'.tran 0 {stop:.12g} 0 {step:.12g}'+(' uic' if pwm or 'uic' in tran.lower() else ''),
                  '.save '+' '.join(sorted(signals))])
    if llc:
        entry = [x for x in entry if not x.lower().startswith('.tran ')]
        entry[entry.index('.end'):entry.index('.end')] = extra
    else:
        files['analysis.inc'] = ('\n'.join(extra)+'\n').encode('ascii')
    files['Flyback.cir'] = ('\n'.join(entry)+'\n').encode('ascii')
    fingerprint = sha256(json.dumps({n:sha256(blob).hexdigest() for n,blob in files.items()},
                                   sort_keys=True).encode()).hexdigest()
    return files, dict(voltage=vin,deck=fingerprint,scope=note,end_s=stop,step_s=step,
                       models=models, probes=probes)


def verify(folder, files, setup):
    import numpy as np
    from spice_runtime import read_log, TransientRaw
    for name, blob in files.items():
        if (folder/name).read_bytes()!=blob:
            raise ValueError('验证文件已改变 '+name)
    logfile = folder/'Flyback.log'
    rawfile = folder/'Flyback.raw'
    _,log,errors,warnings = read_log(logfile)
    if (errors or not log.startswith('LTspice ') or 'Total elapsed time:' not in log
            or re.search('Simulation Failed|Convergence Failure',log,re.I)):
        raise ValueError('LTspice 未完成。'+str(errors[:1] or log[-180:]))
    raw = TransientRaw(rawfile)
    devices = {}
    try:
        if len(raw.time)<10 or not np.isfinite(raw.time).all() or raw.time[-1]<setup['end_s']*.99999:
            raise ValueError('仿真窗口未完成')
        def volts(pin):
            return 0. if pin=='0' else raw.trace('v('+pin+')').astype(float)
        for ref, probes in setup['probes'].items():
            devices[ref] = {}
            for tag, info in probes.items():
                pins = info['pins']
                current = raw.trace(info['probe'])
                v = volts(pins[0])-volts(pins[-1])
                if info['kind'] in ('diode','pmos'):
                    v = -v
                swing = float(np.ptp(v))
                peak = float(np.max(np.abs(current)))
                if not (np.isfinite(v).all() and np.isfinite(current).all()
                        and swing>1e-4 and peak>1e-7):
                    raise ValueError(f'{ref} / {tag} 电压或电流未有效变化，需复核激励。')
                top = int(np.argmax(v))
                later = int(np.searchsorted(raw.time,setup['end_s']/2))
                metrics = dict(swing_V=swing,peak_A=peak,max_V=float(v[top]),
                               peak_at_s=float(raw.time[top]),later_max_V=float(np.max(v[later:])))
                if info['kind']=='diode':
                    metrics['forward_A'] = float(np.max(current))
                if len(pins)==3:
                    gate = volts(pins[1])-volts(pins[2])
                    if info['kind']=='pmos':
                        gate=-gate
                    if not np.isfinite(gate).all() or gate.max()<1 or gate.min()>.9:
                        raise ValueError(f'{ref} / {tag} 未观察到有效栅极开关。')
                    metrics['gate_V'] = float(np.max(gate))
                if not bank._valid_metrics(metrics, len(pins)==3):
                    raise ValueError(f'{ref} / {tag} 未观察到有效导通电流。')
                devices[ref][tag] = metrics
    finally:
        raw.close()
    return dict(setup,devices=devices,solver=log.splitlines()[0],completed=True,
                log=_hash_file(logfile),raw=_hash_file(rawfile),warnings=warnings[:10])


def validate(p, destination, *, executable=None, cancelled=lambda:False,
             progress=lambda text:None, timeout=145):
    from calculation_scheduler import CalculationCancelled
    from design_engine.service import prepare_endpoint_bundle
    from spice_export import project_files
    from spice_runtime import _run, find_ltspice
    matches = bank.positions(p)
    models = bank.selected_models(matches)
    if not models:
        raise ValueError('未匹配到可运行的原厂模型。')
    executable = executable or find_ltspice()
    if not executable:
        raise ValueError('请先在仿真配置中心选择 LTspice。')
    if cancelled():
        raise CalculationCancelled()
    progress('按同一套硬件生成两端功率级')
    bundle = prepare_endpoint_bundle(p, cancelled=cancelled,include_loop=False,
                                     include_cross_regulation=False,include_efficiency=False)
    generic = project_files(p,bundle=bundle)
    Path(destination).mkdir(parents=True,exist_ok=True)
    target = Path(mkdtemp(dir=destination,prefix='Vendor-'))
    fp = bank.configuration(p)
    proof = dict(schema=bank.BENCH,fingerprint=fp,binding=bank.signature(models),temperature_C=27,cases=[])
    cases = sorted(bundle['cases'],key=lambda x:x['voltage'])
    for case in cases:
        if cancelled():
            raise CalculationCancelled()
        if any(x['voltage']==case['voltage'] for x in proof['cases']):
            continue
        files,setup = deck(p,case,generic,matches)
        folder = target/case['id']
        folder.mkdir()
        for name,blob in files.items():
            if Path(name).name!=name:
                raise ValueError('不支持嵌套模型路径')
            (folder/name).write_bytes(blob)
        bank._write(folder/'setup.json',setup)
        progress(f"LTspice · {case['voltage']:g} V · {len(models)} 个器件位号")
        _run(executable,folder,timeout,cancelled)
        proof['cases'].append(verify(folder,files,setup))
    if cancelled():
        raise CalculationCancelled()
    if sorted(set(float(p.get(k,p.get('V_in'))) for k in ('V_in_min','V_in_max')))!=[
            c['voltage'] for c in proof['cases']]:
        raise ValueError('未覆盖输入电压边界。')
    proof['record_sha256'] = bank.record_digest(proof)
    bank._write(target/'result.json',proof)
    bank._write(bank.proof_path(fp,models),proof)
    return target
