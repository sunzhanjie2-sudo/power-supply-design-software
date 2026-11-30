"""Bounded QR steady-state edge replay with an electrically isolated LTspice marker."""
from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
import re

import numpy as np


MARKER_STEP_S = 0.25e-9
MAX_SAMPLE_GAP_S = 0.38e-9
MAX_EDGE_DRIFT_S = 0.30e-6
_SCOPE = '额定稳态局部加密复跑。仅覆盖所列门极开通和关断窗，其他时间仍采用原始记录。'
_WHOLE_SCOPE = ('标称负载下同一门极周期。绕组电流由所有原始样点分段积分。整流管按阴极对阳极计量；'
                '单周期记录用于复核波形和观察应力，净电荷收敛另列。')
_MAX_CYCLE_MARKERS = 500_000
_END = re.compile(rb'(?im)^\.end[^\S\r\n]*\r?$')
_INCLUDE = b'.include qr_dense_observer.inc'
_MARKER = ('V_PD_DENSE_REPLAY PD_DENSE_REPLAY_MARK 0 PWL FILE="qr_dense_timegrid.pwl"\n'
           'R_PD_DENSE_REPLAY PD_DENSE_REPLAY_MARK 0 1k\n')
_GRID = {'turn_on': (-.75e-6, 1.15e-6), 'turn_off': (-.50e-6, 1.40e-6)}
_WINDOW = {'turn_on': (-.18e-6, .85e-6), 'turn_off': (-.05e-6, 1.05e-6)}
_INPUT_EXTENSIONS = {'.inc', '.lib', '.sub', '.model', '.mod', '.pwl', '.txt', '.cir'}


def select_windows(cycles, *, count=3):
    """Plan late complete gated cycles inside the already qualified nominal window."""
    if not 1 <= count <= 6 or len(cycles) < max(8, count + 2):
        raise ValueError('加密复跑需原仿真取得至少八个完整门极周期。')
    windows, previous = [], None
    for cycle_index, cycle in enumerate(cycles[-(count + 2):-2]):
        start, ton, stop = (float(cycle[key]) for key in ('start_s', 'ton_s', 'end_s'))
        if not all(map(math.isfinite, (start, ton, stop))) or not (0. < start < start+ton < stop):
            raise ValueError('原仿真门极周期边界无效。')
        if previous is not None and not math.isclose(previous, start, abs_tol=1e-12, rel_tol=0.):
            raise ValueError('加密复跑需原仿真取得连续门极周期。')
        if ton <= _WINDOW['turn_on'][1] + .05e-6 or stop-start-ton <= _WINDOW['turn_off'][1] + .18e-6:
            raise ValueError('导通或关断时间不足，局部窗口无法与相邻门极边沿分开。')
        previous = stop
        for kind, edge in (('turn_on', start), ('turn_off', start+ton)):
            before, after = _GRID[kind]
            windows.append(dict(cycle=cycle_index, event=kind, baseline_edge_s=edge,
                                grid_first_s=edge+before, grid_last_s=edge+after))
    return windows


def _marker_points(windows, step_s):
    if not math.isfinite(step_s) or not .05e-9 <= step_s <= .30e-9:
        raise ValueError('加密复跑标记间隔应在 0.05–0.30 ns。')
    spans = []
    for start, end in sorted((window['grid_first_s'], window['grid_last_s']) for window in windows):
        if start <= 0. or end <= start:
            raise ValueError('加密复跑的时间窗无效。')
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    points = ['0 0\n']
    for start, end in spans:
        intervals = math.ceil((end-start) / step_s)
        # Alternating nonzero levels force actual solver breakpoints. Only the
        # unloaded marker and its own local return resistor use this signal.
        for index, time in enumerate(np.linspace(start, end, intervals+1)):
            level = 0. if index in (0, intervals) else .001 if index%2 else -.001
            points.append(f'{time:.15e} {level:g}\n')
    return ''.join(points)


def _write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')


