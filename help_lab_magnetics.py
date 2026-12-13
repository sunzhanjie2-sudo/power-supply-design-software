"""Transformer experiments in the HTML reading edition. Calculations use SI units."""
from itertools import product

from help_lab_models import Control, Experiment, Frame, Marks, Plot


def air_gap():
    import numpy as np
    from transformer_gap import MATERIAL_PERMEABILITY, inductance_from_gap
    core = {'Ae': 120e-6, 'Ve': 9000e-9}
    le = core['Ve'] / core['Ae']
    turns = 60
    gaps_mm = [.30, .45, .55, .617, .647, .677, .80, 1., 1.294, 1.4]
    material = MATERIAL_PERMEABILITY['DMR44']
    mu = material['mu_r']
    tol = material['tolerance']
    permeabilities = [mu*(1-tol), mu, mu*(1+tol)]
    sweep = np.linspace(.3, 1.4, 57)
    curves = {u: [(g, inductance_from_gap(core, turns, u, g*1e-3)*1e6) for g in sweep]
              for u in permeabilities}
    frames = []
    for gap, u in product(gaps_mm, permeabilities):
        inductance = inductance_from_gap(core, turns, u, gap*1e-3)
        effective_length = gap + le/u*1e3
        gap_share = gap/effective_length
        reading = f'{inductance*1e6:.1f} µH'
        graph = Marks(lines=((0, curves[u]),), cursor=gap, points=((0, gap, inductance*1e6, reading),))
        values = (reading, f'{inductance/turns**2*1e9:.1f} nH/匝²', f'{le*1e3/effective_length:.1f}', f'{100*gap_share:.1f}%')
        note = (f'铁氧体磁阻等效为 {le/u*1e3:.5f} mm 空气。Lₘ = μ₀AₑNₚ² / (g + ℓₑ/μᵣ)，'
                f'分母为 {effective_length:.5f} mm。气隙承担 {100*gap_share:.1f}% 的总磁动势。')
        frames.append(Frame((graph,), values, note))
    return Experiment((Control('总等效气隙 g', [f'{v:g} mm' for v in gaps_mm], 4),
                       Control('材料相对磁导率 μᵣ', [f'{v:.0f}' for v in permeabilities], 1, False)),
                      (Plot('总等效气隙 / mm', '励磁电感 / µH', (.3,.5,.8,1.1,1.4), (0,400,800,1200,1600,2000),
                            ('固定匝数的感量',), reference_y=800, scrub_control=0),),
                      ('励磁电感 Lₘ','每匝平方感量 Aₗ','有效磁导率 μₑ','气隙磁动势占比'), frames)


def flux_swing():
    import numpy as np
    from magnetics import flyback_flux_waveform
    valleys = [0, .4, .8, 1., 1.2, 1.6]
    voltages = [120, 180, 240, 300]
    inductance, turns, area = 800e-6, 60, 120e-6
    frames = []
    for current, vin in product(valleys, voltages):
        op = dict(V_in=vin, D=.4, Dp=.6, Ts=10e-6)
        _, swing = flyback_flux_waveform(op, turns, area, n_cycles=1, n_pts=100)
        low = inductance*current/(turns*area)*1e3
        delta = float(np.ptp(swing))*1e3
        high = low + delta
        reset = -vin * op['D']/op['Dp']
        voltage = [(0, vin),(4, vin),(4, reset),(10, reset)]
        flux = [(0, low),(4, high),(10, low)]
        frames.append(Frame((Marks(lines=((0, voltage),)), Marks(lines=((0, flux),), points=((0,4,high,'正向峰值'),))),
                            (f'{low:.1f} mT', f'{delta:.1f} mT', f'{high:.1f} mT', f'{240-high:+.1f} mT'),
                            f'充磁与复位伏秒分别为 +{4*vin:g}、−{4*vin:g} V·µs。磁密谷值 LₘI谷/(NₚAₑ) = {low:.1f} mT，'
                            f'加上伏秒积分给出的 {delta:.1f} mT 后得到峰值。相对 240 mT 设计上限，余量为 {240-high:+.1f} mT。'))
    return Experiment((Control('周期起点励磁电流', [f'{v:g} A' for v in valleys], 2),
                       Control('充磁电压', [f'{v} V' for v in voltages], 2)),
                      (Plot('周期内时间 / µs','原边励磁电压 / V',(0,2,4,6,8,10),(-200,-100,0,100,200,300),('充磁与复位',),reference_y=0),
                       Plot('周期内时间 / µs','磁通密度 B / mT',(0,2,4,6,8,10),(0,80,160,240,320,400),('含直流偏置的磁密',),reference_y=240)),
                      ('磁密谷值','磁密摆幅 ΔB','磁密峰值','距设计上限'), frames)


