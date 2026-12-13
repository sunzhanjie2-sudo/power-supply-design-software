"""Frequency, cycle-boundary and time-domain experiments for the offline control chapters."""
from itertools import product
from math import isclose, pi

from docs.derivations.teaching_loop import example_loop, peak_current_pole
from help_lab_models import Control, Experiment, Frame, Marks, Plot


def type_two():
    import control as ct
    import numpy as np
    from comp_design import type2_network_solve
    from loop_acceptance import phase_margin_passes
    from loop_tuning import analyze_loop
    from plants import make_compensator
    target = 1000.
    freq = np.geomspace(100., 10000., 81)
    zeros = [100,200,300,500,700,1000,1500]
    poles = [2500,4000,8000]
    plant = ct.tf([1], [1/(2*pi*target), 1])**2
    frames = []
    for fz, fp in product(zeros,poles):
        # Normalize at the chosen crossover so the experiment isolates phase lead.
        params = dict(controller_type='type2',KP=1.,fz1=fz,fp1=fp)
        unit_comp = make_compensator(params).get_transfer_function()
        kp = 1./abs((plant*unit_comp)(2j*pi*target))
        comp = make_compensator(dict(params,KP=kp)).get_transfer_function()
        loop = plant*comp
        result = analyze_loop({'f_sw':100e3}, (plant,comp,loop))
        fc, pm = result['fc'],result['min_pm']
        network = type2_network_solve('opamp3',kp,2*pi*fz,2*pi*fp,{'R1':10000.},Vout=12.)
        response = loop(2j*pi*freq)
        magnitude = list(zip(freq,20*np.log10(abs(response))))
        phase = list(zip(freq,np.degrees(np.unwrap(np.angle(response)))))
        plots = (Marks(lines=((0,magnitude),),cursor=fc,points=((0,fc,0,'0 dB 穿越'),)),
                 Marks(lines=((0,phase),),cursor=fc,points=((0,fc,pm-180,'穿越相位'),)))
        verdict = '达标' if phase_margin_passes(pm) else '未达标'
        frames.append(Frame(plots,(f'{fc/1000:.3f} kHz',f'{pm:.1f}° · {verdict}',f'{network["R2"]/1000:.2f} kΩ',
                                   f'{network["C1"]*1e9:.2f} / {network["C2"]*1e9:.2f} nF'),
                            f'补偿零点贡献正相位，有限极点贡献负相位。此例对象在 1 kHz 为 −90°，积分器也为 −90°，'
                            f'故 PM = arctan(1000/{fz}) − arctan(1000/{fp}) = {pm:.1f}°。固定穿越时 Kₚ 调为 {kp:.1f} s⁻¹。'))
    axes = (100,300,1000,3000,10000)
    return Experiment((Control('补偿零点 fz',[f'{f} Hz' for f in zeros],2),
                       Control('有限极点 fp',[f'{f/1000:g} kHz' for f in poles],1,False)),
                      (Plot('频率 / Hz（对数轴）','开环增益 / dB',axes,(-80,-60,-40,-20,0,20,40),('补偿后开环',),log_x=True,reference_y=0),
                       Plot('频率 / Hz（对数轴）','开环相位 / °',axes,(-270,-225,-180,-135,-90,-45,0),('补偿后开环',),log_x=True,reference_y=-135)),
                      ('固定的穿越频率','相位裕度（>45°）','R₂','C₁ / C₂'),frames)


