"""Matched nominal QR commutation windows and full-band RAW observations."""
import math

import numpy as np
from scipy.signal import find_peaks
from qr_bias import auxiliary_export, rectifier_probes


_MOS = 'mos_turnoff'
_DIODE = 'diode_reverse'
_EVENT_NAMES = {_MOS: 'MOS 关断至退磁', _DIODE: '副边整流管进入反偏'}


def _number(value):
    if isinstance(value, (int, float, np.number)) and math.isfinite(value):
        return float(value)
    return None


def _edges(raw, cycle, windings):
    """Use actual gate edges and verify a quiet interval after demagnetization."""
    start = cycle['start_s']
    turn_off = start + cycle['ton_s']
    end = cycle['end_s']
    first, last = np.searchsorted(raw.time, [turn_off, end])
    if last - first < 12:
        return start, turn_off, None
    time = raw.time[first:last]
    # Equal time spacing keeps LTspice's dense edge samples from biasing the
    # current threshold or the requirement for a sustained quiet interval.
    axis = np.linspace(time[0], time[-1], 241)
    active = np.zeros_like(axis, dtype=bool)
    for n in range(1, windings + 1):
        try:
            winding = raw.trace(f'i(ls{n})')[first:last]
        except KeyError:
            return start, turn_off, None
        values = np.interp(axis, time, winding)
        if not np.isfinite(values).all():
            return start, turn_off, None
        cutoff = max(0.002, .01 * float(np.max(values)))
        active |= values > cutoff
    pulses = np.flatnonzero(active)
    if not pulses.size:
        return start, turn_off, None
    # A brief early gap during transfer does not mark the demagnetization
    # boundary. Search only after the initial secondary-current interval.
    quiet = np.flatnonzero(~active[3:] & ~active[2:-1] & ~active[1:-2] & ~active[:-3])
    candidates = quiet[quiet > pulses[0] + 3]
    demag = float(axis[candidates[0]]) if candidates.size else None
    return start, turn_off, demag


def _branch(raw, name, selected):
    return 0.0 if name == '0' else np.asarray(raw.trace(name)[selected], dtype=float)


def _transition_start(raw, midpoint, guard, drive, *, rising):
    """Start before the Miller interval without including a preceding event."""
    first, last = np.searchsorted(raw.time, [midpoint-guard, midpoint], side='right')
    if last-first < 2 or drive is None or drive <= 0:
        return midpoint
    selected = slice(first,last)
    try:
        gate = _branch(raw,'v(gate)',selected) - _branch(raw,'v(sense)',selected)
    except KeyError:
        return midpoint
    threshold = drive*(.15 if rising else .85)
    above = gate >= threshold
    crossings = np.flatnonzero((~above[:-1] & above[1:]) if rising else (above[:-1] & ~above[1:]))
    if not len(crossings):
        return midpoint
    index = int(crossings[-1])
    time = raw.time[selected]
    fraction = (threshold-gate[index])/(gate[index+1]-gate[index])
    return float(time[index] + fraction*(time[index+1]-time[index]))


def _gate_command_start(raw, midpoint, guard, drive):
    """Recover the controller command onset from its known 5 ns drive ramp."""
    from switching_stress import QR_GATE_COMMAND_RISE_S

    if drive is None or drive<=0:
        return None
    first, last = np.searchsorted(raw.time,[midpoint-guard,midpoint+guard])
    time = raw.time[first:last]
    if len(time)<4:
        return None
    try:
        command = _branch(raw,'v(xu_ctrl:drive)',slice(first,last))/drive
    except KeyError:
        return None
    crossings = []
    for threshold in (.1,.5,.9):
        rises = np.flatnonzero((command[:-1]<threshold)&(command[1:]>=threshold))
        if len(rises)!=1:
            return None
        i = int(rises[0])
        crossings.append(float(time[i]+(time[i+1]-time[i])*(threshold-command[i])/(command[i+1]-command[i])))
    low, center, high = crossings
    expected_rise = QR_GATE_COMMAND_RISE_S
    if not (np.isclose(center-low,.4*expected_rise,atol=.5e-9,rtol=0) and
            np.isclose(high-center,.4*expected_rise,atol=.5e-9,rtol=0)):
        return None
    return center-.5*expected_rise


