"""Shared feasibility and evidence projection. No simulation or I/O here."""
from __future__ import annotations

import math


def controller_check(p, vin, op=None):
    """Screen configured controller limits. A clear screen is not a start-up test."""
    from voltage_nodes import input_drop
    from nonisolated import is_enabled, profile
    from cot_settings import active
    op = op or {}
    topology = p.get('topology')
    bus = float(vin) - input_drop(p)
    result = dict(bus_V=bus, input_V=float(vin), issues=[], checks=[], notes=[])
    def check(key, ok, detail, action, kind='regulation'):
        item = dict(key=key, ok=bool(ok), detail=detail, action=action, kind=kind)
        result['checks'].append(item)
        if not ok:
            result['issues'].append(item)

    def supply(key, voltage, threshold, name, action):
        check(key, voltage > threshold, f'{name} {voltage:.4g} V，须高于 {threshold:.5g} V', action, 'startup')

    if topology == 'LLC':
        supply('llc_uvlo',bus,p.get('llc_uvlo',0.),'LLC 母线','核对输入压降和母线欠压设置')
        result['notes'].append('开关模型采用外部偏置，未验证高压自启动。')
        return result
    if active(p):
        result['notes'].append('COT 需核对最短导通与关断、谷值限流及各相电流。未用定频 PWM 门槛代判。')
        return result
    if topology not in ('QR-FLYBACK','FLYBACK','ACF-FORWARD','BOOST','BUCK'):
        return result
    noniso = is_enabled(p)
    if topology in ('BUCK','BOOST') and not noniso:
        return result
    if p.get('feedback_mode') == 'PSR-MP6005':
        result['notes'].append('PSR 采样计算仅用于原边反馈，尚未验证整机开关启动。')
        return result
    if not p.get('spice_config'):
        return result
    try:
        from spice_export import normalize_settings
        s = normalize_settings(p['spice_config'])
        if noniso:
            d = profile(p)
            check('input_range', d['vmin'] <= vin <= d['vmax'],
                  f"{d['name']} 输入 {vin:g} V，原型适用 {d['vmin']:g}–{d['vmax']:g} V",
                  '检查参考型号与输入范围', 'model')
            if d['id']==3 and s['niso_pin_behavior']:
                from controller_pins import lm5022_uvlo
                on,off = lm5022_uvlo(s)
                result.update(start_V=on, hold_V=off, can_hold=bus>off)
                check('niso_uvlo_top_k',bus>on,
                      f'LM5022 母线 {bus:.5g} V，冷启动须高于 {on:.5g} V，维持须高于 {off:.5g} V',
                      '在仿真配置中心核对 UVLO 上下臂及输入防反压降','startup')
            elif not s['niso_pin_behavior']:
                result['notes'].append('沿用兼容模型，未启用额外引脚行为。')
        if topology=='QR-FLYBACK':
            from qr_spice_settings import cs_ceiling
            if s['qr_vcc_mode']:
                from qr_bias import charge_time
                # The helper also checks the asymptote before evaluating log().
                rails=op.get('outputs') or p.get('outputs') or []
                if len(rails)<2:
                    raise ValueError('辅助供电缺少 OUT2')
                try:
                    seconds=charge_time(p,s,rails[1],voltage=vin)
                except ValueError as exc:
                    check('qr_vcc_start_r',False,str(exc),'检查启动电阻、启动电流和辅助绕组','startup')
                else:
                    result['charge_s']=seconds
                    check('qr_vcc_start_r',True,f'预计 VCC 充电 {seconds*1e3:.3g} ms','核对启动仿真')
                bias=op.get('qr_bias') or {}
                if bias.get('vcc_V') is not None:
                    supply('qr_uvlo_off_v',bias['vcc_V'],s['qr_uvlo_off_v'],'OUT2 稳态 VCC','核对辅助绕组匝数和接管波形')
            else:
                supply('qr_vcc_v',s['qr_vcc_v'],s['qr_uvlo_on_v'],'理想 VCC','核对 QR 供电与启动门槛')
            ceiling=cs_ceiling(s,bus)
            result['notes'].append('QR 环路为低频等效计算，光耦动态、延时和离散跳谷需另核。')
        else:
            if 'Vgs' in p:
                supply('uvlo',p['Vgs'],s['uvlo'],'驱动供电', '检查驱动电压和 VCC 欠压阈值')
            ceiling=s['cs_limit']
            if op and op.get('f_sw') and op.get('D') is not None:
                freq=s['frequency_hz'] or op['f_sw']
                on=op['D']/freq
                tmin=(max(s['min_on_ns'], s['blanking_ns'])+s['delay_ns'])*1e-9
                check('duty_max',op['D']<=s['duty_max']+1e-10,
                      f"需要占空比 {op['D']:.2%}，上限 {s['duty_max']:.2%}",'核对匝比、输入电压和占空比限制')
                check('min_on_ns',on>=tmin,
                      f'需要导通 {on*1e9:.4g} ns，消隐、最短导通与延迟合计下限 {tmin*1e9:.4g} ns',
                      '检查频率、前沿消隐及跳脉冲工作方式')
        if ceiling and op and op.get('I_sw_pk') is not None and p.get('Rs',0)>0:
            cs=op['I_sw_pk']*p['Rs']
            check('cs_limit',cs<=ceiling,
                  f'标称峰值采样 {cs:.4g} V，逐周期限值 {ceiling:.4g} V',
                  '核对采样电阻、励磁电感和限流波形，含滤波及传播延时')
        elif topology=='QR-FLYBACK' and ceiling<=0:
            check('qr_cs_clamp_v',False,'QR 前馈使允许峰值降至零','核对 CS 和母线前馈分压')
        elif not ceiling:
            result['notes'].append('仿真限流值由峰值自动估算，尚需核对实际芯片。')
    except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
        check('controller',False,'控制参数待复核 · '+str(exc),'检查仿真配置中心的控制器设置','model')
    return result


