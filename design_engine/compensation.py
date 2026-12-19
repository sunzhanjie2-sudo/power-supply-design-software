"""Standard-value compensation search on the existing two-endpoint power stage."""
from __future__ import annotations

from itertools import product
import math

from .contracts import content_hash, json_value
from .preferred_values import E12, E24, standard
from .retuning import compensation_fields
from .service import _parameters, SpecValidationError
from .snapshot_copy import snapshot_copy
from .variants import _bundle

SCHEMA = 'power-design.compensation.v1'
# The order is also the order of the physical components in the reverse editor.
_NETWORKS = {
    'opamp3': ('R1', 'Vref', 'R2', 'R3', 'C1', 'C2', 'C3'),
    'gm3': ('gm', 'R1', 'R2', 'R3', 'C1', 'C2', 'C3'),
    'tl431nf': ('CTR', 'R_LED', 'Rpullup', 'Copto', 'R1', 'R2', 'R3', 'C1', 'C2', 'C3'),
    'tl431f': ('CTR', 'R_LED', 'Rpullup', 'Copto', 'R1', 'C1', 'R_pz', 'C_pz', 'C2'),
}
_NOMINAL_COUNT = 16
_FINALISTS = 3


def _targets(p, rail, options):
    from tolerance_metrics import resolve_external_limits
    limits = resolve_external_limits(p)['outputs'][str(rail)]
    defaults = dict(fc_Hz=p.get('fc_target'), pm_deg=p.get('pm_target', 60.),
                    transient_V=limits['transient_pp'], band_pct=25., r_pct=1., c_pct=10.,
                    gain_pct=0.)
    if not isinstance(options, dict) or options.keys() - defaults.keys():
        raise ValueError('目标须为对象，允许字段为 ' + ', '.join(defaults))
    t = dict(defaults, **options)
    for key, value in t.items():
        if key == 'transient_V' and value is None:
            continue
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f'{key} 需要非负有限数值')
    if not t['fc_Hz'] or not 0 < t['pm_deg'] < 180 or t['transient_V'] == 0:
        raise ValueError('请提供正的穿越频率和阶跃限值，相位裕度目标须在 0° 与 180° 之间')
    if max(t[k] for k in ('r_pct', 'c_pct', 'gain_pct', 'band_pct')) >= 100:
        raise ValueError('频率允许偏差与容差百分数须小于 100')
    if limits['transient_pp'] is not None:
        t['transient_V'] = min(limits['transient_pp'], t['transient_V'] or math.inf)
    return t


def _state(spec, p):
    from example_catalog import example_feedback_defaults
    if '__comp' in spec:
        state = spec['__comp']
        if not isinstance(state, dict) or state.get('dir', 'fwd') not in ('fwd', 'rev'):
            raise ValueError('补偿网络或计算方向无效')
        if state.get('type2') and state.get('dir') != 'rev':
            raise ValueError('请先退出简化 PI 支路，再按环路页的二型或三型网络选配')
        return state, 'project'
    state = example_feedback_defaults(p).get('__comp')
    if state:
        return state, 'example-default'
    return dict(topo='opamp3', dir='fwd', vars=dict(R1=dict(v=10., u='k'), Vref=dict(v=2.5))), 'opamp-default'


def _reverse(key, parts):
    from compensation_report import UNITS
    fields = {}
    for name in _NETWORKS[key]:
        value = float(parts[name])
        unit = ''
        if name.startswith('R') and value >= 1e3:
            unit = 'k'
        elif name.startswith('C') and name != 'CTR':
            unit = 'n' if value == 0 or value >= 1e-9 else 'p'
        elif name == 'gm':
            unit = 'm'
        fields[name] = dict(v=value/UNITS[unit], u=unit)
    return dict(topo=key, dir='rev', type2=False, vars=fields)