def blocking_plateau_window(on, off):
    """Use the late-on interval, clear of the next turn-off transition."""
    return on+.75*(off-on), on+.90*(off-on)


def _features(raw, positive, negative, edge, end, current, guard, plateau_window):
    if end <= edge:
        return None
    first, last = np.searchsorted(raw.time, [edge, end])
    selected = slice(first, last)
    time = raw.time[selected]
    if time.size < 7 or time[-1] <= edge:
        return None
    try:
        voltage = _branch(raw, positive, selected) - _branch(raw, negative, selected)
        pre = int(np.searchsorted(raw.time, edge - guard*.25, side='left')) - 1
        initial = _number(raw.trace(current)[pre]) if pre >= 0 and current is not None else None
        initial_voltage = _number(_branch(raw,positive,pre) - _branch(raw,negative,pre)) if pre >= 0 else None
    except KeyError:
        return None
    if not np.isfinite(voltage).all():
        return None
    index = int(np.argmax(voltage))
    peak = max(0., float(voltage[index]))
    # Use a timestamp-weighted plateau check, away from the first ring and
    # the next edge. A missing plateau does not invalidate the observed peak.
    plateau = spread = None
    if plateau_window is None:
        lo, hi = edge+.44*(end-edge), edge+.76*(end-edge)
        tail = np.interp(np.linspace(lo,hi,31),time,voltage)
    else:
        lo, hi = plateau_window
        a, b = np.searchsorted(raw.time, [lo,hi])
        samples = slice(max(0,a-1),min(len(raw.time),b+1))
        values = _branch(raw,positive,samples) - _branch(raw,negative,samples)
        tail = (np.interp(np.linspace(lo,hi,31),raw.time[samples],values)
                if raw.time[0] <= lo < hi <= raw.time[-1] and a < b else [])
    if len(tail) and np.isfinite(tail).all():
        center = float(np.median(tail))
        spread = float(np.quantile(tail,.9)-np.quantile(tail,.1))
        if center > 0 and spread <= max(1., .05*center):
            plateau = center
    first_crest = first_crest_voltage = None
    if initial_voltage is not None and peak>initial_voltage+1.:
        excursion = peak-initial_voltage
        candidates, _ = find_peaks(voltage,height=initial_voltage+.5*excursion,
                                   prominence=max(.25,.05*excursion))
        if candidates.size:
            first_crest = float(time[candidates[0]]-edge)
            first_crest_voltage = float(voltage[candidates[0]])
    spike = max(0., peak - plateau) if plateau is not None else None
    ring_frequency = decay = None
    if spike is not None and spike > max(.1, .002*plateau):
        stop = int(np.searchsorted(time, edge + .50 * (end - edge)))
        ring_time, ring = time[:stop], voltage[:stop] - plateau
        crests, _ = find_peaks(ring, height=max(.08, .035*spike), prominence=max(.08, .03*spike))
        if len(crests) >= 2:
            # A crest and the next crest must enclose a sampled valley. This
            # prevents closely spaced solver points from posing as a period.
            gaps = np.diff(ring_time[crests])
            spread_ok = len(gaps) == 1 or np.ptp(gaps) <= .25*np.median(gaps)
            if spread_ok and np.all(gaps > 0):
                ring_frequency = 1. / float(np.median(gaps))
                if len(crests) >= 3:
                    span = float(ring_time[crests[-1]] - ring_time[crests[0]])
                    slope = float(np.polyfit((ring_time[crests] - ring_time[crests[0]])/span,
                                            np.log(ring[crests]), 1)[0])
                    if slope < -.03 and np.all(np.diff(ring[crests]) < 0):
                        decay = -span / slope
    return dict(peak_V=peak, peak_time_s=float(time[index]), plateau_V=plateau, spike_V=spike,
                first_crest_delay_s=first_crest,first_crest_V=first_crest_voltage,
                frequency_Hz=ring_frequency, decay_tau_s=decay, event_s=float(edge),
                initial_current_A=initial, initial_voltage_V=initial_voltage, plateau_spread_V=spread,
                window_s=[float(edge), float(end)], plateau_window_s=[float(lo),float(hi)],
                raw_point_count=len(time))


