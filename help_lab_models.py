"""Operating points and plot data for the worked experiments in the offline manuals.

Values are generated when the reading edition is built. The browser only
selects verified cases. The three-output lesson uses the book's archived run.
"""
from dataclasses import dataclass
from itertools import product
import json
from math import cos, isclose, pi

from app_resources import resource_path


@dataclass
class Control:
    label: str
    choices: list
    initial: int
    slider: bool = True


@dataclass
class Plot:
    x: str
    y: str
    xticks: tuple
    yticks: tuple
    legend: tuple
    log_x: bool = False
    xlabels: tuple = ()
    xlim: tuple = ()
    static: tuple = ()  # (legend index, ordered physical x/y pairs)
    reference_y: float | None = None
    equal_units: bool = False
    scrub_control: int | None = None  # move this control by picking the nearest cursor on the x axis


@dataclass
class Marks:
    lines: tuple = ()
    cursor: float | None = None
    points: tuple = ()  # (legend index, x, y, readable value)
    label_points: bool = False
    bundles: tuple = ()  # (series, center x, center y, full width, full height), in axis units
    ticks: tuple = ()  # optional linear x/y ticks with the same fractional grid positions


@dataclass
class Frame:
    plots: tuple
    values: tuple
    calculation: str


@dataclass
class Experiment:
    controls: tuple
    plots: tuple
    metrics: tuple
    frames: list  # itertools.product order of the control choices


def buck():
    from power_stage import DEFAULT_PARAMS, compute_nonllc_op
    inductances = [10, 15, 20, 25, 30, 40, 50, 60, 80, 100]
    currents = [.25, .375, .5, .75, 1, 1.25, 1.5, 1.75, 2, 2.5, 3]
    frames = []
    for inductance, current in product(inductances, currents):
        op = compute_nonllc_op(dict(DEFAULT_PARAMS, topology='BUCK', V_in=24, V_out=12, P_out=12*current,
                                    f_sw=100e3, L=inductance*1e-6, eta_guess=1))
        period = op['Ts'] * 1e6
        ton = period * op['D']
        end = min(period, period * (op['D'] + op['Dp']))
        valley, peak = op['I_L_min'], op['I_L_pk']
        wave = [(0, valley), (ton, peak), (end, valley), (period, valley)]
        plots = (Marks(lines=((0, wave), (1, [(0, current), (period, current)])),
                       points=((0, ton, peak, f'峰值 {peak:.3f} A'),)),)
        mode = op['mode']
        if abs(valley) < 1e-10 and isclose(end, period):
            mode = '临界导电'
        idle = max(0, period - end)
        if mode == 'DCM':
            note = f'三角形面积求平均，½ × {peak:.3f} A × {end:.3f} µs ÷ 10 µs = {current:g} A。余下 {idle:.3f} µs 电流为零。'
        else:
            note = f'ΔI = (24 − 12) V × 5 µs ÷ {inductance:g} µH = {op["dI_L"]:.3f} A。谷值等于 {current:g} A 减去半个峰峰值，为 {max(0,valley):.3f} A。'
        frames.append(Frame(plots, (mode, f'{peak-valley:.3f} A', f'{max(0,valley):.3f} A', f'{idle:.3f} µs'), note))
    return Experiment((Control('电感 L', [f'{v} µH' for v in inductances], inductances.index(20)),
                       Control('负载电流 Iₒ', [f'{v:g} A' for v in currents], currents.index(2))),
                      (Plot('周期内时间 / µs', '电流 / A', (0, 2, 4, 6, 8, 10), (0, 2, 4, 6),
                            ('电感电流', '负载平均电流')),),
                      ('导通状态', '电流峰峰值', '谷值电流', '零电流驻留'), frames)