def _evaluate(p, op, key, parts, kind, optical=None):
    """Reverse the actual SI values using exactly the editor and report model."""
    from compensation_report import compensation_snapshot
    from comp_design import controller_updates
    state = _reverse(key, parts)
    if optical is not None:
        state['opto'] = optical
    network = compensation_snapshot(p, op, state)
    ev = network['realized']
    if not network.get('component_values_valid', network['buildable']) or not all(math.isfinite(ev[k]) and ev[k] > 0
                                           for k in network['active_fields']):
        raise ValueError('当前网络的有效增益或零极点不可实现')
    updates = controller_updates(ev)
    if updates.pop('controller_type') != kind:
        raise ValueError('反推的网络阶数与当前环路不一致')
    return updates, state, network


def _standard_pair(name, value):
    series, low, high = (E24, 10., 1e7) if name.startswith('R') else (E12, 1e-12, 1e-5)
    if not math.isfinite(value) or not low <= value <= high:
        return ()
    return tuple(dict.fromkeys(standard(value, series, up) for up in (False, True)))


def _candidates(p, state, cases, target, fields, kind):
    """Generate independent branches from the current design and K-factor seeds.

    The single-frequency score only orders the shortlist. No reported margin,
    transient or pass flag comes from this ordering calculation.
    """
    from calculation_scheduler import check_calculation_cancelled
    from compensation_report import compensation_snapshot, network_key
    from loop_tuning import kfactor_tune
    from plants import make_compensator
    key = network_key(state.get('key') or state.get('topo'))
    op = cases[0]['result']['op']
    reverse = state.get('dir') == 'rev'
    initial = compensation_snapshot(p, op, state)
    fixed = initial['parts']
    if key == 'opamp3' and 'Vref' not in fixed:
        raise ValueError('普通运放反推需填写分压参考电压 Vref')
    # Reconstruct forward inputs for reverse-mode projects. Divider and bias
    # remain fixed, even when a gm type III seed implies a different divider.
    inputs = dict(fixed)
    if key == 'gm3':
        inputs['R1u'] = fixed['R1']
    forward = dict(topo=key, dir='fwd', vars={k:dict(v=v) for k,v in inputs.items()
                   if k in ('R1', 'R1u', 'R2', 'Vref', 'gm', 'R_LED', 'CTR', 'Copto', 'Rpullup')})
    optical = state.get('opto')
    if optical is not None:
        forward['opto'] = optical
    adjustable = {'R3', 'C1', 'C2', 'C3', 'R_pz', 'C_pz'}
    if key != 'gm3':
        adjustable.add('R2')
    # In forward fast-lane design R_LED is a calculated gain-setting part.
    # In reverse mode it was entered explicitly and stays pinned.
    if key == 'tl431f' and not reverse:
        adjustable.add('R_LED')
    seeds = [fixed]
    fc, pm = target['fc_Hz'], target['pm_deg']
    plants = [c['models'][0] for c in cases]
    for plant in plants:
        for factor, offset in product((.85, 1., 1.15), (0., 6., 12.)):
            check_calculation_cancelled()
            try:
                tune = kfactor_tune(plant, fc*factor, pm+offset, kind)
                if tune['feasible']:
                    tuned = dict(p, **{k:tune[k] for k in fields})
                    seeds.append(compensation_snapshot(tuned, op, forward)['parts'])
            except (ValueError, ArithmeticError):
                continue
    # Scaling KP alone preserves the present pole/zero spacing.
    for ratio in (.7, .9, 1.1, 1.35, 1.7, 2., 2.4):
        try:
            seeds.append(compensation_snapshot(dict(p, KP=p['KP']*ratio), op, forward)['parts'])
        except (ValueError, ArithmeticError):
            continue
    frequency = 2j*math.pi*fc
    plant_gain = [complex(g(frequency)) for g in plants]
    pool = {}
    for seed in seeds:
        check_calculation_cancelled()
        if any(not math.isfinite(seed[k]) or seed[k] < 0 for k in adjustable if k in seed):
            continue
        names = [k for k in _NETWORKS[key] if k in adjustable and seed[k] > 0]
        choices = [_standard_pair(k, seed[k]) for k in names]
        for values in product(*choices):
            check_calculation_cancelled()
            parts = {k:float(seed[k] if k in adjustable else fixed[k]) for k in _NETWORKS[key]}
            parts.update(zip(names, values))
            identity = tuple(parts.values())
            if identity in pool:
                continue
            if any(not math.isfinite(v) or v < 0 or
                   (v == 0 and k not in ('R3','C1','C2','C3','C_pz','R_pz','Copto'))
                   for k,v in parts.items()):
                continue
            try:
                updates, _, network = _evaluate(p, op, key, parts, kind, optical)
                gc = complex(make_compensator(dict(p, **updates)).get_transfer_function()(frequency))
                def cost(g):
                    z = g*gc
                    angle = math.degrees(math.atan2(z.imag, z.real))
                    margin = 180 + (angle-360 if angle > 0 else angle)
                    return abs(math.log(abs(z))) + max(0., pm-margin)/40.
                score = max(cost(g) for g in plant_gain)
                if not network['buildable']:
                    score += 1e3
                if math.isfinite(score):
                    # Perturb the SI values decoded from the editable project.
                    # A direct E-series float can differ from v * unit by 1 ulp.
                    pool[identity] = (score, network['inputs'], names, updates)
            except (ArithmeticError, ValueError):
                continue
    if not pool:
        raise ValueError('当前网络没有有效的标准值组合，请检查补偿阶数、分压、光耦极点及目标频率')
    return key, sorted(pool.values(), key=lambda row:row[0])


