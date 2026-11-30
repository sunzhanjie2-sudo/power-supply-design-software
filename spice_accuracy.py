"""Audit independent calculations against circuit measurements, excluding FRA."""

import math

import numpy as np


LIMIT_PERCENT = 5.
MIN_TREND_CORRELATION = .95
_PHASE = (np.arange(256) + .5) / 256


def _finite(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _quantity(group, metric, unit, design, simulation, *, comparable, reason='', zero_floor=0.):
    delta, difference = None, None
    status = '待补证据'
    if comparable and _finite(design) and _finite(simulation):
        difference = simulation - design
        if abs(design)>zero_floor:
            delta = 100 * (difference / abs(design))
            # A few ulps of margin preserve the inclusive mathematical limit.
            status = '超出 5%' if abs(delta) > LIMIT_PERCENT + 1e-12 else '符合 5%'
        elif simulation == 0:
            status = '两侧均为零'
        elif zero_floor:
            reason = '计算变化量接近数值零，需先确定绝对量判据'
        else:
            reason = '设计基准为零，需先确定绝对量判据'
    return dict(group=group, metric=metric, unit=unit, design=design if _finite(design) else None,
                simulation=simulation if _finite(simulation) else None, delta_percent=delta, delta_absolute=difference,
                status=status, reason=reason)


def _from_rows(group, rows, *, eligible=True):
    for row in rows:
        design = row.get('design', row.get('expected'))
        simulation = row.get('simulation', row.get('observed'))
        original_delta = row.get('delta_percent', row.get('error_pct'))
        comparable = eligible and (_finite(original_delta) or
                                   (design == 0 and row.get('status') in ('零基准，列绝对值', '不计算零基准百分比')))
        yield _quantity(group, row.get('metric', row.get('name')), row.get('unit',''), design, simulation,
                        comparable=comparable, reason='' if comparable else row.get('status', '比较口径未对齐'))


def _stress_rows(case):
    from qr_stress_evidence import peak_for_comparison, reverse_components

    for row in (case.get('switching_stress') or {}).get('rows', ()):
        prediction, observed = row['prediction'], row['observed']
        label, observed_peak, comparison = peak_for_comparison(row)
        comparable = _finite(comparison.get('delta_percent'))
        yield _quantity('换流尖峰', row['ref'] + ' ' + label, 'V', prediction.get('peak_V'),
            observed_peak, comparable=comparable, reason='' if comparable else comparison.get('status',''))
        if row.get('event')=='diode_reverse' and prediction.get('trace'):
            calc = prediction.get('peak_delay_s')
            sim = observed.get('first_crest_delay_s')
            if _finite(calc) and (crests := row.get('dense_first_crests')):
                delays = [crest['first_crest_delay_s'] for crest in crests]
                if all(_finite(delay) for delay in delays):
                    sim = max(delays,key=lambda delay:abs(delay-calc))
            yield _quantity('换流尖峰',row['ref']+' 首峰相对门极命令延时','ns',
                calc*1e9 if _finite(calc) else None, sim*1e9 if _finite(sim) else None,
                comparable=comparable, reason='' if comparable else comparison.get('status',''))
        if row.get('event')=='diode_reverse' and 'blocking_plateau' in row:
            for item in reverse_components(row):
                calc, sim = item['design'], item['simulation']
                matched = _finite(calc) and _finite(sim)
                yield _quantity('整流管反压',row['ref']+' '+item['label'],'V',calc,sim,
                                comparable=matched,reason='' if matched else item['reason'],zero_floor=1e-9)


def _cross_rows(case, settings):
    cross = case.get('cross') or {}
    if not settings.get('cross_enabled') or not cross.get('supported'):
        return
    if not cross.get('complete'):
        yield _quantity('交叉调整率','角点覆盖','',None,None,comparable=False,reason='至少一个角点缺少有效设计或仿真证据')
    for row in cross.get('records', ()):
        calc, sim = row.get('design') or (), row.get('simulation') or ()
        for index in range(max(len(calc),len(sim))):
            yield _quantity('负载角点', f"{row['id']} · OUT{index+1} 端口均值", 'V',
                calc[index] if index<len(calc) else None, sim[index] if index<len(sim) else None,
                comparable=bool(row.get('settled')))
    if not cross.get('complete'):
        return
    summary = cross.get('summary') or {}
    expected = {row['id']:row for row in summary.get('design', ())}
    for measured in summary.get('simulation', ()):
        rail = measured['id']
        estimate = expected.get(rail, {})
        for key, label, unit in (('V_min','端口区间下限','V'), ('V_max','端口区间上限','V'),
                                ('cross_only_pct','同载交叉变化','%')):
            # No same-load pair means cross-only is inapplicable, even if a
            # summary from earlier software stored a placeholder zero.
            if key == 'cross_only_pct':
                others = {}
                for record in cross.get('records', ()):
                    powers = tuple(record.get('powers') or ())
                    if len(powers)>=rail:
                        others.setdefault((record.get('V_in'), powers[rail-1]),set()).add(powers)
                if not any(len(pairs)>1 for pairs in others.values()):
                    continue
            yield _quantity('交叉调整率', f'OUT{rail} {label}',unit,estimate.get(key),measured.get(key),
                            comparable=bool(estimate.get('complete') and measured.get('complete')),
                            zero_floor=1e-9 if key=='cross_only_pct' else 0.)


def _cycle_correlation(expected, observed):
    """Compare polarity and shape after subtracting only the DC components."""
    expected = expected - np.mean(expected)
    observed = observed - np.mean(observed)
    scale = np.linalg.norm(expected) * np.linalg.norm(observed)
    if scale <= 0 or not np.isfinite(scale):
        return None
    return float(np.clip(np.dot(expected, observed) / scale, -1, 1))


def edge_trend(metric, design, observed):
    """Compare over a common elapsed-time window from the respective drive edges."""
    score, duration = None, None
    if design and observed and (not (design.get('reference') or observed.get('reference')) or
                                (design.get('reference')=='design_gate_command_start' and
                                 observed.get('reference')=='gate_command_start')):
        traces = [(np.asarray(curve['time_s'], dtype=float), np.asarray(curve['voltage_V'], dtype=float))
                  for curve in (design,observed)]
        if all(len(t)>=3 and t.shape==v.shape and np.isfinite(t).all() and np.isfinite(v).all()
               and np.all(np.diff(t)>0) for t,v in traces):
            start, end = max(t[0] for t,_ in traces), min(t[-1] for t,_ in traces)
            if end>start:
                samples = np.linspace(start,end,256)
                score = _cycle_correlation(*(np.interp(samples,t,v) for t,v in traces))
                duration = float(end-start)
    status = ('待补证据' if score is None else
              '趋势一致' if score>=MIN_TREND_CORRELATION else '趋势不一致')
    return dict(metric=metric, minimum_correlation=score, cycles=None, window_s=duration, status=status)


def _stress_trend(row):
    from qr_stress_evidence import peak_for_comparison

    comparable = _finite(peak_for_comparison(row)[2].get('delta_percent'))
    design = row['prediction'].get('trace') if comparable else None
    metric = row['ref']+' 局部换流电压'
    if crests := row.get('dense_first_crests'):
        candidates = [edge_trend(metric,design,crest['trace']) for crest in crests]
        worst = min(candidates,key=lambda trend:trend['minimum_correlation']
                    if trend['minimum_correlation'] is not None else -2.)
        return dict(worst,cycles=len(crests))
    return edge_trend(metric,design,row['observed'].get('trace'))


def qr_rectifier_cycle_audit(pair):
    from qr_rectifier_pairing import FIELDS

    ref = pair['ref']
    quantities = [_quantity('整周期整流管反压',f'{ref} {label}',unit,pair['design'][key],
                            pair['simulation'][key],comparable=True,zero_floor=1.e-9)
                  for key,label,unit in FIELDS]
    trends = []
    for item in pair['trends']:
        value = item['correlation']
        status = ('待补证据' if value is None else
                  '趋势一致' if value>=MIN_TREND_CORRELATION else '趋势不一致')
        trends.append(dict(metric=f"{ref} {item['label']}",minimum_correlation=value,cycles=1,
                           window_s=item['window_s'],status=status))
    return quantities,trends


def _transient_audit(pairs, group, subject_for, fields):
    quantities, trends = [], []
    for event in pairs:
        subject = subject_for(event)
        for key, name, unit, scale in fields:
            design = event['expected'].get(key)
            native = event['observed'].get(key)
            same_scope = _finite(design) and _finite(native)
            reason = (event.get('metric_reasons') or {}).get(key,'')
            if not same_scope and not reason:
                reason = ('两侧在观察窗内均未达到该条件' if design is None and native is None
                          else '只有一侧在观察窗内达到该条件')
            row = _quantity(group,f'{subject} {name}',unit,
                design*scale if _finite(design) else None,native*scale if _finite(native) else None,
                comparable=same_scope,reason=reason)
            if not same_scope and (_finite(design) != _finite(native)) and key in ('in_band_s','recovery_s'):
                row['status'] = '状态不一致'
            quantities.append(row)
        correlation = event.get('correlation')
        status = ('待补证据' if not _finite(correlation) else
                  '趋势一致' if correlation>=MIN_TREND_CORRELATION else '趋势不一致')
        axis = (event.get('waveform') or {}).get('time_s')
        duration = axis[-1]-axis[0] if axis is not None and len(axis)>1 else None
        trends.append(dict(metric=subject+' 端口电压时域响应',minimum_correlation=correlation,
                           window_s=duration,cycles=None,status=status))
    return quantities, trends


def _load_step_audit(pair):
    return _transient_audit(pair['events'],'负载阶跃',
        lambda event:f"OUT{event['rail']} {event['before']:.0%} → {event['after']:.0%}",
        (('before_v','阶跃前电压','V',1.), ('min_v','最低电压','V',1.),
         ('max_v','最高电压','V',1.), ('final_v','末段电压','V',1.),
         ('droop_v','压降','V',1.), ('overshoot_v','过冲','V',1.), ('recovery_s','恢复时间','ms',1e3)))


def _startup_audit(pair):
    partial = pair.get('full_window') is False
    if partial:
        prefix = f"前 {pair['window_s']*1e3:.4g} ms "
    else:
        prefix = ''
    settling = () if partial else (('in_band_s','持续入带时刻','ms',1e3),)
    quantities,trends = _transient_audit(pair['ports'],'启动',lambda port:f"OUT{port['rail']} 启动",
        (('t10_s','达到 10% 时间','ms',1e3), ('t90_s','达到 90% 时间','ms',1e3),
         ('rise_s','10% 至 90% 上升时间','ms',1e3), ('peak_v',prefix+'电压峰值','V',1.), *settling))
    if partial:
        for port in pair['ports']:
            quantities.append(_quantity('启动',f"OUT{port['rail']} 完整窗持续入带时刻",'ms',None,None,
                comparable=False,reason='已比较启动初段，完整启动窗待独立计算'))
    for device in pair.get('devices', ()):
        name = device['ref']+' '+device['metric']
        quantities.append(_quantity('启动',name,device['unit'],device.get('design'),device.get('simulation'),
                                    comparable=True,reason=device.get('reason','')))
        if 'correlation' in device:
            correlation = device['correlation']
            status = ('待补证据' if not _finite(correlation) else
                      '趋势一致' if correlation>=MIN_TREND_CORRELATION else '趋势不一致')
            trends.append(dict(metric=device.get('trend_metric',device['ref']+' 启动窗电感电流逐周期峰值'),
                               minimum_correlation=correlation,cycles=None,status=status))
    return quantities,trends


def cycle_trends(raw, ranges, channels, period):
    """Compare waveform trends on up to 5 consecutive gate-aligned cycles.

    Each channel is (metric, design seconds, design samples, positive RAW
    trace, negative RAW trace or None). The period magnitude is audited
    separately as switching frequency. No per-signal time shift is fitted.
    """
    if len(ranges)<3 or not _finite(period) or period<=0:
        return []
    ranges = ranges[-5:]
    time = raw.time
    begin, finish = ranges[0][0], ranges[-1][1]
    first = max(0, int(np.searchsorted(time, begin))-1)
    last = min(len(time), int(np.searchsorted(time, finish, side='right'))+1)
    selected = slice(first,last)
    axis = time[selected]
    points = [start + _PHASE * (end-start) for start, end in ranges]
    rows = []
    for name, design_time, values, positive, negative in channels:
        score = None
        design_time = np.asarray(design_time if design_time is not None else (), dtype=float)
        values = np.asarray(values if values is not None else (), dtype=float)
        if (axis.size >= 2 and axis[0]<=begin<finish<=axis[-1] and len(design_time)>=2 and
                values.shape==design_time.shape and np.all(np.isfinite(design_time)) and
                np.all(np.isfinite(values)) and np.all(np.diff(design_time)>0) and
                design_time[0]<=_PHASE[0]*period and design_time[-1]>=_PHASE[-1]*period and
                positive in raw.names and (negative is None or negative in raw.names)):
            trace = raw.trace(positive)[selected].astype(float)
            if negative:
                trace -= raw.trace(negative)[selected]
            expected = np.interp(_PHASE*period, design_time, values)
            scores = [_cycle_correlation(expected,np.interp(sample,axis,trace)) for sample in points]
            if all(item is not None for item in scores):
                score = min(scores)
        status = ('待补证据' if score is None else
                  '趋势一致' if score>=MIN_TREND_CORRELATION else '趋势不一致')
        rows.append(dict(metric=name, minimum_correlation=score, cycles=len(ranges), status=status))
    return rows


def capacitor_ripple_trace(wf, include_esl):
    """Use the applicable fixed-component trace from the design spectrum."""
    if wf.get('ripple_impedance_model')=='curve':
        return None
    low = wf.get('vout_ripple')
    if low is not None and include_esl and wf.get('v_esl') is not None:
        return np.asarray(low) + np.asarray(wf['v_esl'])
    return low


def _boost_esl_trends(raw,ranges,edge,period,gate_drive):
    """Compare the measured switching edges and the slow intervals between them."""
    specs = (('Q1 漏源电压','v_sw','v(sw)','v(sense)'),
             ('D1 端子电流','i_d','i(v_d1)',None),
             ('输出电容端电压','vout','v(cap1)','v(sgnd)'))
    local_time = np.linspace(-15e-9,100e-9,461)
    spans = ranges[-5:]
    duty_time = edge['duty']*period
    rows = []
    for name,key,positive,negative in specs:
        scores = [[],[],[]]
        if positive in raw.names and (not negative or negative in raw.names):
            expected = edge[key]
            design_on = np.interp(np.mod(local_time,period),edge['t'],expected)
            design_off = np.interp(np.mod(duty_time+local_time,period),edge['t'],expected)
            design_between = np.r_[np.linspace(local_time[-1],duty_time+local_time[0],128),
                                  np.linspace(duty_time+local_time[-1],period+local_time[0],128)]
            for start,end in spans:
                left,right = np.searchsorted(raw.time,[start-30e-9,end+110e-9])
                window = slice(max(0,left-1),min(len(raw.time),right+1))
                t = raw.time[window]
                if len(t)<5 or t[0]>start+local_time[0] or t[-1]<end:
                    continue
                command = raw.trace('v(gate)')[window]-raw.trace('v(sense)')[window]
                crossing = np.flatnonzero((t[:-1]>=start)&(t[1:]<=end)&
                    (command[:-1]>=gate_drive/2)&(command[1:]<gate_drive/2))
                if len(crossing)!=1:
                    continue
                i = crossing[0]
                off = t[i]+(t[i+1]-t[i])*(command[i]-gate_drive/2)/(command[i]-command[i+1])
                if min(off-start,end-off,duty_time,period-duty_time)<=local_time[-1]-local_time[0]:
                    continue
                y = raw.trace(positive)[window].astype(float)
                if negative:
                    y -= raw.trace(negative)[window]
                scores[0].append(_cycle_correlation(design_on,np.interp(start+local_time,t,y)))
                scores[1].append(_cycle_correlation(design_off,np.interp(off+local_time,t,y)))
                between = np.r_[np.linspace(start+local_time[-1],off+local_time[0],128),
                                np.linspace(off+local_time[-1],end+local_time[0],128)]
                scores[2].append(_cycle_correlation(np.interp(design_between,edge['t'],expected),
                                                   np.interp(between,t,y)))
        for index,label in enumerate(('开通沿','关断沿','两沿之间')):
            if index==2 and key!='vout':
                continue  # Full-cycle switch and diode trends appear in the main rows.
            found = scores[index]
            score = min(found) if len(spans)>=3 and len(found)==len(spans) and all(x is not None for x in found) else None
            status = ('待补证据' if score is None else '趋势一致' if score>=MIN_TREND_CORRELATION else '趋势不一致')
            rows.append(dict(metric=f'{name} · {label}',minimum_correlation=score,cycles=len(found),status=status,
                            window_s=float(local_time[-1]-local_time[0]) if index<2 else None))
    return rows


def nominal_trends(raw, result, topology, cycles, *, include_esl=False, boost_edges=None, gate_drive=10.):
    """Use native gate edges and matching power-stage traces."""
    wf, op = result['wf'], result['op']
    period = 1 / op['f_sw']
    if topology == 'QR-FLYBACK':
        ranges = [(row['start_s'], row['end_s']) for row in cycles]
    else:
        rises = [row.get('gate_rise_s') for row in cycles]
        ranges = [(a,b) for a,b in zip(rises,rises[1:]) if a is not None and b is not None and b>a]
    noniso = topology in ('BUCK','BOOST')
    primary = 'iL' if noniso else 'i_primary'
    channels = [
        ('L1 电感电流' if noniso else '原边绕组电流', wf['t'], wf.get(primary),'i(lp)',None),
        ('Q1 漏源电压', wf['t'], wf.get('v_sw'),'v(drain)','v(sense)'),
    ]
    for index, branch in enumerate(wf.get('outputs') or [wf],1):
        # ACF winding observer has the opposite direction; compare its
        # output-choke current at the physical inductor instead.
        rectifier = ('i(v_d1)' if noniso else f'i(lo{index})' if topology=='ACF-FORWARD' else f'i(ls{index})')
        channels.append((f'OUT{index} '+('输出电感电流' if topology=='ACF-FORWARD' else
                                        '整流管电流' if noniso else '副边绕组电流'),
                         boost_edges['t'] if boost_edges else branch['t'],
                         boost_edges['i_d'] if boost_edges else branch.get('iL' if topology=='ACF-FORWARD' else 'i_s'),
                         rectifier,None))
        if not boost_edges:
            channels.append((f'OUT{index} 电容端电压纹波',branch['t'],capacitor_ripple_trace(branch,include_esl),
                             f'v(cap{index})','v(sgnd)'))
    rows = cycle_trends(raw,ranges,channels,period)
    if boost_edges:
        rows.extend(_boost_esl_trends(raw,ranges,boost_edges,period,gate_drive))
    return rows


def build_accuracy(evidence):
    """Keep gaps visible. Model fitting diagnostics and loop results are excluded."""
    from qr_stress_evidence import dense_observation_rows

    settings = evidence.get('settings') or {}
    cases = []
    for case in evidence.get('cases', ()):
        stress_only = evidence.get('schema') == 'powerdesign-qr-stress-bench-1'
        quantities = list(_stress_rows(case))
        whole_trends = []
        ready = bool(case.get('nominal_comparable', case.get('status')=='完成'))
        rows = case.get('rows') or case.get('metrics') or ()
        steady = (case.get('startup_accuracy') or {}).get('steady_accuracy') or {}
        independent_devices = steady['devices'] if ready and steady.get('available') else ()
        power_replaced = {name for device in independent_devices for name in device.get('replaces_power_stage', ())}
        quantities.extend(_from_rows('功率级稳态',(row for row in rows if row['metric'] not in power_replaced),
                                     eligible=ready and not case.get('fault_test')))
        replaced = {name for device in independent_devices for name in device['replaces']}
        white_box = (case.get('white_box') or {}).get('rows', ())
        quantities.extend(_from_rows('器件稳态',(row for row in white_box if row['metric'] not in replaced),eligible=ready))
        for device in independent_devices:
            quantities.append(_quantity('器件稳态',device['ref']+' '+device['metric'],device['unit'],
                                        device['design'],device['simulation'],comparable=True))
            if 'trend_metric' in device:
                value = device.get('correlation')
                status = ('待补证据' if not _finite(value) else
                          '趋势一致' if value>=MIN_TREND_CORRELATION else '趋势不一致')
                whole_trends.append(dict(metric=device['trend_metric'],minimum_correlation=value,
                                         cycles=steady['clock_cycles'],window_s=steady['end_s']-steady['start_s'],
                                         status=status))
        quantities.extend(_cross_rows(case,settings))
        replay = case.get('qr_dense_replay') or {}
        whole = replay.get('whole_cycle') or {}
        paired = case.get('qr_rectifier_cycle_accuracy') or whole.get('independent_rectifier') or {}
        if paired:
            amounts, traces = qr_rectifier_cycle_audit(paired)
            quantities.extend(amounts)
            whole_trends.extend(traces)
        if replay:
            if not replay.get('dense_verified'):
                quantities.append(_quantity('换流尖峰','原厂整流管局部加密','',None,None,
                    comparable=False,reason=replay.get('reason','')))
            for observation in dense_observation_rows(case):
                if observation['event']=='turn_off':
                    quantities.append(_quantity('换流尖峰',observation['ref']+' 关断后反向峰值','V',
                        None,observation['peak_V'],comparable=False,reason='已取得加密仿真，缺少同边界的独立关断周期结果'))
            if whole.get('dense_verified'):
                quantities.extend(_quantity('整周期绕组电流',ref+' RMS','A',None,value,
                    comparable=False,reason='已取得整周期加密仿真，缺少同一端子电流的独立计算')
                    for ref,value in whole['replay']['winding_rms_A'].items())
                for item in whole.get('rectifiers',()):
                    if item['ref']==paired.get('ref'):
                        continue
                    for key,label in (('peak_V','反压整周期最大值'),('late_ringing_Vpp','导通后段振铃峰峰值')):
                        quantities.append(_quantity('整周期整流管反压',item['ref']+' '+label,'V',None,item['replay'][key],
                            comparable=False,reason=whole.get('independent_reason') or
                            '已取得整周期加密仿真，缺少同口径独立整周期结果'))
                    whole_trends.append(dict(metric=item['ref']+' 整周期反压波形',minimum_correlation=None,
                                             cycles=1,status='待补证据'))
            elif settings.get('qr_dense_replay')==2:
                quantities.append(_quantity('整周期绕组电流','单周期绕组有效值','A',None,None,
                    comparable=False,reason=whole.get('reason') or replay.get('reason','')))
        missing = []
        if case.get('fault_test'):
            missing.append(('保护','短路电流与动作时序缺少同工况预测'))
        elif not stress_only:
            if not rows:
                missing.append(('功率级稳态','缺少额定稳态对照'))
            missing.append(('启动','其余启动器件峰值缺少同口径的独立预测'))
        if settings.get('line_load_enabled') and not case.get('fault_test'):
            missing.append(('线载动态','缺少同步输入与负载跳变的独立时域对照'))
        quantities.extend(_quantity(group,reason,'',None,None,comparable=False,reason=case.get('error',''))
                          for group,reason in missing)
        trends = list(case.get('waveform_trends') or ())
        if not trends and not stress_only:
            trends.append(dict(metric='稳态开关波形', minimum_correlation=None,cycles=0,status='待补证据'))
        trends.extend(whole_trends)
        if not case.get('fault_test') and not stress_only:
            startup = case.get('startup_accuracy') or {}
            if startup.get('available') and startup.get('ports'):
                pairs, comparisons = _startup_audit(startup)
                quantities.extend(pairs)
                trends.extend(comparisons)
            else:
                quantities.append(_quantity('启动','端口时域响应','',None,None,comparable=False,
                    reason=startup.get('reason') or '缺少相同上电工况的独立时域预测'))
            step = (case.get('load_transient') or {}).get('transient_accuracy') or {}
            if ready and step.get('available') and step.get('events'):
                pairs, comparisons = _load_step_audit(step)
                quantities.extend(pairs)
                trends.extend(comparisons)
            else:
                quantities.append(_quantity('负载阶跃','双向时域响应','',None,None,comparable=False,
                    reason=step.get('reason') or '缺少可用于统一判差的同负载模型、带宽及时窗对照'))
        for row in (case.get('switching_stress') or {}).get('rows', ()):
            trends.append(_stress_trend(row))
        if not trends:
            trends.append(edge_trend('局部换流电压',None,None))
        cases.append(dict(id=case['id'], voltage=case['voltage'], quantities=quantities, trends=trends))
    all_status = [row['status'] for case in cases for group in ('quantities','trends') for row in case[group]]
    passed = sum(value in ('符合 5%','两侧均为零','趋势一致') for value in all_status)
    failed = sum(value in ('超出 5%','趋势不一致','状态不一致') for value in all_status)
    return dict(limit_percent=LIMIT_PERCENT,min_trend_correlation=MIN_TREND_CORRELATION,
                passed=passed, failed=failed, pending=len(all_status)-passed-failed, cases=cases,
                status='未达成' if failed else '待补证据' if not all_status or '待补证据' in all_status else '本报告覆盖项符合')


def summary_text(audit):
    return (f"{audit['status']} · 符合 {audit['passed']} 项 · 不一致 {audit['failed']} 项 · "
            f"待补证据 {audit['pending']} 项")