def _cycle_request(cycle, index):
    start, stop = (float(cycle[key]) for key in ('start_s', 'end_s'))
    return dict(cycle=index, baseline_start_s=start, baseline_fall_s=start+float(cycle['ton_s']),
                baseline_stop_s=stop, grid_first_s=start+_GRID['turn_on'][0],
                grid_last_s=stop+MAX_EDGE_DRIFT_S+.10e-6)


def prepare_replay(source_folder, replay_folder, cycles, *, stop_s, count=3, step_s=MARKER_STEP_S,
                   whole_cycle=False):
    """Copy the inputs byte for byte apart from one isolated observer include."""
    source, target = Path(source_folder).resolve(), Path(replay_folder).resolve()
    windows = select_windows(cycles, count=count)
    spans = windows[:]
    if whole_cycle:
        center = count//2
        cycle = _cycle_request(cycles[-(count+2)+center], center)
        width = cycle['grid_last_s']-cycle['grid_first_s']
        if math.isfinite(step_s) and step_s > 0. and width/step_s > _MAX_CYCLE_MARKERS:
            cycle['reason'] = '整周期所需加密样点超过单次复跑预算。'
        elif cycle['grid_last_s'] >= stop_s:
            cycle['reason'] = '计划加密的整周期与结束时刻间隔不足。'
        else:
            spans.append(cycle)
    marker = _marker_points(spans, step_s)
    if not math.isfinite(stop_s) or max(window['grid_last_s'] for window in spans) >= stop_s:
        raise ValueError('计划加密的窗口超出原仿真结束时刻。')
    top = (source/'Flyback.cir').read_bytes()
    endings = list(_END.finditer(top))
    if len(endings)!=1 or top[endings[0].end():].strip():
        raise ValueError('原网表须以唯一的 .end 结束，才能添加独立采样标记。')
    if b'qr_dense_observer.inc' in top.lower() or b'pd_dense_replay' in top.lower():
        raise ValueError('原网表已带加密标记，不能重复插入。')
    insertion = endings[0].start()
    newline = b'\r\n' if b'\r\n' in top else b'\n'
    target.mkdir(parents=True, exist_ok=False)
    inputs = {}
    for item in sorted(source.iterdir()):
        if not item.is_file() or item.name.casefold()=='flyback.cir' or item.suffix.casefold() not in _INPUT_EXTENSIONS:
            continue
        if item.name.casefold() in ('qr_dense_observer.inc', 'qr_dense_timegrid.pwl'):
            raise ValueError('加密标记文件与原仿真输入名称冲突。')
        content = item.read_bytes()
        if b'pd_dense_replay' in content.lower():
            raise ValueError('加密标记节点或器件名称与原网表冲突。')
        (target/item.name).write_bytes(content)
        inputs[item.name] = sha256(content).hexdigest()
    (target/'Flyback.cir').write_bytes(top[:insertion]+_INCLUDE+newline+top[insertion:])
    (target/'qr_dense_observer.inc').write_text(_MARKER, encoding='ascii')
    (target/'qr_dense_timegrid.pwl').write_text(marker, encoding='ascii')
    plan = dict(stop_s=float(stop_s), original_circuit_sha256=sha256(top).hexdigest(),
                original_include_hashes=inputs, marker_step_s=step_s, windows=windows,
                observer='隔离 PWL 电压源及其局部负载，唯一共用节点为参考地。')
    if whole_cycle:
        plan['whole_cycle'] = cycle
    _write_json(target/'replay-plan.json', plan)
    return plan


def _node(raw, name, points):
    return np.zeros(points.stop-points.start) if name=='0' else np.asarray(raw.trace(f'v({name})')[points], float)


def _gate_crossings(raw, first, last, gate_voltage):
    a,b = map(int,np.searchsorted(raw.time, [first,last]))
    points = slice(max(0,a-1), min(len(raw.time),b+1))
    t = raw.time[points]
    gate = _node(raw,'gate',points)-_node(raw,'sense',points)
    if len(t)<2 or not np.isfinite(gate).all():
        return np.array([]), np.array([])
    above = gate > .5 * gate_voltage
    indices = np.flatnonzero(above[:-1]!=above[1:])
    crossing = t[indices]+(.5*gate_voltage-gate[indices])/(gate[indices+1]-gate[indices])*(t[indices+1]-t[indices])
    return crossing[above[indices+1]], crossing[~above[indices+1]]


