"""Controller teaching waveforms. Times, charge and voltage use SI."""
from html import escape
from itertools import product
import json


LEFT, RIGHT = 63, 624


def pulse_train(starts, on_time, duration):
    points = [(0., 0.)]
    for start in starts:
        end = min(duration, start + on_time)
        points.extend(((start, 0.), (start, 1.), (end, 1.)))
        if end < duration:
            points.append((end, 0.))
    points.append((duration, points[-1][1]))
    return points


def voltage_state(bus, ramp_source):
    period, command = 1 / 400e3, .30
    amplitude = float(bus) / 10 if ramp_source == 'feedforward' else 1.2
    duty = command / amplitude
    duration = 3 * period
    starts = [i * period for i in range(3)]
    ramp = [(x, v) for t in starts for x, v in ((t, 0.), (t + period, amplitude))]
    traces = [ramp, [(0., command), (duration, command)], pulse_train(starts, period * duty, duration)]
    result = f'斜坡幅值 {amplitude:.2f} V　占空比 {duty:.1%}　导通 {period*duty*1e6:.3f} µs'
    note = (f'保持比较命令 0.30 V。每个时钟沿开始导通，锯齿与水平虚线相交时关断。'
            f'若长期保持此命令，理想连续导通工作点为 {float(bus)*duty:.2f} V。')
    return traces, result, note


def cot_state(bus, timer):
    voltage, frequency, inductance = 3., 400e3, 10e-6
    duty = voltage / float(bus)
    on_time = duty / frequency if timer == 'adaptive' else .625e-6
    period = on_time / duty
    duration = 7.5e-6
    starts = [i * period for i in range(round(duration / period))]
    ripple = (float(bus) - voltage) * on_time / inductance
    valley, peak = 1 - ripple / 2, 1 + ripple / 2
    current = [(x, y) for t in starts for x, y in ((t, valley), (t + on_time, peak), (t + period, valley))]
    traces = [pulse_train(starts, on_time, duration), current]
    result = f'导通 {on_time*1e6:.3f} µs　关断 {(period-on_time)*1e6:.3f} µs　每相频率 {1/period/1e3:.1f} kHz'
    note = (f'负载 1 A，电感 10 µH。上升段与下降段的电流变化量同为 {ripple:.3f} A。'
            '可用相邻两个门极上升沿的间距核对频率。')
    return traces, result, note


LIGHT_WINDOW = 60e-6
SLOT = 1 / 500e3
ON = .4e-6
INDUCTANCE = 6e-6
CAPACITANCE = 47e-6
PEAK = (12. - 3.) * ON / INDUCTANCE
FREEWHEEL = INDUCTANCE * PEAK / 3.
CONDUCTION = ON + FREEWHEEL
PULSE_CHARGE = PEAK * CONDUCTION / 2
MODES = {'pfm': 'PFM 单脉冲', 'skip': 'PSM 跳脉冲', 'burst': 'Burst 成组'}