def _closed_loop_stable(case):
    """Use the solver verdict, or check the unity-feedback poles for older loops."""
    stable = ((case.get('result') or {}).get('loop') or {}).get('closed_loop_stable')
    if stable is not None or not case.get('models'):
        return stable
    import control as ct
    poles = ct.poles(ct.feedback(case['models'][2], 1))
    return bool(len(poles) and all(math.isfinite(z.real) and z.real < 0 for z in poles))


def _measure(bundle, rail, target):
    from loop_acceptance import phase_margin_for_acceptance, phase_margin_passes, phase_margin_review_reason
    readings = []
    for case in bundle['cases']:
        record = dict(endpoint=case['id'], vin_V=case['voltage'], fc_Hz=None, min_pm_deg=None,
                      stable=None, transient_V=None, issues=[], target_misses=[])
        readings.append(record)
        err = case['error'] or case['loop_error']
        if err:
            record['issues'].append(err)
            continue
        res = case['result']
        loop = res.get('loop') or {}
        op = res['op']
        fc, pm = loop.get('fc'), phase_margin_for_acceptance(loop)
        stable = _closed_loop_stable(case)
        metric = res['acceptance_ports']['values'][f'out{rail}_transient']
        step = loop.get('load_step') or {}
        vpp = metric['value'] if metric['complete'] and step.get('available') else None
        record.update(fc_Hz=fc, min_pm_deg=pm, stable=stable, transient_V=vpp,
                      crossings=len(loop.get('all_crosses', ())))
        if not stable:
            record['issues'].append('闭环稳定性未通过')
        if not phase_margin_passes(pm):
            record['issues'].append(phase_margin_review_reason(loop) or '最小有效相位裕度须大于 45°')
        elif pm < target['pm_deg']:
            record['target_misses'].append('低于整定目标 PM')
        if not fc or not math.isfinite(fc):
            record['issues'].append('缺少有效的下降穿越频率')
        elif abs(fc / target['fc_Hz'] - 1.) > target['band_pct']/100:
            record['target_misses'].append('穿越频率偏离目标范围')
        ceiling = min(op['f_sw']/6., op.get('fc_recommended_max') or math.inf)
        if any(c['fc'] > ceiling for c in loop.get('all_crosses', ())):
            record['issues'].append('穿越频率超过本工况整定上限')
        if vpp is None or not math.isfinite(vpp):
            record['issues'].append(step.get('reason') or metric.get('reason') or '缺少反馈路双向阶跃')
        elif target['transient_V'] is not None and vpp > target['transient_V']:
            record['issues'].append('反馈路双向阶跃超过规格')
    return readings