def _gate_edge(raw, request, gate_voltage):
    baseline_edge = request['baseline_edge_s']
    first,last = baseline_edge-MAX_EDGE_DRIFT_S, baseline_edge+MAX_EDGE_DRIFT_S
    rising,falling = _gate_crossings(raw,first,last,gate_voltage)
    crossings = rising if request['event']=='turn_on' else falling
    valid = crossings[(crossings>=first)&(crossings<=last)]
    return float(valid[0]) if len(valid)==1 else None


def _pre_edge_state(raw, event, edge):
    """Check the approach to the same valley or equivalent magnetizing current."""
    offset = -50e-9 if event == 'turn_on' else -250e-9
    time = edge + offset
    i = int(np.searchsorted(raw.time, time))
    if not 0 < i < len(raw.time):
        raise ValueError('RAW 缺少门极边沿前的状态。')
    points = slice(i-1, i+1)
    if event == 'turn_on':
        value = _node(raw, 'drain', points) - _node(raw, 'sense', points)
    else:
        value = np.asarray(raw.trace('i(lp)')[points], float)
    state = float(np.interp(time, raw.time[points], value))
    if not math.isfinite(state):
        raise ValueError('RAW 的门极边沿前状态无效。')
    return state


def _whole_cycle_timing(raw, expected, gate_voltage):
    first, last = expected[0]-MAX_EDGE_DRIFT_S, expected[-1]+MAX_EDGE_DRIFT_S
    rising, falling = _gate_crossings(raw, first, last, gate_voltage)
    rising = rising[(rising>=first)&(rising<=last)]
    if len(rising)!=2:
        raise ValueError('整周期门极起点和终点无法唯一定位。')
    start, stop = map(float,rising)
    falls = falling[(falling>start)&(falling<stop)]
    if len(falls)!=1:
        raise ValueError('整周期未找到唯一关断边沿。')
    return start,float(falls[0]),stop


def _whole_cycle_currents(raw, edges, output_count):
    start,fall,stop = edges
    a,b = map(int,np.searchsorted(raw.time, [start,stop]))
    if a<1 or b>=len(raw.time) or b-a<3:
        raise ValueError('RAW 缺少完整的整周期采样。')
    points = slice(a-1,b+1)
    samples = raw.time[points]
    interior = (samples>start)&(samples<stop)
    axis = np.r_[start,samples[interior],stop]
    widths = np.diff(axis)
    rms = {}
    for ref in ('LP',*(f'LS{i}' for i in range(1,output_count+1))):
        current = np.asarray(raw.trace(f'i({ref.lower()})')[points],float)
        if not np.isfinite(current).all():
            raise ValueError(f'{ref} 的整周期电流存在无效采样。')
        endpoints = np.interp([start,stop],samples,current)
        y = np.r_[endpoints[0],current[interior],endpoints[1]]
        square_integral = np.sum(widths*(y[:-1]**2+y[:-1]*y[1:]+y[1:]**2))/3.
        rms[ref] = math.sqrt(square_integral/(stop-start))
    return dict(start_s=start,fall_s=fall,stop_s=stop,period_s=stop-start,ton_s=fall-start,
                max_sample_gap_s=float(np.max(np.diff(samples))), samples=int(len(axis)-2), winding_rms_A=rms)


def _pending_cycle(reason):
    return dict(dense_verified=False, status='整周期加密待复核', scope=_WHOLE_SCOPE, reason=reason)


