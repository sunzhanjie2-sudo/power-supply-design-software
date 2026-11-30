"""Interactive traces from a prepared design report and its bound evidence."""
import re

import numpy as np

from acceptance_port_plot import device_series, series
from engineering_acceptance import _endpoint_simulations
from report_acceptance_tables import SOURCE_NAMES, _condition, display


def _trace(views, key, title, group, case, x, y, *, axes, scale=1., guide=None, log=False, condition=None):
    if key in views and case in views[key]['traces']:
        return key
    if x is None or y is None:
        return None
    xv, yv = np.asarray(x, dtype=float)*scale, np.asarray(y, dtype=float)
    if (xv.ndim != 1 or xv.shape != yv.shape or len(xv) < 2 or not np.isfinite(xv).all()
            or not np.isfinite(yv).any() or np.any(np.diff(xv) < 0) or xv[0] >= xv[-1]
            or (log and xv[0] <= 0)):
        return None
    view = views.setdefault(key, dict(title=title, group=group, axes=axes, log=log, traces={}))
    view['traces'][case] = dict(x=xv.tolist(), y=[float(v) if np.isfinite(v) else None for v in yv],
                               guide=guide, condition=condition)
    return key


def _loop_charts(views, case):
    loop = (case.get('result') or {}).get('loop') or {}
    if len(loop.get('gains', ())) < 3 or len(loop.get('phases', ())) < 3:
        return
    amplitude = 20 * np.log10(np.maximum(np.abs(loop['gains'][2]), 1e-300))
    for key, title, values, unit, guide in (
            ('bode-gain', '开环增益', amplitude, '增益 / dB', (0, '0 dB')),
            ('bode-phase', '开环相位', loop['phases'][2], '相位 / °', (-180, '−180°'))):
        _trace(views, key, title, '计算 · 环路', case['id'], loop.get('f'), values,
               axes=('频率 / Hz', unit), log=True, guide=guide)


def _switch_charts(views, case):
    result = case.get('result') or {}
    wave = result.get('wf') or {}
    for key, title, unit in (('i_sw', '主开关电流', '电流 / A'), ('v_sw', '主开关电压', '电压 / V')):
        _trace(views, 'switch-'+key, title, '计算 · 功率级', case['id'], wave.get('t'), wave.get(key),
               axes=('时间 / µs', unit), scale=1e6)


def _simulation_steps(case, rail):
    source = case.get('load_transient') or {}
    events = (source.get('response_by_port') or {}).get(str(rail))
    if events is None and source.get('feedback_output', 1) == rail:
        events = source.get('events')
    traces = series('仿真', 'step', rail, case, {})
    if not traces or not events:
        return []
    _, time, voltage = traces[0]
    if time is None:
        return []
    time = np.asarray(time, dtype=float)
    voltage = np.asarray(voltage, dtype=float)
    if voltage.shape != time.shape or time.ndim != 1:
        return []
    result = []
    for before, after, name in ((.1, .9, '10% → 90%'), (.9, .1, '90% → 10%')):
        event = next((row for row in events if (row.get('before'), row.get('after')) == (before, after)
                      and row.get('stable_before') and not row.get('error')), None)
        if event and event.get('time_s') is not None and event.get('observed_s'):
            start = event['time_s']
            window = (time >= start) & (time <= start+event['observed_s'])
            result.append((name, time[window]-start, voltage[window]))
    return result