def _score(cases, target):
    """Rank by constraints first, then the worst normalized bandwidth error."""
    def cost(c):
        fc = c['fc_Hz']
        f_err = abs(math.log(fc / target['fc_Hz'])) if fc and fc > 0 else 1e6
        pm_err = max(0., target['pm_deg'] - (c['min_pm_deg'] or 0.))/60.
        return f_err + pm_err
    return (sum(len(c['issues']) for c in cases),
            sum(len(c['target_misses']) for c in cases),
            max(cost(c) for c in cases),
            max(c['transient_V'] if c['transient_V'] is not None else math.inf for c in cases))


def _check_optical(cases, base, network, config):
    """Use each endpoint's actual pre-blocking feedback voltage for the LED supply."""
    if 'opto' not in network:
        return cases
    from optocoupler import check_bias
    for c, endpoint in zip(cases, base['cases']):
        op = endpoint['result']['op']
        vout = op.get('V_feedback', op.get('V_out_cap', op['V_out']))
        c['opto'] = check_bias(config, network['opto'], network['key'], vout,
                               network['parts']['R_LED'])
        c['issues'].extend(c['opto']['issues'])
    return cases


def _corners(p, base, key, kind, parts, names, rail, target, tick, optical=None):
    from calculation_scheduler import check_calculation_cancelled
    varied = {k:target['r_pct' if k.startswith('R') else 'c_pct'] for k in names}
    temps = [None]
    if optical is not None:
        temps = list(dict.fromkeys(optical[k] for k in ('cold_C', 'temp_C', 'hot_C')))
        varied.update(Rpullup=target['r_pct'], R_LED=target['r_pct'])
        if optical['r_bias_ohm']:
            varied['R_bias'] = target['r_pct']
    if target['gain_pct']:
        gain = 'gm' if key == 'gm3' else 'CTR'
        if gain not in parts:
            raise ValueError('当前运放没有独立 CTR 或 gm 容差，请将 gain_pct 设为 0')
        varied[gain] = target['gain_pct']
    varied = {k:v for k,v in varied.items() if v}
    trials = []
    op = base['cases'][0]['result']['op']
    # The bypass resistance affects the DC budget only. Share its loop solve
    # within this candidate, but check both physical biases independently.
    cache = {}
    patterns = list(product((-1, 1), repeat=len(varied)))
    if optical is not None and varied:
        patterns.insert(0, (0,)*len(varied))
    for temp, signs in product(temps, patterns):
        check_calculation_cancelled()
        offsets = {k:s*v for (k,v),s in zip(varied.items(), signs)}
        changed = dict(parts, **{k:parts[k]*(1+v/100) for k,v in offsets.items() if k != 'R_bias'})
        cfg = None if optical is None else dict(optical, temp_C=temp,
                    r_bias_ohm=optical['r_bias_ohm']*(1+offsets.get('R_bias', 0)/100))
        try:
            updates, _, network = _evaluate(p, op, key, changed, kind, cfg)
        except ValueError as exc:
            if optical is None:
                raise
            cases = [dict(endpoint=c['id'], vin_V=c['voltage'], fc_Hz=None, min_pm_deg=None,
                          transient_V=None, stable=None, issues=[str(exc)], target_misses=[])
                     for c in base['cases']]
        else:
            identity = tuple(sorted(updates.items()))
            if identity in cache:
                cases = snapshot_copy(cache[identity])
            else:
                cases = _measure(_bundle(dict(p, **updates), base), rail, target)
                if optical and len(cache) < 512 and all(not c['issues'] for c in cases):
                    cache[identity] = snapshot_copy(cases)
            _check_optical(cases, base, network, cfg)
        trials.append(dict(offset_pct=offsets, cases=cases, **({'temp_C':temp} if cfg else {})))
        tick('角点复核', len(trials), len(patterns)*len(temps))
    rows = [(trial, c) for trial in trials for c in trial['cases']]
    extrema = {}
    for name, choose in [('min_pm_deg', min), ('max_transient_V', max),
                         ('min_fc_Hz', min), ('max_fc_Hz', max)]:
        metric = 'fc_Hz' if name.endswith('fc_Hz') else 'transient_V' if name=='max_transient_V' else name
        if any(c[metric] is None for _,c in rows):
            extrema[name] = None
        else:
            trial, c = choose(rows, key=lambda item:item[1][metric])
            extrema[name] = dict(value=c[metric], endpoint=c['endpoint'], offset_pct=trial['offset_pct'])
            if optical:
                extrema[name]['temp_C'] = trial['temp_C']
    failures = sum(bool(c['issues']) for _,c in rows)
    misses = sum(bool(c['target_misses']) for _,c in rows)
    return dict(varied_pct=varied, count=len(trials), failed_endpoints=failures,
                off_target_endpoints=misses, extremes=extrema, trials=trials)