def _whole_rectifier(raw, edges, probe):
    from qr_stress_evidence import blocking_plateau_window

    start, fall, stop = edges
    a,b=np.searchsorted(raw.time,[start,stop])
    selected=slice(a-1,b+1)
    native=np.asarray(raw.time[selected],float)
    values=_node(raw,probe['positive'],selected)-_node(raw,probe['negative'],selected)
    if len(native)<5 or not np.isfinite(values).all():
        raise ValueError('整周期整流管反压采样无效')

    def clip(left,right):
        first=np.searchsorted(native,left,side='right')
        last=np.searchsorted(native,right,side='left')
        t=np.r_[left,native[first:last],right]
        return t,np.interp(t,native,values)

    time,reverse=clip(start,stop)
    tail,voltage=clip(*blocking_plateau_window(start,fall))
    peak=float(max(reverse))
    # Preserve both extrema from each time bin. The full RAW, not this plot
    # projection, determines peak, mean and late-on peak-to-peak.
    if len(time)>8192:
        bounds=np.searchsorted(time,np.linspace(start,stop,4097))
        indices=[0,len(time)-1]
        for a,b in zip(bounds[:-1],bounds[1:]):
            if a<b:
                indices.extend((a+np.argmax(reverse[a:b]),a+np.argmin(reverse[a:b])))
        indices=np.unique(indices)
        time,reverse=time[indices],reverse[indices]
    return dict(peak_V=peak,late_mean_V=float(np.trapezoid(voltage,tail)/(tail[-1]-tail[0])),
                late_ringing_Vpp=float(np.ptp(voltage)),waveform=dict(time_s=(time-start).tolist(),
                                                                     reverse_V=reverse.tolist()))


def _pair_independent_rectifier(raw, edges, probe, gate_voltage, expected):
    from qr_rectifier_pairing import pair_cycle
    from qr_stress_evidence import _gate_command_start

    start, fall, stop = edges
    command = _gate_command_start(raw,start,160e-9,gate_voltage)
    if command is None:
        raise ValueError('缺少可确认的加密门极命令起点。')
    first, last = np.searchsorted(raw.time,(start,stop))
    selected = slice(first-1,last+1)
    time = np.asarray(raw.time[selected],float)-start
    reverse = _node(raw,probe['positive'],selected)-_node(raw,probe['negative'],selected)
    native = dict(time_s=time,reverse_V=reverse,on_s=fall-start,period_s=stop-start,
                  command_offset_s=command-start)
    timing = expected['timing_resolution_s']
    if not expected['cycles']:
        raise ValueError('缺少通过独立状态核验的周期波形。')
    design = min(expected['cycles'],key=lambda cycle:
                 math.hypot(cycle['on_s']-native['on_s'],cycle['period_s']-native['period_s']))
    return dict(pair_cycle(design,native,timing_resolution_s=timing),ref=probe['ref'])