def winding_window():
    from winding_layout import assess_winding_window, iter_bundle_records
    # Full insulated diameters describe this teaching fixture. Each physical section
    # retains its turns when the stack is interleaved.
    wires = [dict(id='P',name='原边',turns=54,strands=20,bare_diameter=.10e-3),
             dict(id='S',name='主副边',turns=28,strands=50,bare_diameter=.10e-3),
             dict(id='A',name='辅助',turns=8,strands=1,bare_diameter=.35e-3)]
    wire_options = {'P': dict(outer_diameter=.113e-3, bundle_diameter=.60e-3, flatten_ratio=1.),
                    'S': dict(outer_diameter=.113e-3, bundle_diameter=1.16e-3, flatten_ratio=1.),
                    'A': dict(outer_diameter=.40e-3)}
    stacks = [('P','P','P','S','S','A'), ('P','S','S','A','P','P')]
    turns = {'P':18, 'S':14, 'A':8}
    tapes = [.1,.15,.2,.25,.3,.4,.5]
    frames = []
    for stack, tape in product(stacks, tapes):
        plan = [dict(winding_id=w, turns=turns[w]) for w in stack]
        config = dict(window_width=.020, window_height=.0058, margin_x=.4e-3, margin_y=.2e-3,
                      wire_gap=.05e-3, layer_insulation=.06e-3, interwinding_insulation=tape*1e-3,
                      overrides=wire_options, layer_plan=plan)
        layout = assess_winding_window(wires, config)
        bundles = []
        for series, row in enumerate(layout['windings']):
            for b in iter_bundle_records(row, layout['config']):
                x, y, w, h = (b[k]*1000 for k in ('x','y','width','height'))
                bundles.append((series, x+w/2, y+h/2, w, h))
        interfaces = sum(layer['insulation_kind']=='interwinding' for layer in layout['physical_layers'])
        height, allowance = layout['required_height']*1000, layout['height_margin']*1000
        values = (f'{interfaces} 处', f'{height:.2f} mm', f'{allowance:+.2f} mm', '可放入' if layout['fits'] else '超出窗口')
        note = (f'层序为 {" → ".join(stack)}。{interfaces} 处异绕组界面各垫 {tape:.2f} mm，'
                f'同绕组相邻层各垫 0.06 mm。上下各留 0.20 mm 后，窗口余量 = 5.80 − {height:.2f} = {allowance:+.2f} mm。')
        required = ((4, [(0, height), (20, height)]),)
        frames.append(Frame((Marks(lines=required, bundles=tuple(bundles)),), values, note))
    outline = [(0,0),(20,0),(20,5.8),(0,5.8),(0,0)]
    return Experiment((Control('六层绕组次序',['连续排层','交错排层'],1,False),
                       Control('异绕组间胶带厚度',[f'{v:g} mm' for v in tapes],2)),
                      (Plot('窗口轴向位置 / mm','绕组截面 · 径向高度 / mm',(0,5,10,15,20),(0,1,2,3,4,5,6,7),
                            ('原边 P','主副边 S','辅助 A','窗口边界','所需叠高（含留边）'),static=((3,outline),), equal_units=True),),
                      ('异绕组界面','含留边的总叠厚','径向余量','几何判定'), frames)


