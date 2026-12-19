"""Read-only perturbations of one design. No Tk, no evidence write-back."""
from __future__ import annotations

from copy import deepcopy
import math

from calculation_scheduler import CalculationCancelled
from design_engine.service import prepare_endpoint_bundle
from engineering_acceptance import report_snapshot
from loop_acceptance import phase_margin_for_acceptance, phase_margin_passes


def _ratio(percent):
    value = float(percent)
    if not math.isfinite(value) or value <= 0:
        raise ValueError('请填写大于零的有限百分数。')
    return value / 100


def _pair(spec, cancel):
    bundle = prepare_endpoint_bundle(spec, include_loop=True, include_efficiency=False,
                                     include_cross_regulation=False, cancelled=cancel)
    for case in bundle['cases']:
        if case.get('error'):
            raise ValueError(f"{case['id']} · {case['error']}")
    return bundle


def capacitor_trial(spec, percent=90, cancel=lambda: False):
    """Perturb every capacitor in the feedback bank together, preserving ESR and ESL."""
    from capacitor_banks import bank, normalize
    from capacitor_impedance import bank_uses_curves
    ratio = _ratio(percent)
    original = deepcopy(spec)
    modified = deepcopy(original)
    index = int(spec.get('feedback_output', 1)) if spec.get('outputs') else 1
    rail = modified['outputs'][index-1] if modified.get('outputs') else modified
    caps = bank(rail)
    if bank_uses_curves(caps):
        raise ValueError('此组启用了阻抗曲线。请先核对偏压下的曲线，单改标称容量不足以模拟实际变化。')
    total = math.fsum(part['C'] for part in caps)
    rail['output_capacitors'] = [dict(part, C=part['C']*ratio) for part in caps]
    modified = normalize(modified)
    rows = []
    for sample in (original, modified):
        if cancel():
            raise CalculationCancelled()
        bundle = _pair(sample, cancel)
        report = report_snapshot(sample, bundle)
        if report['summary']['blockers']:
            raise ValueError('工作点需先复核。'+report['summary']['blockers'][0])
        rows.append({row['id']:row for row in report['rows']})
    points = []
    for key in (f'out{index}_transient', f'out{index}_ripple', 'phase_margin'):
        if not all(key in table for table in rows):
            continue
        row = rows[1][key]
        for endpoint, cell in row['cases'].items():
            if endpoint == 'Vinmax' and bundle.get('same_voltage'):
                continue
            base = rows[0][key]['cases'][endpoint]
            points.append(dict(id=key, name=row['name'], unit=row['unit'], endpoint=endpoint,
                               voltage=cell['V_in'], before=base['calculation'], after=cell['calculation'],
                               status=cell['states']['calculation'], limit=cell['limit'],
                               comparison=cell['comparison'], reason=cell.get('calculation_error') or cell.get('reason')))
    return dict(count=len(caps), rail=index, total=total, changed=ratio*total, points=points)


def preferred_rc(parts):
    """Round only AC compensation branches. Leave the DC divider and bias untouched."""
    from design_engine.preferred_values import standard, E12, E24
    result=dict(parts)
    for key in ('R2','R3','R_pz','C1','C2','C3','C_pz'):
        if parts.get(key,0)>0:
            series=E12 if key.startswith('C') else E24
            options=[standard(parts[key],series,direction) for direction in (False,True)]
            result[key]=min(options,key=lambda v:abs(parts[key]-v))
    return result


def opto_bias(parts, *, vdd, supply, vf, rbias, comp_min, comp_max, vce_min,
              ctr_min, ctr_max, ika_min, ika_max, vka_min, vka_max, if_max):
    """Static envelope of the drawn TL431 + LED circuit. V, A, Ω, CTR in A/A.

    Assumes negligible dc loading at COMP and constant LED drop. The bias
    resistor shunts the LED, not the TL431. A missing resistor is open.
    """
    led, pull = parts['R_LED'], parts['Rpullup']
    positive=(vdd,supply,vf,comp_min,comp_max,vce_min,ctr_min,ctr_max,ika_min,ika_max,
              vka_min,vka_max,if_max,led,pull)
    if not all(math.isfinite(v) and v>0 for v in positive) or (
            rbias is not None and not (math.isfinite(rbias) and rbias>0)):
        raise ValueError('偏置电压、电流、阻值和 CTR 必须为正数。未装并联电阻时留空。')
    if not (comp_min<=comp_max<vdd and ctr_min<=ctr_max and ika_min<=ika_max and vka_min<=vka_max):
        raise ValueError('请核对各组上下限。COMP 上限须低于原边上拉电源。')
    bypass=vf/rbias if rbias else 0.
    rows=[]
    for comp in dict.fromkeys((comp_min,comp_max)):
        for ctr in dict.fromkeys((ctr_min,ctr_max)):
            ic=(vdd-comp)/pull
            current=ic/ctr
            cathode=current+bypass
            required=supply-vf-cathode*led
            issues=[]
            if comp<vce_min:
                issues.append('光耦 VCE 过低')
            if current>if_max:
                issues.append('LED 电流超限')
            if cathode<ika_min:
                issues.append('阴极电流不足')
            if cathode>ika_max:
                issues.append('阴极电流过大')
            if required<vka_min:
                issues.append('阴极电压余量不足')
            if required>vka_max:
                issues.append('阴极电压超限')
            rows.append(dict(comp=comp,ctr=ctr,ic=ic,led=current,ika=cathode,vka=required,issues=issues))
    return rows


