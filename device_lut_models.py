"""Apply the selected characteristics once, at their physical designators.

The periodic solver owns the currents. Semiconductor data refine loss only;
the separate passive projection is also passed into the small-signal model.
"""
from copy import deepcopy
import numpy as np
from device_lut import PROPS, digest, lookup, validate_bank


def cap_positions(p):
    from capacitor_banks import bank, output_ref
    for i,_ in enumerate(bank(p,'input'),1):
        yield 'C_IN'+str(i), 'input', None, i-1
    multi=bool(p.get('outputs') or p.get('feedback_mode')=='PSR-MP6005')
    for rail,r in enumerate(p.get('outputs') or [p],1):
        for j,_ in enumerate(bank(r),1):
            yield output_ref(rail,j,multi), 'output', rail-1 if p.get('outputs') else None, j-1


def targets(p):
    from cot_settings import active as cot
    from inductor_selection import purchased
    from diode_curves import active_diodes
    if p['topology']=='LLC':
        # The LLC branch uses identical active bridge devices as one group.
        result={'Q1':('rds',), 'D1':('vf',)}
        for side in ('in','out'):
            if p.get('d_'+side+'_enable'):
                result['D_'+side.upper()]=('vf',)
    else:
        result={'Q1':('rds','coss','crss','ciss','eon','eoff')}
        if cot(p) or p['topology']=='ACF-FORWARD':
            result['Q2']=('rds',)
        for item in active_diodes(p):
            result[item['ref']]=('vf','qrr') if item['kind'] in ('rectifier','freewheel') else ('vf',)
    result.update({r:('cap','esr') for r,*_ in cap_positions(p)})
    if purchased(p) and not (cot(p) and (p.get('cot_config') or {}).get('phase_parameters')):
        result['L1']=('ind',)
    return result


def part_group(p,ref):
    """LLC has one shared bridge definition and one rectifier definition."""
    if p['topology']=='LLC':
        mos=('Q1','Q2','Q3','Q4') if p.get('llc_bridge')=='full' else ('Q1','Q2')
        rectifiers=('D1','D2','D3','D4')
        if ref in mos:
            return mos
        if ref in rectifiers:
            return rectifiers
    return (ref,)


def _current_curve(item, p):
    """Project before the waveform lookup. Retain the original grid in the project."""
    t = item['table']
    fixed = [25.]
    if t['kind'] == 'rds':
        fixed.append(abs(p['Vgs']))
    amps = t['axes'][-1]
    values = lookup(t, *fixed, amps)
    section = dict(t, axes=[[x] for x in fixed]+[amps], values=values.tolist())
    return dict(item, table=section, temperature_C=25.)


def active(p):
    bank=validate_bank(p.get('device_luts',{}))
    enabled={k:v for k,v in bank.items() if v['enabled']}
    if not enabled:
        return {}
    valid=targets(p)
    # Example slots belong to physical designators. Removing a rail parks
    # its preset, while a manual binding still needs explicit reassignment.
    enabled={k:b for k,b in enabled.items()
             if 'preset' not in b or k.split(':')[1] in valid.get(k.split(':')[0],())}
    items=(p.get('component_management') or {}).get('items',{})
    per_part={}
    for key,item in enabled.items():
        ref,kind=key.split(':')
        if kind not in valid.get(ref,()):
            raise ValueError(key+' 在当前拓扑或位号上不可用，请在多维模型中停用或重新绑定')
        if item.get('preset')=='curve':
            item=enabled[key]=_current_curve(item,p)
        t=item['table']
        for r in part_group(p,ref):
            bom=items.get(r,{})
            part=(bom.get('model') or '').strip()
            if part and part.casefold()!=t['model'].casefold():
                raise ValueError(f"{r} 的 BOM 型号 {part} 与特性表 {t['model']} 不一致，请重新选择")
            company=(bom.get('manufacturer') or '').strip().casefold()
            aliases={'infineon technologies':'infineon','vishay general semiconductor':'vishay'}
            maker=t['manufacturer'].casefold()
            if company and aliases.get(company,company)!=aliases.get(maker,maker):
                raise ValueError(f"{r} 的 BOM 厂商与特性表 {t['manufacturer']} 不一致")
        identity=(t['model'].casefold(),t['manufacturer'].casefold(),item['temperature_C'])
        if per_part.setdefault(ref,identity)!=identity:
            raise ValueError(ref+' 同一位号的特性表需使用相同料号、厂商和温度')
    if 'Q1:eon' in enabled and 'Q1:coss' in enabled:
        raise ValueError('Eon 已含 Eoss，请停用 Q1 的 Coss 表以避免重复计损')
    return enabled