def shorted_windings():
    import numpy as np
    from winding_coupling import shorted_port_response
    # From the three unit-current field solutions in chapter 15, expressed in µH.
    example = np.array([[100.,48.,28.],[48.,25.,14.],[28.,14.,9.]])
    factors = [.85,.90,.95,.98,1.]
    connections = [[], [1], [2], [1,2]]
    frames = []
    for shorted, factor in product(connections, factors):
        matrix = factor*example + (1-factor)*np.diag(np.diag(example))
        measured, induced = shorted_port_response(matrix, 0, shorted)
        moments = [(0.,0.),(1.,measured)]
        currents = tuple((i, [(0.,0.),(1.,float(induced[i+1]))]) for i in range(2))
        correction = 100.-measured
        note = (f'取原边电流增量 +1 A，主副边与辅助绕组分别为 {induced[1]:+.3f} A、{induced[2]:+.3f} A。'
                f'原边磁链增量 = 100 + {matrix[0,1]:g} × ({induced[1]:.3f}) + {matrix[0,2]:g} × ({induced[2]:.3f})'
                f' ≈ {measured:.3f} µWb·匝。曲线斜率就是原边增量电感。')
        frames.append(Frame((Marks(lines=((0,moments),),points=((0,1,measured,'当前接法'),)), Marks(lines=currents)),
                            (f'{measured:.3f} µH',f'{induced[1]:+.3f} A',f'{induced[2]:+.3f} A',f'{correction:.3f} µH'), note))
    x = (0,.25,.5,.75,1)
    return Experiment((Control('副边接法',['两路开路','仅短接 S','仅短接 A','S、A 各自短接'],3,False),
                       Control('互感保留比例（自感固定）',[f'{100*v:g}%' for v in factors],4)),
                      (Plot('原边电流增量 / A','原边磁链增量 / µWb·匝',x,(0,25,50,75,100),('当前接法','两路开路'),
                            static=((1,[(0,0),(1,100)]),)),
                       Plot('原边电流增量 / A','副边电流增量 / A',x,(-4,-3,-2,-1,0),('主副边 S','辅助 A'))),
                      ('原边读数','S 电流 / 1 A 原边','A 电流 / 1 A 原边','比开路减小'), frames)


def coupling_cross():
    from docs.examples.coupling_cross_data import group_span, load_group, read_example
    book = read_example()
    variants, ref = book['variants'], book['Vref2']
    base = next(v for v in variants if v['k12'] == book['baseline_k'])
    voltages, powers = (20, 30), (.05, .5)
    curves = {vin: tuple((j, [(v['k12'], group_span(load_group(v, vin, p), ref))
                              for v in variants]) for j, p in enumerate(powers)) for vin in voltages}
    ranges = (((0,20,40,60,80), (0,.25,.5,.75,1)), ((0,150,300,450,600), (0,.75,1.5,2.25,3)))
    frames = []
    for v, vin, level in product(variants, voltages, range(2)):
        p = powers[level]
        resistance = ref**2 / p
        cases, baseline = (load_group(w, vin, p) for w in (v,base))
        span = group_span(cases, ref)
        volts = [c['voltages'][1] for c in cases]
        trend = Marks(lines=curves[vin], cursor=v['k12'],
                      points=((level, v['k12'], span, f'当前组 · {span:.2f}%'),))
        for idx, (case, other) in enumerate(zip(cases, baseline, strict=True)):
            key = case['id']
            wave = v['waves'][key]
            traces = []
            xs, ys = ranges[level]
            for series, solution in enumerate((v,base)):
                points = solution['waves'][key]['trace']
                if points[-1][0] > xs[-1] or max(i for _,i in points) > ys[-1]:
                    raise ValueError(f'{key} 波形超出显示量程')
                traces.append((series, [(0.,0.), *points, (xs[-1],0.)]))
            dots = tuple((series, j, c['voltages'][1], f"{c['id']} · {c['voltages'][1]:.4f} V")
                         for series, group in ((1, baseline), (0, cases)) for j,c in enumerate(group))
            trace = wave['trace']
            peak = max(i for _, i in trace)
            width = trace[-1][0]-trace[0][0]
            charge, fixed = case['charge2_nC'], wave['fixed_net_nC']
            delta = case['voltages'][1] - other['voltages'][1]
            note = (f"{key} · 输入 {vin} V，OUT2 为 {resistance:.2f} Ω。"
                    f"端口电压 = {resistance:.2f} Ω × {charge:.3f} nC / {book['Ts_s']*1e6:.3f} µs。"
                    f"本组最低 {min(volts):.4f} V，最高 {max(volts):.4f} V，差值除以 {ref:.4f} V 得纯交叉跨度。"
                    f"固定基准的占空比、电容电压和初始电流，只改变互感，首周期净电荷为 "
                    f"{0. if abs(fixed)<.0005 else fixed:+.3f} nC。正值充电，负值放电，重新稳态后净电荷回到零。")
            frames.append(Frame((Marks(lines=tuple(traces), ticks=ranges[level]), Marks(points=dots, cursor=idx),trend),
                                (f"{v['short2_by1_nH']:.2f} nH", f'{charge:.3f} nC', f"{volts[idx]:.4f} V",
                                 f'{span:.2f}%', f'{peak:.3f} A', f'{width:.2f} ns',
                                 f'{delta*1e3:+.1f} mV', f"{v['cross2_pct']:.2f}%"), note))
    choices = [f"{c['powers'][0]:g} W / {c['powers'][2]:g} W" for c in load_group(base, 20, .05)]
    legend = ('所选耦合', '基准 k₁₂ = 0.995')
    return Experiment((Control('S1 与 S2 的耦合系数 k₁₂', [f"{v['k12']:.5f}" for v in variants], 0),
                       Control('输入电压',[f'{v} V' for v in voltages],0,False),
                       Control('OUT2 定阻负载',[f'{ref**2/p:.2f} Ω · {p:g} W 设定' for p in powers],0,False),
                       Control('OUT1 / OUT3 负载设定',choices,2,False)),
                      (Plot('从 MOS 关断起 / ns','OUT2 整流电流 / A',*ranges[0],legend),
                       Plot('OUT1 / OUT3 负载','OUT2 防反后端口 / V',(0,1,2,3),(11,12,13,14,15),legend,
                            xlabels=('轻 / 轻','轻 / 重','重 / 轻','重 / 重'), xlim=(-.25,3.25),reference_y=ref),
                       Plot('S1 与 S2 的耦合系数 k₁₂','本输入下的纯交叉跨度 / %',(.992,.994,.996,.998),
                            (0,5,10,15,20),('OUT2 轻载','OUT2 重载'),scrub_control=0)),
                      ('从 S2 测，仅短 S1','每周期供电电荷','OUT2 端口电压','本组纯交叉跨度',
                       '整流峰值','脉冲首末间隔','端口较基准变化','四组最大交叉跨度'),frames)