def analyze_whole_cycle(baseline_raw, replay_raw, request, *, gate_voltage, output_count, probes=(),
                        independent=None):
    """Qualify one dense turn-on-to-turn-on interval before exposing RMS."""
    if request.get('reason'):
        return _pending_cycle(request['reason'])
    if not isinstance(output_count, int) or isinstance(output_count, bool) or not 1<=output_count<=6:
        return _pending_cycle('缺少有效的输出绕组数量。')
    if not math.isfinite(gate_voltage) or gate_voltage<=0.:
        return _pending_cycle('缺少有效的门极驱动幅值。')
    try:
        old = tuple(float(request[key]) for key in ('baseline_start_s','baseline_fall_s','baseline_stop_s'))
        if not all(map(math.isfinite,old)) or not 0.<old[0]<old[1]<old[2]:
            raise ValueError('原始整周期时序无效。')
        original = _whole_cycle_timing(baseline_raw,old,gate_voltage)
        repeated = _whole_cycle_timing(replay_raw,old,gate_voltage)
        if not np.allclose(original,old,atol=2e-9,rtol=0.):
            raise ValueError('原始 RAW 与计划整周期门极边沿不符。')
        if not np.allclose(repeated,old,atol=MAX_EDGE_DRIFT_S,rtol=0.):
            raise ValueError('复跑整周期内出现无法配对的门极边沿。')
        if repeated[0]<request['grid_first_s'] or repeated[2]>request['grid_last_s']:
            raise ValueError('复跑整周期越过加密标记覆盖范围。')
        if not np.allclose(np.diff(repeated),np.diff(original),rtol=.05,atol=2e-9):
            raise ValueError('整周期导通或关断宽度变化超过 5%。')
        states = []
        for event,a,b in zip(('turn_on','turn_off','turn_on'),original,repeated):
            old_state = _pre_edge_state(baseline_raw,event,a)
            new_state = _pre_edge_state(replay_raw,event,b)
            voltage = event=='turn_on'
            states.append(dict(metric='Vds@-50ns' if voltage else 'I(LP)@-250ns',
                               unit='V' if voltage else 'A',baseline=old_state,replay=new_state,
                               passed=math.isclose(old_state,new_state,abs_tol=2. if voltage else .02,rel_tol=.02)))
        if not all(state['passed'] for state in states):
            failed = next(state for state in states if not state['passed'])
            return dict(_pending_cycle('整周期边沿前的 Vds 或原边电流不一致。'),
                        cycle=request['cycle'],failed_pre_edge_state=failed)
        replay = _whole_cycle_currents(replay_raw,repeated,output_count)
        if replay['max_sample_gap_s'] > MAX_SAMPLE_GAP_S:
            raise ValueError('整周期实际 RAW 点间隔超过 0.38 ns。')
        baseline = _whole_cycle_currents(baseline_raw,original,output_count)
    except KeyError:
        return _pending_cycle('原始或加密 RAW 缺少门极、电压或绕组电流探针。')
    except (TypeError, ValueError) as error:
        return _pending_cycle(str(error))
    rectifiers=[]
    independent_pair = None
    independent_reason = (independent or {}).get('reason','')
    for probe in probes:
        try:
            original_voltage=_whole_rectifier(baseline_raw,original,probe)
            repeated_voltage=_whole_rectifier(replay_raw,repeated,probe)
        except (KeyError,ValueError):
            continue
        rectifiers.append(dict(ref=probe['ref'],baseline=original_voltage,replay=repeated_voltage))
        if independent and independent.get('available') and probe['ref']==independent['ref']:
            try:
                independent_pair = _pair_independent_rectifier(replay_raw,repeated,probe,gate_voltage,independent)
            except (KeyError,ValueError) as error:
                independent_reason = str(error)
    return dict(cycle=request['cycle'],dense_verified=True,status='整周期加密已核对',reason='',scope=_WHOLE_SCOPE,
                baseline=baseline,replay=replay,pre_edge_states=states,rectifiers=rectifiers,
                independent_rectifier=independent_pair,independent_reason=independent_reason)


def _measure_window(raw, request, edge, probes):
    start, stop = (edge + v for v in _WINDOW[request['event']])
    a,b = np.searchsorted(raw.time,[start,stop])
    if a < 1 or b >= len(raw.time) or b-a < 3:
        raise ValueError('RAW 缺少完整的计划换流窗口。')
    points = slice(int(a),int(b))
    time = raw.time[points]
    peak_gap = float(np.max(np.diff(raw.time[a-1:b+1])))
    devices = {}
    for probe in probes:
        cathode = _node(raw, probe['positive'], points)
        reverse = cathode-_node(raw, probe['negative'], points)
        if not np.isfinite(reverse).all():
            raise ValueError('原始整流管反压存在无效采样。')
        crest = int(np.argmax(reverse))
        ref = probe['ref']
        peak = devices[ref] = dict(peak_reverse_V=float(reverse[crest]), peak_time_s=float(time[crest]),
                                   at_gate_relative_ns=float((time[crest]-edge)*1e9),
                                   cathode_mean_V=float(np.trapezoid(cathode,time)/(time[-1]-time[0])))
        trace = probe.get('trace')
        if trace:
            try:
                current = np.asarray(raw.trace(trace)[points],float)*probe.get('scale',1.)
            except KeyError:
                current = np.array([])
            if current.size and np.isfinite(current).all():
                peak.update(reverse_current_peak_A=float(np.min(current)),
                            terminal_current_at_peak_A=float(current[crest]))
        cropped = (time >= time[crest]-30e-9)&(time <= time[crest]+40e-9)
        # The peak and grid are original solved RAW points. Compact report
        # traces are skipped on coarse data when no local points are present.
        if np.count_nonzero(cropped)>=3:
            peak['trace'] = dict(time_s=(time[cropped]-edge).tolist(), voltage_V=reverse[cropped].tolist())
    return devices,peak_gap,len(time)