def _display_samples(raw, positive, negative, observed):
    """Store the worst event, preserving original extrema for any display cap."""
    first, last = np.searchsorted(raw.time, observed['window_s'])
    selected = slice(first, last)
    time = raw.time[selected]
    y = _branch(raw, positive, selected) - _branch(raw, negative, selected)
    if len(time) > 1200:
        cuts = np.searchsorted(time, np.linspace(time[0], time[-1], 550))
        take = [0, len(time) - 1]
        for a, b in zip(cuts[:-1], cuts[1:]):
            if a < b:
                take.extend((a + int(np.argmin(y[a:b])), a + int(np.argmax(y[a:b]))))
        indices = np.unique(take)
        time, y = time[indices], y[indices]
    return dict(time_s=(time-observed['event_s']).tolist(), voltage_V=y.tolist(),
                reference=observed.get('reference'))


def _compare(prediction, observed, comparable, tolerance, require_plateau):
    predicted = _number(prediction.get('peak_V'))
    if not comparable:
        return dict(status='稳态未确认，仅观察')
    if not observed:
        return dict(status='缺少可定位的换流窗口')
    if predicted is None:
        return dict(status='缺少可比较的计算峰值')
    if require_plateau and observed.get('plateau_V') is None:
        return dict(status='阻断平台待核，仅观察')
    if prediction.get('status') == 'conditional_recovery':
        return dict(status='条件反恢复估算，仅并列')
    # Frequency remains separate because the analytical value is local
    # linearization and the RAW value is a nonlinear crest spacing.
    delta = observed['peak_V']-predicted
    percent = 100*delta/abs(predicted) if predicted else None
    status = '零基准，仅列绝对偏差' if percent is None else (
        '偏差待复核' if abs(percent)>tolerance else '偏差在提示线内')
    return dict(status=status, delta_V=float(delta), delta_percent=percent)


def _diagnosis(event, prediction, observed, comparison):
    """Rank a concrete next check without inferring component values from one peak."""
    expected_plateau = _number(prediction.get('plateau_V'))
    actual_plateau = observed.get('plateau_V')
    if event==_DIODE and prediction.get('status')!='conditional_recovery':
        expected_initial = _number((prediction.get('parameters') or {}).get('initial_voltage_V'))
        initial = _number(observed.get('initial_voltage_V'))
        if expected_initial is not None and initial is not None:
            reference = actual_plateau or expected_plateau or abs(expected_initial)
            if abs(expected_initial-initial) > max(3., .07*reference):
                return '先核对主 MOS 开通谷底、实际门极时刻及整流管切换前反偏电压'
    if not observed or comparison.get('delta_V') is None:
        return '先补合格稳态及同一换流事件的计算与波形'
    if actual_plateau is None:
        return '核对换流边界并补充可辨认的阻断平台'
    if expected_plateau is not None and abs(expected_plateau-actual_plateau) > max(3., .07*expected_plateau):
        return '先核对母线、反射电压和电容端电压，再检查尖峰参数'
    if comparison['status'] == '偏差在提示线内':
        return '保留同一参数，换输入端点独立验证'
    if event == _MOS and prediction.get('clamped'):
        return '核对 RCD 在关断周期的电容电压和钳位导通时刻'
    if event == _MOS:
        return '用独立漏感或附加已知电容的对照，分辨漏感与节点等效电容'
    return '核对副边漏感与反偏 Cj 曲线；恢复电流只使用匹配试验条件的数据'


def observe_edge(raw, positive, negative, edge_s, end_s, *, current=None, guard_s=100e-9,
                 plateau_window_s=None, reference=None):
    """Observe a known commutation from the original samples in a limited window."""
    features = _features(raw,positive,negative,edge_s,end_s,current,guard_s,plateau_window_s)
    if not features:
        return {}
    features['reference'] = reference
    features['trace'] = _display_samples(raw,positive,negative,features)
    return features