def optocoupler():
    import numpy as np
    from comp_design import tl431_nf_eval
    externals = [0,100,330,680,900,1500,2200]
    pullups = [4.7,10.,22.]
    freq = np.geomspace(.1,1000.,81)  # kHz
    frames = []
    for external, pull in product(externals,pullups):
        rp = pull*1000
        # C₂ is in parallel with the collector capacitance in the physical TL431 network.
        parts = tl431_nf_eval(1.,rp,100e-12,2000.,51000.,5000.,0.,33e-9,external*1e-12,0.)
        pole = parts['wp1']/(2*pi*1000)
        transfer = 1./(1+1j*freq/pole)
        at_ten = 1./(1+10j/pole)
        db, phase = 20*np.log10(abs(at_ten)),np.angle(at_ten,deg=True)
        plots = (Marks(lines=((0,list(zip(freq,20*np.log10(abs(transfer))))),),cursor=pole,
                       points=((0,pole,-10*np.log10(2),'集电极极点'),)),
                 Marks(lines=((0,list(zip(freq,np.angle(transfer,deg=True)))),),cursor=pole,
                       points=((0,pole,-45,'极点处 −45°'),)))
        frames.append(Frame(plots,(f'{100+external} pF', f'{pole:.2f} kHz',f'{db:.2f} dB',f'{phase:.1f}°'),
                            f'上拉电阻 {pull:g} kΩ 与总电容 {100+external} pF 形成极点。'
                            f'fₚ = 1/[2πR上拉(C₂+C光耦)] = {pole:.2f} kHz。绿线标在极点，幅值相对直流下降 3.01 dB，相位滞后 45°。'))
    axes = (.1,1,10,100,1000)
    return Experiment((Control('集电极外接电容 C₂',[f'{v} pF' for v in externals],4),
                       Control('上拉电阻',[f'{v:g} kΩ' for v in pullups],1,False)),
                      (Plot('频率 / kHz（对数轴）','跨阻幅值相对直流 / dB',axes,(-60,-45,-30,-15,0),('集电极单极点',),log_x=True),
                       Plot('频率 / kHz（对数轴）','集电极附加相位 / °',axes,(-90,-60,-30,0),('相对低频的相移',),log_x=True)),
                      ('总电容','集电极极点','10 kHz 幅值','10 kHz 附加相位'), frames)


def current_ramp():
    ramps = [0,.25,.5,.75,1,1.5,2,2.5,3]
    down_slopes = [.5,1.,1.5,2.]
    period, up, perturbation = 3.,1.,.010  # µs, A/µs, A
    frames = []
    for ramp, down in product(ramps,down_slopes):
        pole = peak_current_pole(up,down,ramp)
        nominal_ton = period*down/(up+down)
        early = perturbation/(up+ramp)
        corrected = 1000*pole*perturbation
        edge = [(0,10.),(nominal_ton-early,10.),(nominal_ton,corrected),(period,corrected)]
        samples = [(n,10.*pole**n) for n in range(5)]
        stems = tuple((0,[(n,0.),(n,value)]) for n,value in samples)
        marks = tuple((0,n,value,f'第 {n} 周期 {value:+.2f} mA') for n,value in samples)
        if isclose(abs(pole),1.):
            stability = '临界等幅'
        elif abs(pole)>1.:
            stability = '扰动放大'
        elif pole == 0:
            stability = '一周期抵消'
        else:
            stability = '扰动衰减'
        plots = (Marks(lines=((0,edge),),cursor=nominal_ton),
                 Marks(lines=stems,points=marks))
        frames.append(Frame(plots,(f'{100*nominal_ton/period:.1f}%',f'{pole:+.3f}',f'{corrected:+.2f} mA',stability),
                            f'首个关断交点提前 {early*1000:.2f} ns。周期倍率 λ = (mₐ − m₂)/(m₁ + mₐ) = {pole:+.3f}。'
                            f'第 4 个周期边界的误差为 10 mA × λ⁴ = {samples[-1][1]:.2f} mA。|λ| < 1 时逐周期收敛。'))
    return Experiment((Control('人工补偿斜坡 mₐ',[f'{v:g} A/µs' for v in ramps],0),
                       Control('续流下降斜率幅值 m₂',[f'{v:g} A/µs' for v in down_slopes],3,False)),
                      (Plot('首周期内时间 / µs','相对标称轨迹的电流误差 / mA',(0,1,2,3),(-20,-10,0,10,20),('瞬时误差',),reference_y=0),
                       Plot('周期边界序号 k','谷值电流误差 / mA',(0,1,2,3,4),(-160,-80,0,80,160),('离散采样',),reference_y=0)),
                      ('标称占空比','周期倍率 λ','下周期初误差','局部内环判定'),frames)