def _applicable_probes(probes):
    return [probe for probe in probes if re.fullmatch(r'D_O[1-6]',probe.get('ref','')) and
            probe.get('kind')=='diode' and probe.get('positive') and probe.get('negative') and
            not probe.get('startup_only')]


def _command_crests(raw, midpoint, fall, probes, gate_voltage):
    from qr_stress_evidence import _gate_command_start, blocking_plateau_window, observe_edge

    guard = 160e-9
    command = _gate_command_start(raw, midpoint, guard, gate_voltage)
    if command is None:
        return {}
    end = midpoint + _WINDOW['turn_on'][1]
    # The early dense window contains the first crest. The fully established
    # blocking voltage is taken later in the same on interval of the same RAW.
    plateau = blocking_plateau_window(command,fall)
    crests = {}
    for probe in probes:
        positive,negative = ('0' if probe[key]=='0' else f'v({probe[key]})' for key in ('positive','negative'))
        observed = observe_edge(raw,positive,negative,command,end,guard_s=guard,
                                plateau_window_s=plateau,reference='gate_command_start')
        if observed.get('first_crest_V') is not None:
            crests[probe['ref']] = observed
    return crests


def analyze_replay(baseline_raw, replay_raw, plan, *, probes, gate_voltage, output_count=None, independent=None):
    """Use only real saved samples and reject missed or non-repeated windows."""
    devices = _applicable_probes(probes)
    if not devices or not math.isfinite(gate_voltage) or gate_voltage<=0.:
        raise ValueError('加密检查缺少整流管探针或有效门极驱动幅值。')
    end = float(replay_raw.time[-1])
    if not all(math.isclose(float(raw.time[-1]),plan['stop_s'],abs_tol=1e-9,rel_tol=0.)
               for raw in (baseline_raw,replay_raw)):
        raise ValueError('原仿真或加密复跑未到配置的结束时刻。')
    windows, peaks, replay_edges, original_edges = [], {}, [], []
    for request in plan['windows']:
        old = request['baseline_edge_s']
        kind = request['event']
        result = dict(request, dense_verified=False)
        windows.append(result)
        baseline_edge = _gate_edge(baseline_raw, request, gate_voltage)
        if baseline_edge is None or not math.isclose(old, baseline_edge, abs_tol=2e-9, rel_tol=0.):
            result['reason'] = '原始 RAW 与计划门极边沿不符。'
            continue
        edge = _gate_edge(replay_raw,request,gate_voltage)
        if edge is None:
            result['reason'] = '原门极边沿附近未找到唯一的对应换流。'
            continue
        result['edge_drift_s'] = edge-old
        start, stop = (edge+v for v in _WINDOW[kind])
        if start<request['grid_first_s'] or stop>request['grid_last_s']:
            result['reason'] = '实际门极漂移使观察窗超出加密标记。'
            continue
        try:
            baseline, old_gap, old_count = _measure_window(baseline_raw,request,old,devices)
            replay, gap, count = _measure_window(replay_raw,request,edge,devices)
            previous = _pre_edge_state(baseline_raw, kind, old)
            repeated = _pre_edge_state(replay_raw, kind, edge)
        except (KeyError,ValueError):
            result['reason'] = '原始或加密 RAW 缺少完整观察窗或整流管探针。'
            continue
        result.update(baseline=baseline,replay=replay,max_sample_gap_s=gap,
                      baseline_max_sample_gap_s=old_gap,samples=count,baseline_samples=old_count)
        if gap>MAX_SAMPLE_GAP_S:
            result['reason'] = '实际 RAW 点间隔仍超过 0.38 ns。'
            continue
        if any(not math.isclose(replay[ref]['cathode_mean_V'],m['cathode_mean_V'],abs_tol=.05,rel_tol=.01)
               for ref,m in baseline.items()):
            result['reason'] = '整流侧阴极平均电压变化，未能确认同一稳态。'
            continue
        voltage = kind == 'turn_on'
        result['pre_edge_state'] = dict(metric='Vds@-50ns' if voltage else 'I(LP)@-250ns',
                                        unit='V' if voltage else 'A', baseline=previous, replay=repeated)
        if not math.isclose(previous, repeated, abs_tol=2. if voltage else .02, rel_tol=.02):
            result['reason'] = '开通前 Vds 或关断前原边电流变化，未能确认同一换流状态。'
            continue
        result['dense_verified'] = True
        result['replay_edge_s'] = edge
        replay_edges.append(edge)
        original_edges.append(old)
    complete = bool(windows and all(window['dense_verified'] for window in windows))
    if complete and not np.allclose(np.diff(replay_edges),np.diff(original_edges),rtol=.05,atol=2e-9):
        complete = False
        for window in windows:
            window.update(dense_verified=False,reason='边沿间隔变化，未能确认同一门极周期。')
    if complete:
        falls = {window['cycle']: window['replay_edge_s'] for window in windows if window['event']=='turn_off'}
        for window in windows:
            if window['event']=='turn_on' and window['cycle'] in falls:
                window['command_crests'] = _command_crests(replay_raw,window['replay_edge_s'],falls[window['cycle']],
                                                            devices,gate_voltage)
            for ref, measured in window['replay'].items():
                if ref not in peaks or measured['peak_reverse_V']>peaks[ref]['peak_reverse_V']:
                    peaks[ref] = dict(measured,event=window['event'],cycle=window['cycle'])
    result = dict(schema='powerdesign-qr-dense-replay-1',complete=complete,dense_verified=complete,
                  status='局部加密已核对' if complete else '局部加密待复核',
                  reason='' if complete else '至少一个局部窗口的时序、运行状态或 RAW 分辨率未通过核对。',
                  scope=_SCOPE,replay_end_s=end,stop_s=plan['stop_s'],windows=windows,peaks=peaks)
    if request := plan.get('whole_cycle'):
        result['whole_cycle'] = (analyze_whole_cycle(baseline_raw,replay_raw,request,
                                     gate_voltage=gate_voltage,output_count=output_count,probes=devices,
                                     independent=independent)
                                 if complete else _pending_cycle('局部加密复跑未通过同一运行状态的核对。'))
    return result