def comparison_row(ref, event, prediction, observed, *, comparable, tolerance, vendor_model=None,
                   limit_V=None, rating_V=None, event_count=1, require_plateau=True, parameters=None,
                   initial_condition_diagnostic=False):
    """Assemble one reusable comparison. The caller declares its window scope."""
    comparison = _compare(prediction,observed,comparable,tolerance,require_plateau)
    row = dict(ref=ref,event=event,event_label=_EVENT_NAMES[event],event_count=event_count,
               limit_V=limit_V,rating_V=rating_V,vendor_model=vendor_model or {},
               prediction=prediction,observed=observed,comparison=comparison)
    if (event==_DIODE and comparable and _number(observed.get('first_crest_V')) is not None and
            observed.get('reference')=='gate_command_start' and
            (prediction.get('trace') or {}).get('reference')=='design_gate_command_start'):
        # The first local crest has the same physical definition even if the
        # settled plateau is unclear or a later crest is higher. Do not
        # replace the global observation used for ratings.
        first = dict(observed,peak_V=observed['first_crest_V'])
        row['first_crest_comparison'] = _compare(prediction,first,True,tolerance,False)
    row['next_check'] = _diagnosis(event,prediction,observed,peak_for_comparison(row)[2])
    if event == _DIODE and parameters is not None and observed:
        from switching_stress import replay_diode_boundary
        modes = (('boundary_replay', False, comparable and observed.get('plateau_V') is not None),
                 ('initial_boundary_replay', True, initial_condition_diagnostic))
        for key, use_design_plateau, enabled in modes:
            if enabled and (replay := replay_diode_boundary(parameters, prediction, observed,
                                                           use_design_plateau=use_design_plateau)) is not None:
                row[key] = replay
                if replay.get('peak_V') is not None:
                    replay['delta_V'] = observed['peak_V'] - replay['peak_V']
    return row


def analyze(raw, case, record, meta, tolerance):
    """Compare stress at like electrical events and keep full-cycle peaks separate."""
    predictions = ((case['result']['op'].get('switching_stress') or {}).get('rows') or ())
    expected = {row['ref']: row for row in predictions}
    vendors = meta.get('vendor_models') or {}
    if not expected and not vendors:
        return None
    windings = len(meta['hardware']['windings'])
    probes = {row['ref']: row for row in meta.get('white_box_probes') or () if not row.get('startup_only')}
    cycles = (record.get('periodicity') or {}).get('cycles') or []
    drive = _number((meta.get('resolved_controller') or {}).get('VG'))
    phases = []
    for cycle in cycles:
        start, off, demag = _edges(raw, cycle, windings)
        guard = min(160e-9, .11*cycle['ton_s'])
        command = _gate_command_start(raw,start,guard,drive)
        rising = command if command is not None else _transition_start(raw,start,guard,drive,rising=True)
        phases.append((rising,_transition_start(raw,off,guard,drive,rising=False),
                       demag,guard,'gate_command_start' if command is not None else 'gate_terminal_edge'))
    comparable = bool(record.get('nominal_comparable'))
    devices = [('Q1',_MOS,'v(drain)','v(sense)','i(lp)')]
    for n in range(1, windings+1):
        ref = f'D_O{n}'
        cathode, anode = rectifier_probes(n, probes.get(ref), auxiliary=auxiliary_export(meta))
        devices.append((ref, _DIODE, cathode, anode, f'i(ls{n})'))
    rows = []
    for ref, event, positive, negative, current in devices:
        prediction = expected.get(ref) or {}
        probe = probes.get(ref) or {}
        windows = []
        for start, off, demag, guard, rising_reference in phases:
            if event == _MOS and demag is None:
                continue
            edge, end = (off, demag) if event == _MOS else (start, off)
            plateau_window = blocking_plateau_window(edge,end) if event == _DIODE else None
            observation = _features(raw,positive,negative,edge,end,current,guard,plateau_window)
            if observation:
                observation['reference'] = 'gate_terminal_edge' if event==_MOS else rising_reference
                windows.append(observation)
        observed = max(windows,key=lambda row: row['peak_V']) if windows else {}
        if observed:
            observed['trace'] = _display_samples(raw,positive,negative,observed)
        row = comparison_row(ref,event,prediction,observed,comparable=comparable and len(windows)>=8,
            tolerance=tolerance,vendor_model=vendors.get(ref),limit_V=probe.get('voltage_limit'),
            rating_V=probe.get('voltage_rating'),event_count=len(windows),parameters=case.get('p'))
        row.update(positive=positive,negative=negative)
        metric = '|Vds| 峰值' if event == _MOS else '反向电压峰值'
        row['steady_peak_V'] = next((item.get('simulation') for item in
            (record.get('white_box') or {}).get('rows', ()) if item.get('metric') == ref+' '+metric), None)
        if event == _DIODE:
            plateaus = [_number(window.get('plateau_V')) for window in windows]
            plateaus = [value for value in plateaus if value is not None]
            row['blocking_plateau'] = dict(cycles=len(plateaus) if comparable else 0)
            if comparable and len(plateaus) >= 8:
                target = _number(prediction.get('plateau_V'))
                worst = max(plateaus, key=lambda value: abs(value-target)) if target is not None else None
                row['blocking_plateau'].update(minimum_V=min(plateaus),maximum_V=max(plateaus),worst_V=worst)
        if len(windows) < 8:
            row['comparison']['status'] = '可定位事件不足八次，仅观察'
        rows.append(row)
    return dict(schema='powerdesign-qr-stress-evidence-1',rows=rows,
        status='已取得换流峰值' if any(row['observed'] for row in rows) else '未取得可定位的换流窗口',
        scope='额定稳态实际门极周期。Q1 为 V(D)−V(S)，取关断到副边退磁；整流管为 V(K)−V(A)，取原边开通后的反偏区间。判差用实际样点，不使用图形采样。')