def _evaluate(key,item,coords):
    try:
        return lookup(item['table'],item['temperature_C'],*coords)
    except ValueError as exc:
        raise ValueError(key+' · '+str(exc)) from exc


def _record(key,item,condition,value,number,unit):
    table=item['table']
    return dict(ref=key.split(':')[0],kind=table['kind'],property=PROPS[table['kind']].name,
                mode='curve' if item.get('preset')=='curve' else 'multi',
                model=table['model'],manufacturer=table['manufacturer'],version=table['version'],
                source=table['source'],evidence=table['evidence'],sha256=digest(table),
                points=len(table['values']),temperature_C=item['temperature_C'],
                condition=condition,value_label=value,value=float(number),unit=unit)


def _passive_projection(p,op,tables):
    """One effective value at bias and switching fundamental, retaining ESL."""
    from capacitor_banks import bank, normalize
    from capacitor_impedance import active_curve
    f=op['f_sw']
    result=deepcopy(p)
    changes=set()
    log=[]
    for ref,side,rail,index in cap_positions(p):
        for prop,field in (('esr','ESR'),('cap','C')):
            key=ref+':'+prop
            if key not in tables:
                continue
            parent=result['outputs'][rail] if rail is not None else result
            caps=bank(parent,side)
            c=caps[index]
            if active_curve(c):
                raise ValueError(ref+' 已选阻抗曲线，请先切换为固定 RLC 再应用多维表')
            if side=='input':
                bias=op.get('V_in_bus',op['V_in'])
            else:
                child=op['output_ops'][rail if rail is not None else 0] if op.get('output_ops') else op
                from voltage_nodes import capacitor_voltage
                bias=child.get('V_out_cap',capacitor_voltage(parent,child['V_out']))
            item=tables[key]
            c[field]=_evaluate(key,item,(abs(bias),f))
            parent[side+'_capacitors']=caps
            changes.add('outputs' if rail is not None else side+'_capacitors')
            log.append(_record(key,item,f'{bias:.5g} V · 基频 {f/1000:.5g} kHz',field,
                               c[field]/PROPS[prop].factor,PROPS[prop].unit))
    if 'L1:ind' in tables:
        item=tables['L1:ind']
        bias=abs(op['I_L_avg'])
        result['L']=_evaluate('L1:ind',item,(bias,f))
        changes.add('L')
        log.append(_record('L1:ind',item,f'{bias:.5g} A · 基频 {f/1000:.5g} kHz','L',result['L']*1e6,'µH'))
    result=normalize(result)
    return result,{k:result[k] for k in changes},log


def project_passives(p,op,tables):
    from power_stage import _projected_operating_point,validate_design_inputs
    from calculation_scheduler import check_calculation_cancelled
    previous=None
    for _ in range(12):
        check_calculation_cancelled()
        updated,projection,log=_passive_projection(p,op,tables)
        values=[x['value'] for x in log]
        if previous is not None and np.allclose(values,previous,rtol=1e-7,atol=0):
            return solved,op,last_projection,last_log
        validate_design_inputs(updated)
        op=_projected_operating_point(updated)
        previous,solved,last_projection,last_log=values,updated,projection,log
    raise ValueError('电容或电感偏置查表与工作点未收敛，请核对表格与负载')


def projected(p,result):
    if not result.get('lut_projection'):
        return p
    from capacitor_banks import normalize
    return normalize(dict(p,**result['lut_projection']))


def _mos_conduction(key,item,current,rms,gate):
    # The analytic/periodic RMS is authoritative. Estimate only its resistance
    # weighting from sampled currents so a constant table reproduces I_rms² R.
    amps=np.abs(np.asarray(current,dtype=float))
    amps=amps[amps>32*np.finfo(float).eps*amps.max()]
    if not len(amps):
        if rms>0:
            raise ValueError(key+' 无导通样本，无法求等效导通电阻')
        return 0.,0.
    r=_evaluate(key,item,(abs(gate),amps))
    req=float(np.average(r,weights=amps**2))
    return rms*rms*req,req


def _energy(key,item,v):
    if v<=0:
        return 0.
    grid=np.asarray(item['table']['axes'][-1])
    x=np.r_[0.,grid[(grid>0)&(grid<v)],v]
    c=_evaluate(key,item,(0.,x))
    # Exact integral of V*C(V) on each piecewise linear segment.
    return float(np.sum(np.diff(x)*((2*x[:-1]+x[1:])*c[:-1]+(x[:-1]+2*x[1:])*c[1:])/6))