def run_dense_replay(executable, source_folder, baseline_raw, *, cycles, probes, gate_voltage, stop_s,
                     timeout_s, cancelled, progress=None, whole_cycle=False, output_count=None, independent=None):
    """Run an optional verification replay without replacing the baseline evidence."""
    from calculation_scheduler import CalculationCancelled
    from spice_runtime import TransientRaw, _run, read_log

    target = Path(source_folder)/'dense-replay'
    replay_raw = None
    plan = None
    if cancelled():
        raise CalculationCancelled()
    try:
        plan = prepare_replay(source_folder,target,cycles,stop_s=stop_s,whole_cycle=whole_cycle)
        elapsed = _run(executable,target,timeout_s,cancelled,progress=progress,simulation_end=stop_s)
        _,_,errors,_ = read_log(target/'Flyback.log')
        if errors:
            raise ValueError('；'.join(errors[:3]))
        replay_raw = TransientRaw(target/'Flyback.raw')
        result = analyze_replay(baseline_raw,replay_raw,plan,probes=probes,gate_voltage=gate_voltage,
                                output_count=output_count,independent=independent)
        result.update(elapsed_s=elapsed, original_circuit_sha256=plan['original_circuit_sha256'],
                      relative_folder=target.name, raw_file='Flyback.raw')
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        result = dict(schema='powerdesign-qr-dense-replay-1',complete=False,dense_verified=False,
                      status='局部加密待复核',scope=_SCOPE,reason=str(error),windows=[],peaks={})
    finally:
        if replay_raw is not None:
            replay_raw.close()
    if whole_cycle and 'whole_cycle' not in result:
        result['whole_cycle'] = _pending_cycle(result['reason'])
    if plan is not None:
        try:
            _write_json(target/'replay-result.json',result)
        except OSError as error:
            result = dict(schema='powerdesign-qr-dense-replay-1', complete=False, dense_verified=False,
                          status='局部加密待复核', scope=_SCOPE, reason=str(error), windows=[], peaks={})
            if whole_cycle:
                result['whole_cycle'] = _pending_cycle(str(error))
    return result