def voltage_limit_status(row):
    peak = peak_for_derating(row)
    limit, rating = row.get('limit_V'), row.get('rating_V')
    if peak is None:
        return '待补峰值'
    if rating is not None and peak > rating:
        return '观察峰值超过额定'
    if limit is None:
        return '待补降额限值'
    if peak > limit:
        return '观察峰值超过降额'
    return '观察峰值未超限'


def stress_rows(case):
    """Add complete startup voltage observations to the steady stress rows."""
    rows = (case.get('switching_stress') or {}).get('rows') or ()
    startup = case.get('white_box_startup') or {}
    if not (case.get('complete') and startup.get('complete_window')):
        return rows
    voltage_peaks = {item['ref']: item for item in startup.get('rows', ())
                     if item.get('channel') == 'voltage' and item.get('kind') in ('mos', 'diode')
                     and item.get('ref') and _number(item.get('simulation')) is not None}
    return [dict(row, startup_peak_V=voltage_peaks[row['ref']]['simulation'],
                 startup_peak_time_s=voltage_peaks[row['ref']].get('time_s'))
            if row['ref'] in voltage_peaks else row for row in rows]


def peak_for_derating(row, *, include_startup=True):
    return max((value for _,value in _rating_observations(row, include_startup=include_startup)),
               default=None)


def _rating_observations(row, *, include_startup=True):
    dense = row.get('dense_local_peak') or {}
    edge = '开通' if dense.get('event') == 'turn_on' else '关断'
    sources = (('额定稳态完整窗', row.get('steady_peak_V')),
               ('原始换流窗', (row.get('observed') or {}).get('peak_V')),
               (edge+'加密窗', dense.get('peak_reverse_V')),
               ('整周期加密窗', row.get('dense_whole_peak_V')))
    if include_startup:
        sources += (('启动观察窗', row.get('startup_peak_V')),)
    return [(name, value) for name, raw in sources if (value := _number(raw)) is not None]


def rating_observation_source(row):
    return max(_rating_observations(row), key=lambda item: item[1], default=('',None))[0]