def project_review(snapshot, p, cases, simulations, tolerance=None, *, simulation_supplied=False):
    """Retain nominal metrics separately from prerequisites and tolerance."""
    summary=snapshot['summary']
    notes=snapshot['evidence_notes']
    checks={}
    blockers=[]
    warnings=[]
    incomplete=[]
    for key, inkey in (('Vinmin','V_in_min'),('Vinmax','V_in_max')):
        case=cases.get(key) or {}
        op=(case.get('result') or {}).get('op')
        data=controller_check(p,p[inkey],op)
        checks[key]=data
        for issue in data['issues']:
            blockers.append(f"{key} · {issue['detail']}。{issue['action']}。")
        warnings.extend(data['notes'])
        sim=simulations.get(key) or {}
        if sim and (sim.get('complete') is False or sim.get('protection_stop')):
            incomplete.append(key)
            warnings.append(f'{key} 已导入仿真未完成或触发保护，检查启动或稳态窗口。')
        elif snapshot['simulation_matched'] and not sim:
            incomplete.append(key)
            warnings.append(f'{key} 缺少对应输入端点的仿真工况。')
    snapshot['working_points']=checks
    summary['endpoint_label']=summary['label']
    if blockers:
        start=any(i['kind']=='startup' for c in checks.values() for i in c['issues'])
        summary.update(state='review',label='启动条件不满足' if start else '工作点需复核')
        notes[:0]=blockers+['工作点条件未满足，下列稳态读数仅供试算。']
    elif incomplete and summary['state']=='pass':
        summary.update(state='undefined',label='仿真未完成，待复核')
    rows=snapshot['rows']
    evidence={}
    for source in ('calculation','simulation','measurement'):
        states=[cell['states'].get(source) for row in rows for cell in row['cases'].values()]
        evidence[source]=dict(valid=sum(st in ('pass','review') for st in states),
                              failed=states.count('review'),stale=states.count('stale'))
    snapshot['coverage_by_source']=evidence
    calculated=evidence['calculation']
    summary['nominal_label']=('超限' if calculated['failed'] else '已计算项满足'
                              if calculated['valid'] else '未计算')
    if blockers:
        summary['nominal_label']='仅供试算'
    stale_sim=simulation_supplied and not snapshot['simulation_matched']
    summary['simulation_label']=('未完成' if incomplete else '已失效' if stale_sim else
        '示例冷启动' if snapshot['startup_reference_matched'] else '已匹配' if snapshot['simulation_matched'] else '未导入')
    boundary='未运行'
    if tolerance:
        same=tolerance.get('input_fingerprint')==snapshot['input_fingerprint']
        if same and tolerance.get('external_limits') is not None:
            from tolerance_metrics import resolve_external_limits
            same=tolerance['external_limits']==resolve_external_limits(p)
        if not same:
            boundary='输入已变，需重算'
        else:
            stage=tolerance.get('boundary') or {}
            failed=[x for x in tolerance.get('rows',[]) if x.get('status')=='review']
            if failed or stage.get('status')=='review':
                boundary='超限'
                if summary['state']!='review':
                    summary.update(state='review',label='硬件容差越界')
                names='、'.join(str(r.get('name') or r.get('id')) for r in failed[:3])
                summary['boundary_issue']=names or '已检查的偏差组合'
                notes.append('容差超限 · '+summary['boundary_issue']+'。请在硬件容差页查看偏差组合。')
            else:
                boundary='已覆盖边界满足' if stage.get('status')=='within' else '边界待复核'
    summary['boundary_label']=boundary
    def describe(key,label):
        record=evidence[key]
        value=str(record['valid'])
        if key=='simulation' and summary['simulation_label'] in ('未完成','已失效','示例冷启动'):
            value+='（'+summary['simulation_label']+'）'
        if record['stale']:
            value+=f"（另有 {record['stale']} 失效）"
        if record['failed']:
            value+=f"（{record['failed']} 超限）"
        return label+' '+value
    counts='　'.join(describe(k,label) for k,label in
                     [('calculation','计算'),('simulation','仿真'),('measurement','实测')])
    summary['evidence_line']=f'{counts}　容差 {boundary}'
    summary['blockers']=blockers
    notes.extend(dict.fromkeys(warnings))
    notes.append('按有效指标端点计数，同一端点可以有多种证据。'+summary['evidence_line'])
    # Rank dimensionless headroom, not volts against amperes. Exclude binary flags.
    ranked=[]
    for row in rows:
        for key,cell in row['cases'].items():
            if not cell['limit'] or cell['margin'] is None or not row['unit']:
                continue
            ratio=cell['margin']/abs(cell['limit'])
            if math.isfinite(ratio):
                ranked.append(dict(id=row['id'],endpoint=key,relative=ratio,margin=cell['margin'],
                                   name=row['name'],unit=row['unit']))
    snapshot['priorities']=sorted(ranked,key=lambda x:x['relative'])
    return snapshot