def _diode(key,item,current):
    i=np.maximum(np.asarray(current,dtype=float),0.)
    amps=i[i>32*np.finfo(float).eps*i.max()]
    power=float(np.sum(amps*_evaluate(key,item,(amps,)))/i.size) if len(amps) else 0.
    label=' · 单工况 Vf' if item.get('preset')=='curve' else ' · 多维 Vf'
    return dict(P_cond=power,model='lut_vf',curve_name=item['table']['model']+label,
                I_min=float(amps.min()) if len(amps) else 0.,I_max=float(i.max()),extrapolations=[],
                notes=[f"结温 {item['temperature_C']:g} °C，按周期平均 If × Vf"])


def _replace(row,field,value):
    delta=value-row[field]
    row[field]=value
    row['P_total']+=delta
    return delta


def _apply_switches(p,res,tables,log):
    from semiconductor import device_stress
    op,wf,semi=res['op'],res['wf'],res['semi']
    cot=op.get('cot') or {}
    llc=op.get('llc') or {}
    phases=semi.get('phases')
    f=op['f_sw']
    for ref,branch in (('Q1','switch'),('Q2','auxiliary')):
        key=ref+':rds'
        if key not in tables:
            continue
        item=tables[key]
        total=0.
        resistances=[]
        for index,group in enumerate(phases or [semi]):
            row=group[branch]
            if phases:
                phase=cot['phase_data'][index]
                on=wf['gate_phases'][index]
                current=np.where(on if ref=='Q1' else ~on,wf['iL_phases'][index],0.)
                rms=phase['high_rms_A' if ref=='Q1' else 'low_rms_A']
            else:
                current=wf['i_sw' if ref=='Q1' else 'i_low' if cot else 'i_aux']
                rms=device_stress(op)[branch]['I_rms']
            power,r=_mos_conduction(key,item,current,rms,p['Vgs'])
            row['Rds_effective']=r
            resistances.append(r)
            delta=_replace(row,'P_cond',power)
            n=1 if phases else cot.get('phases',llc.get('switch_count',1))
            total+=n*power
            if phases:
                group['P_total']+=delta
            semi['P_total']+=n*delta
        span=f'{1e3*min(resistances):.5g}'
        if len(resistances)>1:
            span+=f'～{1e3*max(resistances):.5g}'
        log.append(_record(key,item,f"|Vgs| {p['Vgs']:g} V · 等效 {span} mΩ",'导通合计',total,'W'))
    for prop in ('ciss','crss','coss','eon','eoff'):
        key='Q1:'+prop
        if key not in tables:
            continue
        item=tables[key]
        total=0.
        conditions=[]
        for index,group in enumerate(phases or [semi]):
            row=group['switch']
            voltage=cot['phase_data'][index]['high_block_V'] if phases else (
                cot['high_side_block_V'] if cot else op['V_sw_max'])
            residual=row.get('qr_turn_on',{}).get('valley_V',voltage)
            delta=0.
            if prop in ('crss','ciss'):
                value=_evaluate(key,item,(0.,voltage))
                row[prop+'_off_F']=value
                conditions.append(f'Vgs 0 V · Vds {voltage:.4g} V')
                total=max(total,value*1e12)
                continue
            if prop=='coss':
                energy=_energy(key,item,residual)
                delta=_replace(row,'P_coss',energy*f)
                conditions.append(f'0～{residual:.5g} V')
                if 'qr_turn_on' in row:
                    row['qr_turn_on'].update(energy_J=energy,capacitance_F=2*energy/residual**2 if residual else 0.,
                                             source='多维 Coss 分段积分',coss_binding=item)
            else:
                event='on' if prop=='eon' else 'off'
                rg=p.get('Rg_drive',2.)+p.get('Rg',1.5)+p['Rs_'+event]
                v=residual if event=='on' else voltage
                i=abs(row['gate']['I_'+event])
                energy=_evaluate(key,item,(abs(p['Vgs']),rg,v,i))
                delta=_replace(row,'P_sw_'+event,energy*f)
                row['Ptr' if event=='on' else 'Ptf']=energy*f
                if event=='on':
                    delta+=_replace(row,'P_coss',0.)
                    # A total Eon is not a measured capacitor energy.
                    row.pop('qr_turn_on',None)
                conditions.append(f'{v:.4g} V · {i:.4g} A · {rg:.4g} Ω')
            n=1 if phases else cot.get('phases',1)
            total+=n*energy*f
            if phases:
                group['P_total']+=delta
            semi['P_total']+=n*delta
        readout=prop in ('crss','ciss')
        log.append(_record(key,item,' / '.join(dict.fromkeys(conditions)),
                           '关断查值（仅参考）' if readout else '损耗合计',total,'pF' if readout else 'W'))