def reverse_components(row):
    """Separate reverse-blocking DC level from the first crest above it."""
    prediction = row['prediction']
    calculated_plateau = _number(prediction.get('plateau_V'))
    native_plateau = (row.get('blocking_plateau') or {}).get('worst_V')
    def item(label, design, simulation, reason):
        delta = 100.*(simulation-design)/abs(design) if simulation is not None and design else None
        return dict(label=label,design=design,simulation=simulation,delta_percent=delta,
                    reason='' if delta is not None else reason)

    yield item('阻断平台',calculated_plateau,native_plateau,'需同口径计算及至少八个合格的原边导通平台')
    predicted_peak = _number(prediction.get('peak_V'))
    computed = None if predicted_peak is None or calculated_plateau is None else predicted_peak-calculated_plateau
    dense = row.get('dense_first_crests') or ()
    excursions = []
    for crest in dense:
        if (plateau := _number(crest.get('plateau_V'))) is not None:
            excursions.append(crest['first_crest_V']-plateau)
    measured = (max(excursions,key=lambda value:abs(value-computed))
                if computed is not None and dense and len(excursions)==len(dense) else None)
    yield item('首峰超出平台量',computed,measured,'需同一加密周期内的首峰与持续阻断平台')


def dense_observation_rows(case):
    """Report the worst verified local observation and its original same-window value."""
    replay = case.get('qr_dense_replay') or {}
    if not replay.get('dense_verified'):
        return []
    by_device = {row['ref']: row for row in (case.get('switching_stress') or {}).get('rows', ())}
    windows = {(row['cycle'],row['event']):row for row in replay['windows']}
    values = []
    for ref, peak in replay['peaks'].items():
        stress = by_device.get(ref)
        window = windows[peak['cycle'],peak['event']]
        values.append(dict(ref=ref,event=peak['event'],event_label='开通后' if peak['event']=='turn_on' else '关断后',
            peak_V=peak['peak_reverse_V'],original_V=window['baseline'][ref]['peak_reverse_V'],
            event_ns=peak.get('at_gate_relative_ns'),sample_gap_ns=window['max_sample_gap_s']*1e9,
            verdict=voltage_limit_status(stress) if stress else '待补器件限值',trace=peak.get('trace')))
    return values


def apply_dense_replay(stress, replay, tolerance):
    """Use verified same-command first crests for comparison, keeping the rating evidence."""
    if not replay.get('dense_verified'):
        return
    whole=replay.get('whole_cycle') or {}
    whole_peaks={item['ref']:item['replay']['peak_V'] for item in whole.get('rectifiers',())
                 if whole.get('dense_verified')}
    for row in stress.get('rows', ()):
        ref = row['ref']
        if peak := replay['peaks'].get(ref):
            row['dense_local_peak'] = dict(peak_reverse_V=peak['peak_reverse_V'], event=peak['event'])
        if ref in whole_peaks:
            row['dense_whole_peak_V'] = whole_peaks[ref]
        prediction = row['prediction']
        if row['event'] != _DIODE or (prediction.get('trace') or {}).get('reference') != 'design_gate_command_start':
            continue
        crests = [window.get('command_crests', {}).get(ref)
                  for window in replay['windows'] if window['event']=='turn_on']
        if not crests or not all(crests):
            continue
        comparisons = [_compare(prediction, dict(crest, peak_V=crest['first_crest_V']),
                                True, tolerance, False) for crest in crests]
        if not all(_number(comparison.get('delta_percent')) is not None for comparison in comparisons):
            continue
        candidate = max(range(len(crests)), key=lambda index:abs(comparisons[index]['delta_percent']))
        row['dense_first_crests'] = crests
        row['dense_first_crest'] = crests[candidate]
        row['dense_first_crest_comparison'] = comparisons[candidate]
        row['next_check'] = _diagnosis(_DIODE,prediction,crests[candidate],comparisons[candidate])


def draw_dense_observation(fig, row):
    axis = fig.subplots()
    series = row['trace']
    axis.plot(np.asarray(series['time_s'])*1e9,series['voltage_V'],color='C0',label='LTspice 局部加密')
    axis.scatter(row['event_ns'],row['peak_V'],color='C1',s=22,zorder=5,label='峰值样点')
    axis.set(xlabel='相对门极 50% 边沿 / ns',ylabel='阴极对阳极电压 / V',
             title=row['ref']+' '+row['event_label']+'反压峰值')
    axis.grid(alpha=.25)
    axis.legend(fontsize=8)