def _search(spec, options, tick):
    from calculation_scheduler import check_calculation_cancelled
    from plants import resolve_controller_type
    from power_kernel import BACKEND
    p = _parameters(spec)
    fields = compensation_fields(p)
    if not fields:
        return dict(ok=False, status='unsupported', message='仅适用于电压或峰值电流控制的常规二型、三型补偿。PSR、COT 和 LLC 使用专用整定。')
    kind = resolve_controller_type(p.get('controller_type','auto'), p['control_mode'])
    rail = int(p.get('feedback_output', 1)) if p.get('outputs') else 1
    state, source = _state(spec, p)
    if isinstance(options, dict) and 'opto' in options:
        options = dict(options)
        state = dict(state, opto=options.pop('opto'))
    optical = state.get('opto')
    if optical is not None:
        from optocoupler import settings
        optical, _ = settings(optical)
        state = dict(state, opto=optical)
    t = _targets(p, rail, options)
    p.update(fc_target=t['fc_Hz'], pm_target=t['pm_deg'])
    tick('建立双端工作点', 0, 1)
    base = _bundle(p)
    for c in base['cases']:
        if c['error'] or c['loop_error'] or not c['models'] or not base['fixed_hardware']:
            raise ValueError(c['error'] or c['loop_error'] or '无法固定同一套硬件或获得有效被控对象')
    baseline = _measure(base, rail, t)
    key, pool = _candidates(p, state, base['cases'], t, fields, kind)
    checked = []
    shortlist = pool[:_NOMINAL_COUNT]
    for i, (_, parts, names, updates) in enumerate(shortlist, 1):
        check_calculation_cancelled()
        cases = _measure(_bundle(dict(p, **updates), base), rail, t)
        if optical:
            _, _, net = _evaluate(p, base['cases'][0]['result']['op'], key, parts, kind, optical)
            _check_optical(cases, base, net, optical)
        checked.append(dict(parts=parts, tuned=names, updates=updates, cases=cases))
        tick('双端复算', i, len(shortlist))
    checked.sort(key=lambda row:_score(row['cases'], t))
    finalists = []
    for row in checked[:_FINALISTS]:
        corners = _corners(p, base, key, kind, row['parts'], row['tuned'], rail, t, tick, optical)
        row['corners'] = corners
        finalists.append(row)
        if (not corners['failed_endpoints'] and not corners['off_target_endpoints']
                and not any(c['issues'] or c['target_misses'] for c in row['cases'])):
            break
    def rank(row):
        corner = row['corners']
        risk = _score(row['cases'], t)
        return (bool(risk[0]), bool(corner['failed_endpoints']), risk[:2], corner['failed_endpoints'],
                corner['off_target_endpoints'], risk[2:])
    best = min(finalists, key=rank)
    corners = best['corners']
    proposed = dict(p, **best['updates'])
    # Recreate the actual editable project and independently solve both ends.
    # A mismatch must never lead to a write-back.
    _, reverse, network = _evaluate(p, base['cases'][0]['result']['op'], key, best['parts'], kind, optical)
    patch = dict(best['updates'], fc_target=t['fc_Hz'], pm_target=t['pm_deg'], __comp=reverse)
    restored = _parameters(dict(spec, **patch))
    if restored != proposed:
        raise ValueError('回写前校验发现工程参数发生额外变化')
    fresh_bundle = _bundle(restored)
    fresh = _check_optical(_measure(fresh_bundle, rail, t), fresh_bundle, network, optical)
    if fresh != best['cases']:
        raise ValueError('增量复算与独立重算不一致，请复核工况')
    best['cases'] = fresh
    meets = not any(c['issues'] or c['target_misses'] for c in fresh)
    ok = meets and not corners['failed_endpoints']
    notes = [note.replace('⑤页', '环路页').replace('⑨页', '补偿参数页') for note in network['notes']]
    if source != 'project':
        notes.append('工程未指定网络，采用普通运放、R1 = 10 kΩ、Vref = 2.5 V。请核对实际芯片。'
                     if source == 'opamp-default' else '工程未指定网络，采用隔离示例的光耦参数。请核对实际芯片。')
    if key == 'tl431f' and 'R_LED' in best['tuned']:
        notes.append('快车道 R_LED 由正向设计求出并参与选值，请复查 LED 偏置和光耦工作区。')
    if t['transient_V'] is None:
        notes.append('未设阶跃上限，只比较数值。')
    if corners['off_target_endpoints']:
        notes.append('存在偏离标称整定目标的容差角点，请对照最小裕度与穿越频率范围。')
    return dict(ok=ok, status='selected' if ok else 'review', backend=BACKEND, targets=t,
                input_id=content_hash(spec), topology=p['topology'], feedback_output=rail,
                controller_type=kind, network=key, network_source=source, baseline=baseline,
                counts=dict(screened=len(pool), computed=len(checked), corner_checked=len(finalists)),
                selection=best, updates=patch if ok else None, notes=notes,
                project_id=content_hash(dict(spec, **patch)) if ok else None,
                scope='nominal-targets-and-discrete-compensation-corners',
                **(dict(opto=optical) if optical else {}),
                excluded=(['controller_dc_command', 'opto_bandwidth_variation'] if optical else ['bias'])
                + ['divider_tolerance', 'power_stage_tolerance', 'simulation', 'engineering_acceptance'])


