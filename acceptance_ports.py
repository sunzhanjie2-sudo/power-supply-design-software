"""Endpoint output-voltage evidence. Only regulation windows enter this projection."""
from __future__ import annotations

import math

from tolerance_metrics import output_measurements, resolve_external_limits

OUTPUT_METRICS = (
    ('voltage_low', '端口电压最小值', '>=', 'voltage_min', '正常稳压与负载阶跃，含已取得的错载角点。'),
    ('voltage_high', '端口电压最大值', '<=', 'voltage_max', '正常稳压与负载阶跃，含已取得的错载角点。'),
    ('ripple', '稳态输出纹波 Vpp', '<=', 'ripple_pp', '计算采用稳态低频纹波，仿真读取稳态端口峰峰值。'),
    ('transient', '双向负载阶跃 Vpp', '<=', 'transient_pp', '同一负载的双向阶跃取两段波形的最高值减最低值。'),
)


def criteria(p):
    from qr_bias import internal_port
    for index, targets in resolve_external_limits(p)['outputs'].items():
        if internal_port(p,int(index)):
            continue
        for suffix, title, operator, target, note in OUTPUT_METRICS:
            yield f'out{index}_{suffix}', f'OUT{index} {title}', operator, targets[target], note


def nominal_ports(snapshot, *, capture=True):
    res, op, p = snapshot['res'], snapshot['op'], snapshot['p']
    rails = op.get('output_ops') or [op]
    curves = [{} for _ in rails]
    readings = output_measurements(snapshot, resolve_external_limits(p), evidence=curves if capture else None)
    values, traces = {}, {}
    wf = res.get('wf') or {}
    waves = wf.get('outputs') or [wf]
    step = (res.get('loop') or {}).get('load_step') or {}
    for index, (rail, curve) in enumerate(zip(rails, curves), 1):
        for kind in ('ripple', 'voltage_low', 'voltage_high', 'transient'):
            key = f'out{index}_{kind}'
            row = readings[key]
            trace_key = kind
            if p.get('topology') == 'BUCK-BOOST':
                trace_key = {'voltage_low': 'voltage_high', 'voltage_high': 'voltage_low'}.get(kind, kind)
            trace = curve.get(trace_key)
            source = '双向负载阶跃' if kind == 'transient' else '满载稳态端口'
            wave = None
            if kind != 'transient' and index <= len(waves) and waves[index-1].get('vout_ripple') is not None:
                wave = 'steady'
            if not capture and kind == 'transient' and row['value'] is not None and step.get('feedback_output') == index:
                wave = f'OUT{index}/OUT{index}'
            if not capture and kind in ('voltage_low','voltage_high') and step.get('available'):
                source = '额定稳态与双向阶跃包络'
                wave = None  # An older snapshot does not identify which window supplied the extreme.
            if trace is not None:
                label = trace['excitation']
                wave = f'OUT{index}/{label}'
                traces[wave] = trace
                source = label + ' 10%↔90% 负载阶跃' + ('与稳态纹波包络' if kind != 'transient' else '')
                if kind == 'transient':
                    source += '（恒流，理想阶跃）'
            values[key] = dict(value=row['value'], complete=row['complete'] and row['value'] is not None,
                               condition=source, reason=row['reason'], wave=wave if row['value'] is not None else None,
                               comparison_key=('step-10-90-pair', trace['excitation'], '恒流', 0., '其余输出保持各自满载')
                               if kind == 'transient' and trace is not None else None)
    return dict(values=values, traces=traces)