def draw_whole_rectifier(fig, row, whole):
    axis=fig.subplots()
    for key,label in (('baseline','原采样'),('replay','整周期加密采样')):
        wave=row[key]['waveform']
        axis.plot(np.asarray(wave['time_s'])*1e6,wave['reverse_V'],label=label,lw=.85 if key=='replay' else 1.2)
    axis.axvspan(*(value*1e6 for value in blocking_plateau_window(0.,whole['replay']['ton_s'])),
                color='tab:gray',alpha=.14,label='导通后段计量窗')
    axis.set(title=row['ref']+' 整周期反向电压',xlabel='相对各自门极 50% 上升沿 / µs',ylabel='阴极对阳极电压 / V')
    axis.grid(alpha=.25)
    axis.legend(fontsize=8)


def peak_for_comparison(row):
    """Select paired first crests and retain the raw maximum for stress limits."""
    observed = row['observed']
    if row.get('event') == _DIODE and row['prediction'].get('trace'):
        if dense := row.get('dense_first_crest'):
            return '加密同命令首峰', dense['first_crest_V'], row['dense_first_crest_comparison']
        first = row.get('first_crest_comparison')
        if first is not None:
            return '同命令首峰', observed.get('first_crest_V'), first
        check = row['comparison']
        status = ('首峰或同一门极命令起点待确认' if _number(check.get('delta_V')) is not None else check['status'])
        return '同命令首峰', None, dict(status=status)
    return '换流峰值', observed.get('peak_V'), row['comparison']


def trace_for_comparison(row):
    observed = row.get('dense_first_crest') or row['observed']
    return observed.get('trace')


def prediction_source_label(row):
    params = row['prediction'].get('parameters') or {}
    if params.get('capacitance_source') == 'vendor_junction':
        junction = params.get('vendor_junction') or {}
        digest = junction.get('library_sha256')
        return ' · '.join(filter(None,('计算使用原厂结模型',params.get('part_number'),
                                      f'SHA-256 {digest}' if digest else None)))
    if params.get('source'):
        return ' · '.join(filter(None,('计算使用规格书电容曲线',params.get('part_number'),params['source'])))
    return ''


def model_label(row):
    model = row.get('vendor_model') or {}
    if not model:
        return '通用行为器件'
    return '原厂模型 '+model.get('part_number','')


def draw(fig, row):
    observed = row.get('dense_first_crest') or row['observed']
    trace = trace_for_comparison(row)
    axis = fig.subplots()
    design_trace = row['prediction'].get('trace')
    compatible_reference = (design_trace and design_trace.get('reference')=='design_gate_command_start'
                            and trace.get('reference')=='gate_command_start')
    native_label = 'LTspice 局部加密' if row.get('dense_first_crest') else 'LTspice'
    times = np.asarray(trace['time_s'])
    values = np.asarray(trace['voltage_V'])
    if row.get('dense_first_crest'):
        selection = times <= design_trace['time_s'][-1]
        times, values = times[selection], values[selection]
    scale, unit = (1e9,'ns') if row.get('dense_first_crest') else (1e6,'µs')
    axis.plot(times*scale,values,label=native_label)
    if compatible_reference:
        axis.plot(np.asarray(design_trace['time_s'])*scale,design_trace['voltage_V'],label='独立换流计算')
    if row.get('dense_first_crest'):
        axis.scatter(observed['first_crest_delay_s']*scale,observed['first_crest_V'],
                     color='C0',s=18,zorder=4)
    predicted = row['prediction'].get('peak_V')
    if _number(predicted) is not None:
        axis.axhline(predicted,color='C1',linestyle='--',label='计算峰值')
    replay = None if row.get('dense_first_crest') else _number((row.get('boundary_replay') or {}).get('peak_V'))
    if replay is not None:
        axis.axhline(replay,color='C3',linestyle='-.',label='同边界复算峰值')
    plateau = observed.get('plateau_V')
    if plateau is not None:
        axis.axhline(plateau,color='C2',linestyle=':',label='仿真平台')
    axis.axvline(0.,color='.6',linewidth=.7)
    reference = '门极命令' if trace.get('reference')=='gate_command_start' else '门极边沿'
    axis.set(xlabel=f'相对{reference} / {unit}',ylabel='端子电压 / V',title=row['ref']+' '+row['event_label'])
    axis.grid(alpha=.25)
    axis.legend(fontsize=8)