def pulse_schedules(load):
    """Each selectable load supplies a whole number of four-pulse packets per window."""
    count = round(load * LIGHT_WINDOW / PULSE_CHARGE)
    interval = LIGHT_WINDOW / count
    slots = round(LIGHT_WINDOW / SLOT)
    return {
        'pfm': [i * interval for i in range(count)],
        'skip': [((i * slots + count - 1) // count) * SLOT for i in range(count)],
        'burst': [(i // 4) * (4 * interval) + (i % 4) * SLOT for i in range(count)],
    }


def delivered_charge(age):
    """Integral of one triangular inductor current from its rising edge to age."""
    if age <= 0:
        return 0.
    if age < ON:
        return PEAK * age**2 / (2 * ON)
    if age < CONDUCTION:
        return PULSE_CHARGE - PEAK * (CONDUCTION-age)**2 / (2 * FREEWHEEL)
    return PULSE_CHARGE


def light_state(mode, milliamp):
    load = float(milliamp) * 1e-3
    schedules = pulse_schedules(load)
    starts = schedules[mode]
    current = [(0., 0.)]
    times = {0., LIGHT_WINDOW}
    for t in starts:
        current.extend(((t, 0.), (t + ON, PEAK), (t + CONDUCTION, 0.)))
        # Charge extrema occur when the inductor current crosses the load current.
        times.update((t + ON * load / PEAK, t + CONDUCTION - FREEWHEEL * load / PEAK))
        for j in range(5):
            times.update((t + ON*j/4, t + ON + FREEWHEEL*j/4))
    current.append((LIGHT_WINDOW, 0.))
    ripple = [(t, (sum(delivered_charge(t-start) for start in starts) - load*t) / CAPACITANCE)
              for t in sorted(times)]
    volts = [v for _, v in ripple]
    count = len(starts)
    frequency = count / LIGHT_WINDOW
    traces = [pulse_train(schedules[key], ON, LIGHT_WINDOW) for key in MODES] + [current, ripple]
    result = (f'{MODES[mode]} · {milliamp} mA　平均脉冲率 {frequency/1e3:.1f} kHz　'
              f'电容电压纹波 {(max(volts)-min(volts))*1e3:.2f} mVpp')
    periods = [b - a for a, b in zip(starts, starts[1:] + [LIGHT_WINDOW])]
    if mode == 'burst':
        note = (f'每包 4 脉冲，包内 500 kHz，包重复频率 {frequency/4/1e3:.1f} kHz。'
                f'末个脉冲续流结束到下包开始，电容单独供电 {(max(periods)-CONDUCTION)*1e6:.1f} µs。')
    elif mode == 'skip':
        gaps = sorted({round(gap / SLOT) for gap in periods})
        note = '门极上升沿落在 2 µs 的时钟网格上，相邻有效脉冲间隔为 ' + ' 或 '.join(str(n) for n in gaps) + ' 个时钟周期。'
    else:
        note = f'相邻请求间距 {1e6/frequency:.2f} µs，按负载所需电荷触发。每个有效脉冲送入输出端 0.48 µC。'
    return traces, result, note


def llc_window_state(command, ramp):
    """One local positive half-cycle, using the threshold rules in llc_spice."""
    from llc_settings import DEFAULTS
    target, slope = float(command), float(ramp)*1e3
    a = DEFAULTS['llc_hhc_sense']
    lo, hi = (.5 / DEFAULTS['llc_fmax'], .5 / DEFAULTS['llc_fmin'])
    dead = DEFAULTS['llc_dead_time']
    def compare(t):
        return a*(-50 + 20e6*t) + slope*max(0.,t-dead)
    # For all displayed thresholds the crossing of the extrapolated line
    # follows the dead interval. The trace itself ends at the actual event.
    crossing = (target + 50*a + slope*dead)/(a*20e6+slope)
    t = min(hi, max(lo, crossing))
    if crossing < lo:
        why = '提前越阈，等待最短半周结束'
    elif crossing > hi:
        why = '未达阈值，最长半周强制换相'
    else:
        why = '在允许窗口内越阈换相'
    duration = 9e-6
    traces = ([(s,compare(s)) for s in (0., dead, t)], [(0., target),(hi, target)],
              pulse_train([lo], hi-lo, duration), pulse_train([dead], t-dead, duration))
    result = f'{why}。半周 {t*1e6:.3f} µs，门极高电平 {(t-dead)*1e6:.3f} µs。'
    note = (f'本次换相时比较电压为 {compare(t):.4f} V。若正负半周相同，折算频率 {0.5/t/1e3:.2f} kHz。'
            '第一行只画到实际换相点，第二行标明定时器规定的范围。改变斜坡时保持示意电容电压不变。')
    return traces, result, note


def modulation_figure(kind):
    buses = ('有效母线', (('12', '12 V'), ('18', '18 V')))
    if kind == 'voltage':
        controls = [buses, ('比较器斜坡', (('feedforward', '随母线前馈'), ('constant', '固定 1.2 V')))]
        lanes = [('锯齿与比较命令 / V', 0., 2., '0', '2'), ('高侧开关导通命令', 0., 1., '关', '开')]
        mapping, duration, ticks = [0, 0, 1], 7.5e-6, 3
        compute = voltage_state
        caption = '图 8-1　固定时钟下的电压模式。上图实线为锯齿，虚线为补偿命令。下图高电平表示功率开关受令导通。'
    elif kind == 'cot':
        controls = [buses, ('导通定时', (('fixed', '固定 0.625 µs'), ('adaptive', '随母线自适应')))]
        lanes = [('高侧开关导通命令', 0., 1., '关', '开'), ('电感电流 / A', 0., 1.6, '0', '1.6')]
        mapping, duration, ticks = [0, 1], 7.5e-6, 3
        compute = cot_state
        caption = '图 9-1　同一只 Buck 保持 3 V / 1 A 时的两种导通定时。两行使用同一时间轴，电感电流在开关导通期间上升。'
    elif kind == 'llc':
        controls = [('换相阈值', (('1.1125','1.1125 V'),('0.25','0.25 V'),('2.4','2.4 V'))),
                    ('人工斜坡', (('150','150 kV/s'), ('80','80 kV/s'), ('220','220 kV/s')))]
        lanes = [('比较电压与阈值 / V', -.5, 2.6, '−0.5', '2.6'),
                 ('允许阈值触发的时间窗', 0., 1., '禁', '允'),
                 ('本半周门极指令', 0., 1., '关', '开')]
        mapping, duration, ticks = [0,0,1,2], 9e-6, 6
        compute = llc_window_state
        caption = '图 10-2　HHC 正半周换相示意。绿线为比较电压，橙色虚线为阈值。门极下降沿给出本半周的结束时刻。'
    else:
        controls = [('展开电流与纹波', tuple(MODES.items())), ('负载电流', tuple((str(n), f'{n} mA') for n in (64, 32, 96)))]
        lanes = [(label + ' · 导通命令', 0., 1., '关', '开') for label in MODES.values()]
        lanes.extend([('选中方式 · 电感电流 / A', 0., .6, '0', '0.6'),
                      ('选中方式 · 电容电压相对起点 / mV', -.010, .040, '−10', '40')])
        mapping, duration, ticks = list(range(5)), LIGHT_WINDOW, 6
        compute = light_state
        caption = '图 11-1　三种轻载调制的等电荷比较。前三行并排对照门极时序，后两行展开所选方式。纵轴范围在切换时保持一致。'

    def x(t):
        return LEFT + t / duration * (RIGHT - LEFT)

    def y(value, lane):
        _, low, high, _, _ = lanes[lane]
        return 67 + 77 * lane - (value - low) / (high - low) * 38

    selectors = []
    for label, options in controls:
        opts = ''.join(f'<option value="{key}">{value}</option>' for key, value in options)
        selectors.append(f'<label>{label}<select>{opts}</select></label>')
    states = {}
    for options in product(*(opts for _, opts in controls)):
        keys = [key for key, _ in options]
        traces, result, note = compute(*keys)
        paths = ['M' + ' '.join(f'{x(t):.2f},{y(v,lane):.2f}' for t, v in points)
                 for points, lane in zip(traces, mapping)]
        states[','.join(keys)] = dict(paths=paths, result=result, note=note)
    first = next(iter(states.values()))
    baseline = 67 + 77 * (len(lanes) - 1)
    axis = []
    for lane, (label, low, high, low_label, high_label) in enumerate(lanes):
        top, bottom = y(high, lane), y(low, lane)
        axis.append(f'<text x="8" y="{top-9:g}" class="lane-title">{label}</text>')
        for v, name in ((bottom, low_label), (top, high_label)):
            axis.append(f'<path d="M{LEFT} {v:g}H{RIGHT}"/><text x="{LEFT-8}" y="{v+4:g}" text-anchor="end">{name}</text>')
        if low < 0 < high:
            axis.append(f'<path class="wave-zero" d="M{LEFT} {y(0,lane):g}H{RIGHT}"/>'
                        f'<text x="{RIGHT+4}" y="{y(0,lane)+4:g}">0</text>')
        for i in range(ticks+1):
            ax = x(duration*i/ticks)
            axis.append(f'<path d="M{ax:g} {top:g}V{bottom:g}"/>')
    for i in range(ticks+1):
        axis.append(f'<text x="{x(duration*i/ticks):g}" y="{baseline+19}" text-anchor="middle">{duration*1e6*i/ticks:g}</text>')
    axis.append(f'<text x="{(LEFT+RIGHT)/2:g}" y="{baseline+39}" text-anchor="middle">时间 / µs</text>')
    colors = {'voltage':['green','command','blue'], 'cot':['blue','green'],
              'llc':['green','command','purple','blue'], 'light':['blue','amber','purple','green','ink']}[kind]
    marks = ''.join(f'<path class="wave-trace {color}" d="{line}"/>' for color, line in zip(colors, first['paths']))
    payload = escape(json.dumps(states, ensure_ascii=False, separators=(',', ':')), quote=True)
    return (f'<figure class="mod-lab" id="lab-{kind}" data-states="{payload}">'
            f'<div class="lab-controls">{"".join(selectors)}<button type="button" class="reset-lab">恢复初值</button></div>'
            '<div class="wave-scroll" tabindex="0" role="region" aria-label="时序图，窄屏可横向滚动">'
            f'<svg viewBox="0 0 652 {baseline+49}" role="img" aria-label="{caption}">'
            f'<g class="wave-axis">{"".join(axis)}</g>{marks}</svg></div>'
            '<small class="wave-scroll-tip">左右滑动可查看完整时间轴。</small>'
            f'<div class="lab-reading" aria-live="polite"><strong>{first["result"]}</strong><p>{first["note"]}</p></div>'
            f'<figcaption>{caption} 教学算例。</figcaption></figure>')