def boost_inverse():
    import control as ct
    import numpy as np
    from scipy import signal
    from plants import BoostConverter
    inductors, loads = [50,75,100,150,200], [6,9,12,18,24]
    t = np.linspace(0,.0026,5201)
    frames = []
    for inductance, load in product(inductors, loads):
        plant = BoostConverter(12.,24.,24.**2/load,100e3,inductance*1e-6,100e-6,1.,Rc=0.)
        gd = plant.get_voltage_mode_transfer_function()
        rhp = float(ct.zeros(gd)[0].real)/(2*pi)
        _, response = signal.step((gd.num[0][0],gd.den[0][0]),T=t)
        mv = response*.01*1000
        trough = int(np.argmin(mv))
        trough_us = t[trough]*1e6
        # Preserve turning points when drawing the overview and use the same samples for the zoomed edge.
        extrema = np.where(np.diff(np.sign(np.diff(mv)))!=0)[0]+1
        kept = np.unique(np.r_[np.arange(0,len(t),32),extrema,len(t)-1])
        overview = list(zip(t[kept]*1000,mv[kept]))
        first = np.flatnonzero(t <= 150.01e-6)
        zoom = list(zip(t[first]*1e6,mv[first]))
        steady = .01*float(ct.dcgain(gd))*1000
        mark = ((0,trough_us,mv[trough],'初始下陷的最低点'),)
        plots = (Marks(lines=((0,overview),(1,[(0,steady),(2.6,steady)]))),
                 Marks(lines=((0,zoom),),points=mark))
        frames.append(Frame(plots,(f'{rhp/1000:.3f} kHz',f'{mv[trough]:.2f} mV',f'{trough_us:.1f} µs',f'{steady:+.0f} mV'),
                            f'右半平面零点 fᵣ = R(1−D)²/(2πL) = {rhp/1000:.3f} kHz。增加导通时间后，'
                            f'整流供能时间先缩短，输出先下降；电感电流随后增加，最终输出提高 {steady:.0f} mV（小信号值）。'))
    return Experiment((Control('储能电感 L',[f'{v} µH' for v in inductors],2),
                       Control('负载电阻 R',[f'{v} Ω' for v in loads],2,False)),
                      (Plot('占空比跳变后的时间 / ms','输出电压变化全程 / mV',(0,.5,1,1.5,2,2.6),(-100,0,250,500,750,1000),
                            ('小信号响应','稳态增量')),
                       Plot('同一轨迹起始段 / µs','占空比增加后的初始反向响应 / mV',(0,50,100,150),(-60,0,60,120,180,240),('初始段',),reference_y=0)),
                      ('右半平面零点','先向下的偏差','最低点时刻','最终增量'),frames)


def load_step():
    import control as ct
    import numpy as np
    from loop_load_step import feedback_load_step
    gains, edge_mohms = [.5,.75,1.,1.5,2.,2.5,3.], [0,10,20,40,60]
    tau, ki = example_loop()
    low_frequency_ohms = .100
    p = dict(V_out=12.,P_out=24.,f_sw=100e3)
    t_ms = np.linspace(0,1.25,151)
    frames = []
    for factor, milliohms in product(gains,edge_mohms):
        edge = milliohms*1e-3
        pu = ct.tf([1.], [tau,1.])
        # Same first-order state for command and drawn load, y = x - Re * iload.
        pu._load_plant = ct.ss([[-1/tau]],[[1/tau,-(low_frequency_ohms-edge)/tau]],[[1.]],[[0.,-edge]])
        comp = ct.tf([ki*factor],[1.,0.])
        response = feedback_load_step(p,(pu,comp,pu*comp),p)
        if not response['available']:
            raise ValueError(response['reason'])
        raw_t = response['time_s'][2:]*1e3
        low, high = response['current_low_A'], response['current_high_A']
        waveforms = []
        for series, name in enumerate(('rise','fall')):
            raw_v = response[f'{name}_delta_V'][2:]*1000
            extrema = np.flatnonzero(np.diff(np.sign(np.diff(raw_v))))+1
            visible = np.unique(np.r_[t_ms, raw_t[extrema][raw_t[extrema]<t_ms[-1]]])
            waveforms.append((series,[(-.10,0.),(0.,0.),*zip(visible,np.interp(visible,raw_t,raw_v))]))
        rise, fall = response['rise'],response['fall']
        bottom = int(np.argmin(response['rise_delta_V'][2:]))
        plots = (Marks(lines=((0,[(-.1,low),(0,low),(0,high),(1.25,high)]),
                              (1,[(-.1,high),(0,high),(0,low),(1.25,low)])),cursor=0),
                 Marks(lines=tuple(waveforms),cursor=0,points=((0,raw_t[bottom],-rise['droop_V']*1000,'加载时最低点'),)))
        band = rise['settling_band_V']*1000
        settling = rise['settling_s']*1e6
        frames.append(Frame(plots,(f'−{rise["droop_V"]*1000:.1f} mV',f'+{fall["overshoot_V"]*1000:.1f} mV',
                                   f'{abs(response["rise_delta_V"][2])*1000:.1f} mV',f'{settling:.0f} µs'),
                            f'加载与卸载的电流增量为 ±{high-low:.1f} A，边沿跳变量的大小为 {high-low:.1f} A × {milliohms} mΩ。'
                            f'随后按同一闭环恢复；本工况加载后最后一次进入并保持在 ±{band:.1f} mV 恢复带的时刻为 {settling:.0f} µs。'))
    axes = (0,.25,.5,.75,1.,1.25)
    return Experiment((Control('积分增益 / 例值',[f'{v:g} 倍' for v in gains],2),
                       Control('高频边沿输出阻抗 Rₑ',[f'{v} mΩ' for v in edge_mohms],2,False)),
                      (Plot('距跳变时刻 / ms','抽取的负载电流 / A',axes,(0,.5,1,1.5,2),('10% → 90%','90% → 10%'),xlim=(-.1,1.25)),
                       Plot('距跳变时刻 / ms','反馈路相对 12 V 的偏差 / mV',axes,(-160,-80,0,80,160),('加载','卸载'),xlim=(-.1,1.25),reference_y=0)),
                      ('加载最大下冲','卸载最大上冲','边沿瞬时偏差','加载恢复时间'),frames)