def _apply_diodes(p,res,tables,log):
    op,wf,semi=res['op'],res['wf'],res['semi']
    if op.get('llc'):
        for ref,kind in [('D1','rectifier'),('D_IN','input'),('D_OUT','output')]:
            if ref+':vf' in tables:
                res['diode_models'].append(dict(ref=ref,rail=None,kind=kind,
                    role='全桥共四颗' if ref=='D1' else '防反',P_rr=0.))
    for m in res['diode_models']:
        ref=m['ref']
        if not any(ref+':'+name in tables for name in ('vf','qrr')):
            continue
        rail=(m.get('rail') or 1)-1
        kind=m['kind']
        branch='freewheel' if kind=='freewheel' else 'diode'
        has_outputs=bool(res.get('outputs')) and kind!='input'
        slot=res['outputs'][rail] if has_outputs else None
        child=slot['op'] if slot else op
        waveform=wf['outputs'][rail] if slot else wf
        key=ref+':vf'
        if key in tables:
            item=tables[key]
            if kind=='input':
                current=wf['i_in']
            elif kind=='output':
                current=[child['I_out']]
            else:
                current=waveform['i_free' if branch=='freewheel' else 'i_d']
            data=_diode(key,item,current)
            power=data['P_cond']
            if kind=='input':
                res['P_din']=power
            elif kind=='output':
                if slot:
                    res['P_dout']+=power-slot['P_dout']
                    slot.update(P_dout=power,blocking=data)
                else:
                    res['P_dout']=power
            else:
                part=slot[branch] if slot else semi[branch]
                delta=_replace(part,'P_cond',power)
                part.update(data)
                semi['P_total']+=delta*(4 if op.get('llc') else 1)
                if slot:
                    slot['P_rectifier']+=delta
            m.update(data)
            log.append(_record(key,item,f"If 峰值 {data['I_max']:.5g} A",'单颗导通',power,'W'))
        key=ref+':qrr'
        if key in tables:
            item=tables[key]
            from semiconductor import device_stress
            vr=device_stress(child)[branch]['V_max']
            # Never invent a recovery current for a missing turn-off edge.
            current=np.asarray(waveform['i_free' if branch=='freewheel' else 'i_d'])
            edges=current[(current>0)&(np.roll(current,-1)<=0)]
            if not len(edges):
                raise ValueError(ref+' 没有找到关断前的正向电流，请核对波形')
            i=float(np.max(edges))
            q=_evaluate(key,item,(vr,item['slope'],i))
            power=q*vr*op['f_sw']
            part=slot[branch] if slot else semi[branch]
            delta=_replace(part,'P_rr',power)
            semi['P_total']+=delta
            if slot:
                slot['P_rectifier']+=delta
            m['P_rr']=power
            log.append(_record(key,item,f"{vr:.5g} V · {i:.5g} A · {item['slope']:g} A/µs",'恢复',power,'W'))
        if kind not in ('input','output'):
            if slot and rail+1==int(p.get('feedback_output',1)):
                semi[branch]=slot[branch]
            m['P_total']=m['P_cond']+m.get('P_rr',0.)


def apply_losses(p,res,tables):
    if not tables:
        return res
    log=res.setdefault('device_lut_usage',[])
    old=res['P_semi']+res['P_din']+res['P_dout']
    _apply_switches(p,res,tables,log)
    _apply_diodes(p,res,tables,log)
    missing={k for k in tables if k.startswith(('Q','D'))}-{u['ref']+':'+u['kind'] for u in log}
    if missing:
        raise ValueError('以下多维表没有匹配到实际损耗项，请核对位号。'+'、'.join(sorted(missing)))
    res['P_semi']=res['semi']['P_total']
    delta=res['P_semi']+res['P_din']+res['P_dout']-old
    if delta:
        res['P_total']+=delta
        res['P_in']=res['P_out']+res['P_total']
        res['eta']=res['P_out']/res['P_in']
        res['eta_delta']=res['eta']-res['eta_guess']
        res['P_in_delta']=res['P_in']-res['P_in_est']
    return res