def core_heating():
    import numpy as np
    from magnetics import core_loss_nse, transformer_temperature
    frequencies = [50,75,100,125,150,175,200]
    swings = [80,100,120,140,160,200,240]
    resistances = [12,20,30]
    copper_w = 1.20
    sweep = np.linspace(50,200,31)

    def loss(freq_khz, db_mt):
        return core_loss_nse(27.49,1.456,2.246,freq_khz*1e3,db_mt*1e-3,.4,.6,9000e-9)

    frames = []
    for f, db, thermal in product(frequencies, swings, resistances):
        def rise(watts):
            return transformer_temperature(copper_w+watts, {'Rth_transformer':thermal})['dT']
        watts = loss(f,db)
        dt = rise(watts)
        line = [(v, rise(loss(v,db))) for v in sweep]
        graph = Marks(lines=((0,line),(1,[(50,rise(0)),(200,rise(0))])),cursor=f,
                      points=((0,f,dt,'当前整体温升'),))
        frames.append(Frame((graph,), (f'{watts:.3f} W',f'{copper_w+watts:.3f} W',f'{dt:.1f} K',f'{25+dt:.1f} °C'),
                            f'NSE 采用 ΔB/2 = {db/2:g} mT 及两段斜率计算磁芯损耗。'
                            f'整体温升 = ({watts:.3f} + 1.20) W × {thermal} K/W = {dt:.1f} K。'
                            f'相对教学温升目标 40 K，余量为 {40-dt:+.1f} K。'))
    return Experiment((Control('开关频率',[f'{v} kHz' for v in frequencies],2),
                       Control('峰峰磁密摆幅 ΔB',[f'{v} mT' for v in swings],2),
                       Control('整体热阻',[f'{v} K/W' for v in resistances],1,False)),
                      (Plot('频率 / kHz（保持 ΔB）','变压器稳态温升 / K',(50,75,100,125,150,175,200),(0,40,80,120,160,200),
                            ('磁芯与绕组共同贡献','仅固定铜损的贡献'),reference_y=40,scrub_control=0),),
                      ('磁芯损耗','总损耗','整体温升','整体估算温度'), frames)