def psr_loop_response():
    """Inspect the same sampled plant, network and open loop as the worked example."""
    import numpy as np
    from docs.psr_small_signal_lesson import worked_case
    models, result = worked_case()
    fc = result['fc']
    freq = np.unique(np.r_[np.geomspace(100., 10000., 101), fc])
    gains, phases = [], []
    for sys in models:  # COMP → FB, error amplifier, total loop
        value = sys(2j*pi*freq, squeeze=False)[0,0]
        gains.append(20*np.log10(abs(value)))
        phases.append(np.degrees(np.unwrap(np.angle(value))))
    initial = int(np.argmin(abs(freq-1000)))
    labels, frames = [], []
    ticks = (100,300,1000,3000,10000)
    def chart(title, data, limits, threshold):
        return Plot('扰动频率 / Hz（对数轴）', title, ticks, limits, ('开环 T','COMP → FB'),
                    static=((0,list(zip(freq,data[2]))), (1,list(zip(freq,data[0])))),
                    log_x=True, reference_y=threshold, scrub_control=0)
    for i, hz in enumerate(freq):
        crossing = hz == fc
        labels.append(f'{hz:.1f} Hz' + (' · 交越' if crossing else ''))
        marks = tuple(Marks(cursor=hz,points=((0,hz,rows[2][i],'开环 T'),(1,hz,rows[0][i],'COMP → FB')))
                      for rows in (gains,phases))
        magnitude = gains[2][i]
        if crossing:
            note = f'交越处的相位为 {phases[2][i]:.2f}°，所以相位裕度为 180° + ({phases[2][i]:.2f}°) = {result["min_pm"]:.2f}°。'
        else:
            note = f'此处开环增益{"高于" if magnitude > 0 else "低于"} 0 dB。向{"右" if hz < fc else "左"}移到 {fc:.1f} Hz，再读相位裕度。'
        note += (f'反馈相位 {phases[0][i]:.2f}° 加上补偿器相位 {phases[1][i]:.2f}°，'
                 f'得到开环相位 {phases[2][i]:.2f}°。反馈分压已包含在被控对象中。')
        values = tuple(f'{round(v,2) + 0.:.2f} {unit}' for group, unit in ((gains,'dB'),(phases,'°'))
                       for v in (group[0][i], group[1][i], group[2][i]))
        frames.append(Frame(marks, values, note))
    return Experiment((Control('读数频率', labels, initial),),
                      (chart('增益 / dB', gains, (-40,-20,0,20,40), 0.),
                       chart('相位 / °', phases, (-180,-135,-90,-45,0), -135.)),
                      ('被控对象增益','补偿器增益','开环增益','被控对象相位','补偿器相位','开环相位'),frames)