def qr():
    from power_stage import DEFAULT_PARAMS, compute_qrflyback_op
    capacitances = [25, 50, 75, 100, 150, 200, 300, 400]
    powers = [40, 60, 80, 100, 120]
    frames = []
    for capacitance, power in product(capacitances, powers):
        op = compute_qrflyback_op(dict(DEFAULT_PARAMS, topology='QR-FLYBACK', V_in=300, V_out=60,
                                       N=2, L=800e-6, Coss=capacitance*1e-12, P_out=power, eta_guess=1.))
        on, demag, wait = (op[key]*1e6 for key in ('T_on', 'T_demag', 'T_ring'))
        end, period, pk = on + demag, op['Ts']*1e6, op['I_pk']
        primary = [(0, 0), (on, pk), (on, 0), (period, 0)]
        secondary = [(0, 0), (on, 0), (on, pk), (end, 0), (period, 0)]
        ring = [(wait*i/64, op['V_in'] + op['V_r']*cos(pi*i/64)) for i in range(65)]
        plots = (Marks(lines=((0, primary), (1, secondary)), cursor=end),
                 Marks(lines=((0, ring),), cursor=wait, points=((0, wait, ring[-1][1], '首谷 180 V'),)))
        values = (f'{pk:.3f} A', f'{wait:.3f} µs', f'{period:.2f} µs', f'{op["f_sw"]/1000:.2f} kHz')
        note = (f'一个周期 = 储能 {on:.2f} µs + 退磁 {demag:.2f} µs + 等待 {wait:.3f} µs。'
                f'首谷等待 π√(LₘCₑ)。右图从退磁结束重新计时，理想谷底为 300 − 120 = 180 V。')
        frames.append(Frame(plots, values, note))
    return Experiment((Control('等效漏极电容 Cₑ', [f'{v} pF' for v in capacitances], 3),
                       Control('传输功率', [f'{v} W' for v in powers], 3)),
                      (Plot('开通起算 / µs', '折算至原边的电流 / A', (0, 10, 20, 30), (0, 1, 2, 3, 4),
                            ('Q1 通道', '副边整流折算值')),
                       Plot('退磁结束起算 / µs', '漏源电压 / V', (0, .5, 1, 1.5, 2), (150, 225, 300, 375, 450),
                            ('自由振荡',), reference_y=300)),
                      ('原边峰值电流', '首谷等待', '开关周期', '开关频率'), frames)


def capacitor():
    import numpy as np
    from capacitor_impedance import impedance, parallel_response
    caps = [dict(C=100e-6, ESR=.060, ESL=8e-9), dict(C=1e-6, ESR=.010, ESL=1e-9)]
    sweep = np.geomspace(1e4, 1e7, 241)
    z = np.asarray([impedance(sweep, cap) for cap in caps])
    _, ratios = parallel_response(z)
    static = tuple((j, list(zip(sweep/1000, abs(branch)))) for j, branch in enumerate(ratios))
    steps, currents = list(range(0, len(sweep), 4)), [1, 2, 3]
    frames = []
    for i, current in product(steps, currents):
        amps = abs(ratios[:, i]) * current
        loss = amps**2 * z[:, i].real * 1000
        loss_labels = [f'{p*1000:.2f} µW' if p < 1 else f'{p:.2f} mW' for p in loss]
        dots = tuple((j, sweep[i]/1000, abs(ratios[j, i]), f'C{j+1}　{amps[j]:.3f} A RMS') for j in range(2))
        note = (f'单频损耗 P₁ ≈ ({amps[0]:.3f} A)² × 60 mΩ ≈ {loss_labels[0]}，'
                f'P₂ ≈ ({amps[1]:.3f} A)² × 10 mΩ ≈ {loss_labels[1]}。')
        if max(amps) > 1.01 * current:
            note += '一条支路的有效值超过了总有效值，因为两条支路的交流电流部分相消。'
        else:
            note += '两路交流电流按相位相加。'
        values = (f'{amps[0]:.3f} A', f'{amps[1]:.3f} A', *loss_labels)
        frames.append(Frame((Marks(cursor=sweep[i]/1000, points=dots),), values, note))
    labels = [f'{sweep[i]/1000:.3g} kHz' if sweep[i] < 1e6 else f'{sweep[i]/1e6:.3g} MHz' for i in steps]
    return Experiment((Control('纹波频率', labels, steps.index(80)), Control('总纹波电流（有效值）', [f'{v} A' for v in currents], 0, False)),
                      (Plot('频率 / kHz（对数轴）', '支路电流有效值 / 总电流有效值', (10, 100, 1000, 10000),
                            (0, .4, .8, 1.2, 1.6), ('C1 · 100 µF', 'C2 · 1 µF'), log_x=True, static=static, reference_y=1.,scrub_control=0),),
                      ('C1 纹波有效值', 'C2 纹波有效值', 'C1 ESR 损耗', 'C2 ESR 损耗'), frames)