def design_compensation(spec, targets=None, *, cancelled=None, progress=None):
    """Independent preferred RC candidate. All units SI except degrees and percentages."""
    from calculation_scheduler import CalculationCancelled
    from input_voltage_range import _cancellation_scope
    try:
        with _cancellation_scope(cancelled):
            result = _search(spec, {} if targets is None else targets, progress or (lambda *_: None))
            errors = []
            data = json_value(result, errors)
            if errors:
                return dict(schema=SCHEMA, ok=False, status='error', numeric_diagnostics=errors)
            return dict(schema=SCHEMA, **data)
    except CalculationCancelled:
        raise
    except SpecValidationError as exc:
        return dict(schema=SCHEMA, ok=False, status='invalid', issues=exc.issues, message=str(exc))
    except (ValueError, TypeError, ArithmeticError, KeyError, IndexError, AttributeError, RuntimeError) as exc:
        return dict(schema=SCHEMA, ok=False, status='error', message=str(exc))


def compensation_project(spec, result):
    """Materialize a separate project only for the exact source used to select it."""
    if (result.get('schema') != SCHEMA or result.get('status') != 'selected' or not result.get('ok')
            or result.get('input_id') != content_hash(spec)):
        raise ValueError('没有通过复核的选配结果，或原工程已改变')
    project = snapshot_copy(dict(spec, **result['updates']))
    if content_hash(project) != result.get('project_id'):
        raise ValueError('候选工程与已复核的参数不符，请重新选配')
    _parameters(project)
    return project