def _valid(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _extreme(values, key, value, condition, wave, comparison_key=None):
    if not _valid(value):
        return
    item = values.get(key)
    if item is None or not _valid(item['value']) or (
        value < item['value'] if key.endswith('_low') else value > item['value']
    ):
        values[key] = dict(value=value, condition=condition, wave=wave, comparison_key=comparison_key,
                           complete=item['complete'] if item else False)


def _corners(values, records, *, simulated=False):
    for row in records:
        valid = row.get('settled') if simulated else row.get('status') == 'ok'
        if not valid:
            continue
        volts = row.get('simulation' if simulated else 'voltages') or []
        loads = tuple(row.get('powers') or ())
        known = bool(loads) and all(_valid(w) for w in loads)
        powers = '、'.join(f'OUT{i} {w:g} W' for i,w in enumerate(loads,1)) if known else ''
        label = '错载 ' + str(row.get('id', '')) + (f' · {powers}' if powers else '')
        for idx, v in enumerate(volts, 1):
            for which in ('low', 'high'):
                _extreme(values, f'out{idx}_voltage_{which}', v, label, 'corners',
                         ('corner-dc', *loads) if known else None)


def calculation_values(case, p):
    res = case.get('result') or case.get('res') or {}
    if not res or case.get('error'):
        return {}
    saved = res.get('acceptance_ports')
    if saved is None:
        # Older saved snapshots have no state-space models. Use only their
        # recorded feedback step and waveform; never launch a solve to view a report.
        saved = nominal_ports(dict(p=case.get('p') or p, op=res.get('op') or {}, res=res), capture=False)
    values = {k: dict(v) for k, v in saved['values'].items()}
    cross = res.get('cross_regulation') or {}
    _corners(values, cross.get('cases', ()))
    for key, item in values.items():
        if key.endswith(('_low', '_high')) and _needs_corners(p) and not cross.get('complete'):
            item.update(complete=False, reason='各路负载规格不同，尚缺完整错载角点。')
    return values


def _needs_corners(p):
    rails = p.get('outputs') or []
    return len(rails) > 1 and any(rail.get('P_out_min', rail.get('P_out')) != rail.get('P_out') for rail in rails)


def attach_simulation_verdicts(evidence, p):
    from engineering_acceptance import _judge
    targets = list(criteria(p))
    for case in evidence['cases']:
        if case.get('fault_test'):
            continue
        readings = simulation_values(case, p)
        rows = []
        for key, title, operator, limit, _ in targets:
            reading = readings.get(key) or {}
            value = reading.get('value')
            status, margin = _judge(value, dict(comparison=operator, limit=limit))
            if status == 'pass' and not reading.get('complete'):
                status, margin = 'undefined', None
            rows.append(dict(id=key, name=title, comparison=operator, limit=limit, value=value,
                             margin=margin, status=status, condition=reading.get('condition') or '缺少合格窗口'))
        case['output_acceptance'] = rows


REPORT_COLUMNS = ('验收项', '限值 / V', '仿真 / V', '裕量 / V', '结论', '取值工况')


def report_cells(case):
    def fmt(value):
        return '—' if value is None else f'{value:.5g}'
    for row in case.get('output_acceptance', ()):
        limit = '未指定' if row['limit'] is None else (
            ('≥ ' if row['comparison'] == '>=' else '≤ ') + fmt(row['limit']))
        yield (row['name'], limit, fmt(row['value']), fmt(row['margin']),
               {'pass':'满足','review':'超限','undefined':'待补'}[row['status']], row['condition'])


def simulation_values(case, p=None):
    """Use qualified terminal samples and an actual pair of 10/90% events per port."""
    values, steady, paired = {}, set(), set()
    black = case.get('black_box') or {}
    llc = case.get('measured') or {}
    llc_ok = case.get('status') == '完成' and llc.get('ready') and llc.get('no_gate_overlap')
    if llc_ok:
        ports = [dict(rail=1, steady_min_v=llc.get('output_min_V'), steady_max_v=llc.get('output_max_V'),
                      steady_pp_v=llc.get('ripple_Vpp'))]
    elif case.get('complete') and case.get('nominal_comparable') and black.get('steady_qualified') and not case.get('protection_stop'):
        ports = black.get('ports', ())
    else:
        # The dedicated balanced-load test has its own initial state and
        # qualification. Its evidence can survive an unsettled full-load run.
        ports = ()
    for port in ports:
        idx = port['rail']
        if _valid(port.get('steady_min_v')) and _valid(port.get('steady_max_v')):
            for which, field in (('low', 'steady_min_v'), ('high', 'steady_max_v')):
                _extreme(values, f'out{idx}_voltage_{which}', port[field], '满载稳态端口', 'steady')
            steady.add(idx)
        pp = port.get('steady_pp_v')
        if _valid(pp):
            values[f'out{idx}_ripple'] = dict(value=pp, complete=True, condition='满载稳态端口峰峰值', wave='steady')
    transient = case.get('load_transient') or {}
    groups = transient.get('response_by_port') if transient.get('complete') and transient.get('available') else {}
    if not groups and transient.get('complete') and transient.get('available'):
        groups = {str(transient.get('feedback_output', 1)): transient.get('events', ())}
    if case.get('dynamic_status') == '完成' and not (case.get('dynamic') or {}).get('fault'):
        groups = {'1': [dict(rail=1, before=b, after=a, min_v=s.get('min_V'), max_v=s.get('max_V'),
                             stable_before=s.get('pre_in_band')) for s in case['dynamic'].get('load_steps', ())
                        for direction, b, a in (('10→90%', .1, .9), ('90→10%', .9, .1))
                        if s.get('direction') == direction]}
    for port, events in (groups or {}).items():
        idx = int(port)
        pair = {}
        for event in events:
            transition = event.get('before'), event.get('after')
            if (event.get('rail') == idx and transition in ((.1, .9), (.9, .1)) and event.get('stable_before')
                    and not event.get('error') and _valid(event.get('min_v')) and _valid(event.get('max_v'))):
                pair[transition] = event
        if len(pair) != 2:
            continue
        source = f"OUT{transient.get('feedback_output', 1)} 10%↔90% 负载阶跃"
        mode, slew = transient.get('load_model'), transient.get('slew_s')
        if mode:
            edge = f'，边沿 {slew*1e6:.3g} µs' if _valid(slew) else ''
            source += f'（{mode}{edge}）'
        low = min(e['min_v'] for e in pair.values())
        high = max(e['max_v'] for e in pair.values())
        for which, v in (('low', low), ('high', high)):
            _extreme(values, f'out{idx}_voltage_{which}', v, source, 'step')
        values[f'out{idx}_transient'] = dict(value=high-low, complete=True, condition=source, wave='step',
                                            comparison_key=('step-10-90-pair', f"OUT{transient.get('feedback_output', 1)}",
                                                            mode, slew, transient.get('other_outputs'))
                                            if mode and _valid(slew) and transient.get('other_outputs') else None)
        values[f'out{idx}_transient']['directions'] = [
            dict(direction=f'{before:.0%}→{after:.0%}', low=event['min_v'], high=event['max_v'],
                 recovery_s=event.get('recovery_s'), band_pct=transient.get('band_pct'),
                 hold_s=event.get('hold_s'), excitation=f"OUT{transient.get('feedback_output',1)}")
            for (before,after),event in sorted(pair.items())]
        paired.add(idx)
    cross = case.get('cross') or {}
    _corners(values, cross.get('records', ()), simulated=True)
    for key, item in values.items():
        if key.endswith(('_low', '_high')):
            idx = int(key.partition('_')[0][3:])
            needs_corners = _needs_corners(p or {}) or bool(cross.get('records'))
            item['complete'] = idx in steady & paired and (not needs_corners or cross.get('simulation_complete', False))
            if not item['complete']:
                item['reason'] = '端口包络仅含已有观测，需补齐稳态、双向阶跃或已选择的错载窗口。'
    return values