def bode():
    import control as ct
    import numpy as np
    from docs.derivations.teaching_loop import example_loop
    from loop_tuning import analyze_loop
    from loop_acceptance import phase_margin_passes
    tau, ki = example_loop()
    plant = ct.tf([1], [tau, 1])
    freq = np.geomspace(100., 1e4, 121)
    factors = [.25, .35, .5, .7, .85, 1, 1.2, 1.5, 2, 2.5, 3, 4]
    frames = []
    for factor in factors:
        comp = ct.tf([ki*factor], [1, 0])
        loop = plant * comp
        model = analyze_loop({'f_sw': 100e3}, (plant, comp, loop))
        fc, pm = model['fc'], model['min_pm']
        response = loop(2j*pi*freq)
        gain = list(zip(freq, 20*np.log10(abs(response))))
        phase = list(zip(freq, np.degrees(np.unwrap(np.angle(response)))))
        plots = (Marks(lines=((0, gain),), cursor=fc, points=((0, fc, 0, '0 dB 穿越'),)),
                 Marks(cursor=fc, points=((0, fc, pm-180, f'穿越相位 {pm-180:.1f}°'),)))
        values = (f'{fc/1000:.3f} kHz', f'{pm-180:.1f}°', f'{pm:.1f}°', '达标' if phase_margin_passes(pm) else '未达标')
        frames.append(Frame(plots, values, f'Kᵢ = {ki*factor:.1f} s⁻¹。在 0 dB 穿越处，PM = 180° + ({pm-180:.1f}°) = {pm:.1f}°。提高积分增益会将穿越点移向高频。'))
    axes = (100, 300, 1000, 3000, 10000)
    return Experiment((Control('积分增益 / 例值', [f'{v:g} 倍' for v in factors], factors.index(1)),),
                      (Plot('频率 / Hz（对数轴）', '开环增益 / dB', axes, (-60, -40, -20, 0, 20, 40), ('幅频',), log_x=True, reference_y=0),
                       Plot('频率 / Hz（对数轴）', '开环相位 / °', axes, (-180, -150, -120, -90), ('相频',),
                            log_x=True, static=((0, phase),), reference_y=-135)),
                      ('穿越频率', '穿越相位', '相位裕度', '裕度判定（>45°）'), frames)


CROSS_EXAMPLE = 'docs/examples/cross_regulation_worked_example.json'


def cross_regulation():
    run = json.loads(resource_path(CROSS_EXAMPLE).read_bytes())['result']
    cases = run['cases']
    if not run['complete'] or len(cases) != 16 or any(c['status'] != 'ok' for c in cases):
        raise ValueError('交叉调整率教学图需要教程的 16 个已完成稳态角点。')
    frames = []
    for rail, vin, load in product((1, 2), run['voltages'], ('P_min', 'P_max')):
        info = run['summary'][rail]
        ref = info['V_reference']
        other = 3-rail
        selected = sorted((c for c in cases if c['V_in'] == vin and c['powers'][rail] == info[load]),
                          key=lambda c: (c['powers'][0], c['powers'][other]))
        if len(selected) != 4:
            raise ValueError('固定输入和本路负载后应有四个不同的负载角点。')
        volts = [case['voltages'][rail] for case in selected]
        low, high = min(volts), max(volts)
        span = 100*(high-low)/ref
        dots = tuple((0, j, 100*(value-ref)/ref, f'{case["id"]} · {value:.3f} V') for j, (case, value) in enumerate(zip(selected, volts)))
        values = (f'{low:.3f}–{high:.3f} V', f'{span:.2f}%', f'{info["cross_only_pct"]:.2f}%', f'{info["span_pct"]:.2f}%')
        note = (f'横轴依次给出 OUT1 / OUT{other+1} 的轻重载。本路按 {info[load]:g} W 设定恒阻，'
                f'参考电压 {ref:.6f} V。本组跨度 = ({high:.6f} − {low:.6f}) / {ref:.6f} × 100% = {span:.4f}%。')
        frames.append(Frame((Marks(points=dots, label_points=True),), values, note))
    return Experiment((Control('观察输出', ['OUT2', 'OUT3'], 0, False),
                       Control('输入电压', [f'{v:g} V' for v in run['voltages']], 0, False),
                       Control('本路负载电阻设置', ['轻载', '重载'], 0, False)),
                      (Plot('其余两路的负载组合', '端口电压相对本路参考的偏差 / %', (0, 1, 2, 3), (-5, 0, 5, 10, 15, 20),
                            ('稳态角点',), xlabels=('轻 / 轻', '轻 / 重', '重 / 轻', '重 / 重'), xlim=(-.5, 3.5), reference_y=0),),
                      ('本组端口范围', '当前组跨度', '最大纯交叉调整率', '全包络跨度'), frames)