def compensation_trial(spec, state, percent=80, cancel=lambda: False, *, preferred=False):
    """Freeze the RC network once. Only the optocoupler's small-signal CTR changes."""
    from compensation_report import compensation_snapshot
    import comp_design
    from cot_settings import active
    from design_api import loop_margins_for
    if active(spec) or spec.get('feedback_mode') == 'PSR-MP6005' or spec.get('topology')=='LLC':
        raise ValueError('本项仅用于 TL431 与光耦副边反馈网络。')
    ratio = _ratio(percent)
    cases = _pair(deepcopy(spec), cancel)['cases']
    first = cases[0]
    network = compensation_snapshot(first['p'], first['result']['op'], state)
    if network['key'] not in ('tl431nf','tl431f'):
        raise ValueError('请在补偿参数页选择与电路一致的 TL431 与光耦网络。')
    if not network['buildable']:
        raise ValueError('当前网络不能实现。'+' '.join(network['notes']))
    parts = network['parts']
    fitted = preferred_rc(parts) if preferred else parts
    altered = dict(fitted, CTR=parts['CTR']*ratio)
    gains = {}
    if 'opto' in network:
        from optocoupler import check_bias, operating_point
        cfg = state['opto']
        for rc in (fitted, altered):
            point = operating_point(cfg, rc['CTR'], rc['Rpullup'])
            for case in cases:
                op = case['result']['op']
                vout = op.get('V_feedback', op.get('V_out_cap', op['V_out']))
                bias = check_bias(cfg, point, network['key'], vout, rc['R_LED'])
                if bias['issues']:
                    raise ValueError(f"{case['id']} · " + '、'.join(bias['issues']))
            gains[rc['CTR']] = point['ctr_ac']
    def evaluate(rc):
        if gains:
            rc = dict(rc, CTR=gains[rc['CTR']])
        if network['key']=='tl431nf':
            return comp_design.tl431_nf_eval(*(rc[k] for k in
                ('CTR','Rpullup','Copto','R_LED','R1','R2','R3','C1','C2','C3')))
        return comp_design.tl431_f_eval(*(rc[k] for k in
            ('CTR','Rpullup','Copto','R_LED','R1','C1','R_pz','C_pz','C2')))
    perturbed=evaluate(altered)
    variants=[('target',None),('nominal',network['realized'])]
    if preferred:
        variants.append(('preferred',evaluate(fitted)))
    variants.append(('changed',perturbed))
    points = []
    for case in cases:
        if cancel():
            raise CalculationCancelled()
        if points and case['V_in']==points[0]['voltage']:
            continue
        p, op = case['p'], case['result']['op']
        from operating_checks import controller_check
        check=controller_check(p,case['V_in'],op)
        if check['issues']:
            raise ValueError('请先核对工作点。'+check['issues'][0]['detail'])
        point = dict(voltage=case['V_in'], endpoint=case['id'])
        for key, realized in variants:
            if cancel():
                raise CalculationCancelled()
            inputs = dict(p)
            if realized is not None:
                inputs.update(KP=realized['KP'], controller_type=network['controller_type'])
                for name in ('z1','z2','p1','p2'):
                    corner = realized['w'+name]
                    if math.isfinite(corner):
                        inputs['f'+name] = corner/math.tau
            loop = loop_margins_for(inputs, op)
            pm = phase_margin_for_acceptance(loop)
            if loop.get('closed_loop_stable') is False or not loop['all_crosses']:
                pm = None
            point[key] = dict(fc=loop['fc'], pm=pm, passes=phase_margin_passes(pm))
        points.append(point)
    return dict(points=points, parts=parts, changed=altered['CTR'], notes=network['notes'],
                **(dict(ctr_ac=(gains[parts['CTR']], gains[altered['CTR']])) if gains else {}),
                preferred={k:v for k,v in fitted.items() if parts[k]!=v},rounded=preferred,
                reverse=state.get('dir'), network=network['key'])