def _port_charts(views, item, cell, case, sim, p, rail):
    for source, kind in cell['wave_sources'].items():
        if cell['states'][source] == 'stale' or kind == 'corners':
            continue  # Corner means and their load vectors are in the calculation tables.
        data = case if source == 'calculation' else sim
        if not data:
            continue
        label = SOURCE_NAMES[source]
        cond = _condition(item, cell, source)
        excitation = kind.rsplit('/',1)[-1] if '/' in kind else f"OUT{(sim.get('load_transient') or {}).get('feedback_output', 1)}"
        bounds = cell['limit'] if item['id'].endswith(('_voltage_low','_voltage_high')) else None
        guide = (bounds, f'端口限值 {display(bounds)} V') if bounds is not None else None
        guides_key = '-' + item['id'].rsplit('_',1)[-1] if guide else ''
        traces = (_simulation_steps(sim, rail) if source=='simulation' and kind=='step'
                  else series(label, kind, rail, data, p))
        if source == 'simulation' and kind == 'step' and not traces:
            traces = series(label, kind, rail, data, p)  # Older records may only have a combined window.
        for name, x, y in traces:
            if kind == 'steady':
                title = f'OUT{rail} 满载稳态端口电压'
                token = 'steady'
                time_label = '时间 / µs'
                scale = 1e6
                group = '稳态纹波'
            else:
                title = f'{excitation} → OUT{rail} · {name}'
                token = f'step-{excitation}-{name}'
                time_label = '阶跃后时间 / ms' if name != 'LTspice' else '仿真时间 / ms'
                scale = 1e3
                group = '负载阶跃'
            # Keep the global trace list concise. A voltage-limit link opens
            # the same curve with the limit relevant to that reading.
            chart = _trace(views, f'{source}-{rail}-{token}', title, f'{label} · {group}', case['id'], x, y,
                           axes=(time_label, '端口电压 / V'), scale=scale, condition=cond)
            if chart:
                if guide:
                    views[chart]['traces'][case['id']].setdefault('limits',{})[guides_key] = guide
                yield source, chart, guides_key


def _startup_charts(views, item, cell, case, sim, p):
    kind=cell.get('wave_sources',{}).get('simulation')
    if kind not in ('device-startup','qr-bias'):
        return
    wave=device_series(item['id'],kind,sim,p)
    if not wave:
        return
    bound=cell['limit'] if item['unit'] else None
    chart = _trace(views, f'startup-{item["id"]}', item['name'], '仿真 · 启动与供电',
                   case['id'], wave['time'], wave['values'], axes=('时间 / ms', f'{wave["label"]} / {wave["unit"]}'), scale=1e3,
                   guide=(bound, f'限值 {display(bound)} {item["unit"]}') if bound is not None else None,
                   condition=_condition(item,cell,'simulation'))
    if chart:
        yield 'simulation', chart, ''


def _circuit_startup_charts(views, case_id, simulation, spec):
    startup = simulation.get('startup_window') or simulation.get('startup') or {}
    from qr_bias import internal_port
    for key, values in startup.items():
        if key == 'v(out)':
            rail = 1
        elif match := re.fullmatch(r'v\(out([1-6])\)',key):
            rail = int(match[1])
        else:
            continue
        label = f'OUT{rail} · 芯片 VCC' if internal_port(spec,rail) else f'OUT{rail}'
        _trace(views,f'circuit-startup-{rail}',label+' 启动波形','仿真 · 启动与供电',
               case_id,startup.get('time'),values,axes=('时间 / ms','电压 / V'),scale=1e3,
               condition='LTspice 额定负载启动观察窗')


def build_charts(bundle, acceptance, case_ids, *, include_circuit_startup=False):
    """Join charts to accepted sources without exporting unconstrained raw data."""
    p = bundle['base_spec']
    evidence = bundle.get('engineering_acceptance_evidence') or {}
    simulations = (_endpoint_simulations(p, evidence.get('evidence', evidence))
                   if acceptance['simulation_matched'] else {})
    cases = {c['id']:c for c in bundle['cases'] if c['id'] in case_ids}
    views, links = {}, {}
    for case in cases.values():
        if case.get('result') and not case.get('error'):
            _loop_charts(views, case)
            _switch_charts(views, case)
    if include_circuit_startup:
        for case_id in cases:
            if case_id in simulations:
                _circuit_startup_charts(views,case_id,simulations[case_id],p)
    for item in acceptance.get('rows', ()):
        key = item['id']
        rail = re.match(r'^out([0-9]+)_', key)
        for case_id, case in cases.items():
            cell = item['cases'][case_id]
            sim = simulations.get(case_id, {})
            rows = (_port_charts(views,item,cell,case,sim,p,int(rail[1])) if rail else
                    _startup_charts(views,item,cell,case,sim,p))
            for source, chart, guide in rows or ():
                links.setdefault((key,case_id,source), []).append((chart,guide))
            if key == 'phase_margin' and case_id in views.get('bode-phase',{}).get('traces',{}):
                links[(key,case_id,'calculation')] = [('bode-phase',''), ('bode-gain','')]
    return views, links
