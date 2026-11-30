"""Independent startup and switched load-step models for fixed-frequency Buck/Boost."""

import math

import numpy as np
from scipy.integrate import solve_ivp

from capacitor_banks import bank
from capacitor_impedance import bank_uses_curves
from nonisolated import Kernel, effective

_RECTIFIER_ON_RESISTANCE = .001


class _Transient:
    def __init__(self, p, op, ctrl, definition):
        output = bank(p)
        self.caps = np.asarray([x['C'] for x in output])
        self.inverse_esr = np.asarray([1/x['ESR'] for x in output])
        self.gcap = float(np.sum(self.inverse_esr))
        self.cap_end = len(output)+1
        self.T = 1/ctrl['FSW']
        self.buck = p['topology']=='BUCK'
        self.pcm = bool(ctrl['MODE'])
        self.bus = p['V_in']-(p['Vf_din'] if p.get('d_in_enable') else 0.)
        self.vdrop = p['Vf_dout'] if p.get('d_out_enable') else 0.
        self.rout = .001 if p.get('d_out_enable') else 1e-6
        self.rin = .001 if p.get('d_in_enable') else 1e-6
        self.vd, self.rs, self.L = p['Vf_diode'], p['Rs'], p['L']
        self.dcr = op['niso_model']['dcr']
        self.rds = p['Rds_on']
        self.ron = self.rds+self.rs
        self.R = p['V_out']**2/p['P_out']
        self.H, self.Vref, self.kp = ctrl['FB_SCALE'], ctrl['VSET'], ctrl['KP']
        self.kzero = self.kp/(2*math.pi*ctrl['FZ1'])
        self.pole = 2*math.pi*ctrl['FP1']
        type3 = round(ctrl['TYPE'])==3
        self.pole2 = 2*math.pi*ctrl['FP2'] if type3 else 0.
        self.lead_ratio = ctrl['FP2']/ctrl['FZ2'] if type3 else 1.
        self.maximum = ctrl['CMAX']
        self.cs_limit = ctrl['CS_LIM']
        self.cs_tau = ctrl['CS_TAU']
        self.slope = ctrl['SLOPE']
        self.limit_slope = self.slope*ctrl['LIMIT_RAMP']
        self.vm = p['Vm']
        self.hard_stop = ctrl['DMAX']*self.T
        self.blanking = ctrl['TBLANK']
        self.on_min = max(self.blanking,ctrl['TONMIN'])
        # Native clock rises to half scale in 0.5 ns. Both latch transitions
        # take 5 ns, so use 2.5 ns to the gate switch's half-scale definition.
        self.fall_delay = ctrl['TPROP']+2.5e-9
        self.rise_delay = self.fall_delay+.5e-9
        self.startup = bool(definition.get('startup'))
        self.origin = 0. if self.startup else definition['stimulus'][0]['time_s']
        self.edges = [(row['time_s']-self.origin,row['after']-row['before'])
                      for row in definition.get('stimulus', ())]
        self.slew = definition['slew_s']
        self.low = definition['low_fraction']
        self.kernel = None if self.startup else Kernel(dict(p,P_out=p['P_out']*self.low),self.dcr)
        self.soft_start = ctrl['TSS']
        self.enable_time = 1.005e-6 + .999*ctrl['TEN']

    def conductance(self, time):
        fraction = self.low + sum(delta*min(1.,max(0.,(time-edge)/self.slew)) for edge,delta in self.edges)
        return fraction/(self.R+self.rout*fraction)

    def output(self, time, x, phase):
        diode_current = x[0] if phase!=2 and (self.buck or phase==1) else 0.
        gl = self.conductance(time)
        before_load = diode_current+float(self.inverse_esr@x[1:self.cap_end])
        vcap = (before_load+gl*self.vdrop)/(gl+self.gcap)
        if self.vdrop and vcap<self.vdrop:
            return before_load/self.gcap,0.
        current_out = gl*(vcap-self.vdrop)
        return vcap, vcap-self.vdrop-self.rout*current_out

    def power_devices(self, current, vcap, phase):
        """Channel and rectifier branch currents and signed terminal voltages."""
        iq = current if phase==0 else 0.
        diode = max(0.,current) if phase==1 else 0.
        if self.buck:
            source = self.bus-(self.rin+self.rs)*iq
            sw = (source-self.rds*iq if phase==0 else
                  -self.vd-_RECTIFIER_ON_RESISTANCE*diode if phase==1 else vcap)
            cathode, anode = sw,0.
        else:
            source = self.rs*iq
            sw = (source+self.rds*iq if phase==0 else
                  vcap+self.vd+_RECTIFIER_ON_RESISTANCE*diode if phase==1 else self.bus)
            cathode, anode = vcap,sw
        return current,iq,diode,sw-source,cathode-anode

    def command(self,x):
        return self.lead_ratio*x[self.cap_end+1]+(1-self.lead_ratio)*x[self.cap_end+2]

    def error(self, time, vcap):
        ref = self.Vref
        if self.startup:
            ref *= min(1.,max(0.,(time-self.enable_time)/self.soft_start))
        return ref-self.H*vcap

    def rhs(self, time, x, phase):
        vcap, _ = self.output(time,x,phase)
        current = x[0]
        vbus = self.bus-self.rin*current if not self.buck or phase==0 else self.bus
        if phase==2:
            di = 0.
        elif phase==0:
            di = (vbus-(vcap if self.buck else 0.)-(self.ron+self.dcr)*current)/self.L
        else:
            di = ((0. if self.buck else vbus)-self.vd-vcap-(_RECTIFIER_ON_RESISTANCE+self.dcr)*current)/self.L
        error = self.error(time,vcap)
        command = self.command(x)
        holding = (command>=self.maximum and error>0.) or (command<=0. and error<0.)
        integ, lp1, lp2 = x[self.cap_end:self.cap_end+3]
        derivative = np.empty_like(x)
        derivative[0] = di
        derivative[1:self.cap_end] = (vcap-x[1:self.cap_end])*self.inverse_esr/self.caps
        derivative[self.cap_end:self.cap_end+3] = [
            0. if holding or (self.startup and time<self.enable_time) else self.kp*error,
            self.pole*(integ+self.kzero*error-lp1), self.pole2*(lp1-lp2)]
        if self.cs_tau:
            derivative[-1] = ((self.rs*current if phase==0 else 0.)-x[-1])/self.cs_tau
        return derivative

    def initial(self):
        if self.startup:
            # The native DC operating point biases the ideal source before
            # enable. Non-isolated Boost passively conducts via L and D1.
            rload = self.R+self.rout
            ileak = (0. if self.buck else
                     max(0.,self.bus-self.vd-self.vdrop)/(rload+self.dcr+self.rin+_RECTIFIER_ON_RESISTANCE))
            vcap = ileak*rload + (self.vdrop if ileak>0. else 0.)
            lead = self.kzero*self.error(0.,vcap)
            return np.r_[ileak,np.full(self.cap_end-1,vcap),0.,lead,lead,([0.] if self.cs_tau else [])]
        state, duty, _, _ = self.kernel.solve()
        peak = self.kernel.flow(state,0,duty*self.T)[0][0]
        cmd = peak*self.rs+self.slope*duty*self.T if self.pcm else duty*self.vm
        return np.r_[state[0],state[1:]*self.kernel.target,cmd,cmd,cmd,([0.] if self.cs_tau else [])]

    def run(self, definition, cancelled):
        from calculation_scheduler import CalculationCancelled

        time, volt, devices = [], [], []
        initial_hold = min(self.origin,.005)
        first = math.ceil((self.origin-initial_hold)/self.T-1e-8)
        stop = definition['stop_s']-self.origin
        last = math.ceil(definition['stop_s']/self.T-1e-8)
        if last-first>10000:
            raise ValueError('动态观察周期数量超过独立模型的计算范围')
        x = self.initial()
        limited = dcm = 0
        starting = self.output(0.,x,1 if not self.buck and x[0]>0. else 2)[1]

        def interval(a,b,x,phase,events=None):
            if b<=a:
                return a,x,False
            solution = solve_ivp(lambda t,z:self.rhs(t,z,phase),(a,b),x,
                method='Radau',rtol=4e-7,atol=1e-9,max_step=self.T/12,events=events,dense_output=True)
            if not solution.success:
                raise ValueError('Buck/Boost 阶跃周期积分失败')
            actual = float(solution.t[-1])
            # Retain both sides of the physical ESR transition.
            start = max(a,time[-1]+1e-15) if time else a
            samples = np.linspace(start,actual,max(2,math.ceil((actual-start)/self.T*64))) if actual>start else [actual]
            for t,state in zip(samples,solution.sol(samples).T):
                if not time or t>time[-1]:
                    time.append(float(t))
                    vcap,vout = self.output(t,state,phase)
                    volt.append(vout)
                    if self.startup:
                        devices.append(self.power_devices(float(state[0]),vcap,phase))
            return actual,solution.y[:,-1],solution.status==1

        def demagnetized(_t,z):
            return z[0]
        demagnetized.direction=-1
        demagnetized.terminal=True

        def coast(a,b,x):
            forward_bias = not self.buck and self.bus-self.vd>self.output(a,x,2)[0]+1e-9
            if x[0]>0. or forward_bias:
                a,x,gone=interval(a,b,x,1,demagnetized)
                if gone:
                    x[0]=0.
            if a<b:
                _,x,_=interval(a,b,x,2)
            return x

        for k in range(first,last):
            if k%32==0 and cancelled():
                raise CalculationCancelled()
            start = k*self.T-self.origin
            end = min(stop,start+self.T)
            a = start+self.rise_delay
            if self.command(x)<=0. or (self.startup and start<self.enable_time):
                x=coast(start,end,x)
                continue
            x=coast(start,min(end,a),x)
            if a>=end:
                continue

            def condition(t,z):
                age = t-start
                cs = z[-1] if self.cs_tau else z[0]*self.rs
                pwm = cs+self.slope*age if self.pcm else self.vm*age/self.T
                command = np.clip(self.command(z),0.,self.maximum)
                normal = pwm-command if age>=self.on_min-1e-15 else -1.
                protect = cs+self.limit_slope*age-self.cs_limit if age>=self.blanking-1e-15 else -1.
                return max(normal,protect)

            condition.direction=1
            condition.terminal=True
            a,x,hit=interval(a,min(start+self.hard_stop,end),x,0,condition)
            if hit:
                cs=x[-1] if self.cs_tau else x[0]*self.rs
                if cs+self.limit_slope*(a-start)>=self.cs_limit-1e-7:
                    limited+=1
            if a<end:
                a,x,_=interval(a,min(a+self.fall_delay,end),x,0)
            x=coast(a,end,x)
            if x[0]==0.:
                dcm+=1
        return np.asarray(time),np.asarray(volt),limited,dcm,starting,devices


def _match_boundary(case, controller, settings, *, allow_finite_startup=False):
    p = effective(case['p'])
    op = case['result']['op']
    output = bank(p)
    finite = bool(settings['niso_edge_model'])
    if not op.get('niso_model') or settings['include_cap_esl'] or (finite and not allow_finite_startup):
        raise ValueError('独立动态计算适用于固定频率快速闭环 C/ESR 模型')
    if settings.get('short_mode') or bank_uses_curves(output) or any(x['ESR']<=0. for x in output):
        raise ValueError('保护或电容模式超出当前独立动态模型范围')
    if controller['CS_TAU'] and controller['CS_TAU']<5e-9:
        raise ValueError('采样时间常数过小，当前模型未验证该刚性边界')
    if finite:
        from niso_boost_startup_edges import matches
        if not matches(p,settings,controller):
            raise ValueError('有限边沿启动限于定频 Buck/Boost 的参考电压软启动、无额外串联二极管、无 CS 滤波模型')
    return p,op


class _Predicted:
    def __init__(self, time, voltage, devices=None):
        self.time = time
        self.signals = {'v(out1)':voltage}
        if devices:
            names = ('i(l1)','i(xq1:smain)','i(xd_o1:dmain)','q1_vds','d_o1_vr')
            self.signals.update(zip(names,np.asarray(devices).T))

    def trace(self,key):
        return self.signals[key]


def predict(case, controller, definition, settings, *, cancelled=lambda:False, progress=None):
    """Calculate the declared resistive ramp without using any RAW values."""
    from spice_black_box import measure_load_steps

    finite = bool(settings['niso_edge_model'])
    try:
        p,op = _match_boundary(case,controller,settings,allow_finite_startup=finite)
    except ValueError as error:
        return dict(available=False,reason=str(error))
    if definition['load_model']!='恒阻':
        return dict(available=False,reason='独立双向计算适用于恒阻负载')
    offset = definition['stimulus'][0]['time_s']
    if finite:
        if p['topology']!='BOOST':
            return dict(available=False,reason='有限边沿双向阶跃目前覆盖 LM5022 Boost')
        if not controller['TSS']>0. or not controller['VG']>controller['UVLO']:
            return dict(available=False,reason='有限边沿双向阶跃需要可启动的驱动和正的参考软启动时间')
        from niso_boost_startup_edges import FiniteBoostStartup
        circuit = _Transient(p,op,controller,dict(definition,startup=True))
        try:
            time,voltage,limited,dcm,_,_ = FiniteBoostStartup(circuit,p,controller,load_step=True).run(
                definition['stop_s'],cancelled,progress=progress)
        except (ValueError,ArithmeticError) as error:
            return dict(available=False,reason=str(error))
        absolute_time = time
        time = time-offset
        method = 'lm5022-finite-c-esr-clock-load-step'
        model = '恒阻斜坡、固定 PWM 时钟、Coss/Cj 和栅极有限边沿、逐周期限流及断续谐振'
    else:
        circuit = _Transient(p,op,controller,definition)
        time,voltage,limited,dcm,_,_ = circuit.run(definition,cancelled)
        absolute_time = time+offset
        method = 'fixed-frequency-clock-comp-c-esr-switched'
        model = '恒阻斜坡、固定 PWM 时钟、补偿饱和、逐周期采样、导通/续流/断续'
    observed = measure_load_steps(_Predicted(absolute_time,voltage),definition['stimulus'],reference_v=definition['reference_v'],
                            frequency_hz=1/circuit.T,stop_s=definition['stop_s'])
    observed.update(method=method,model=model,current_limit_cycles=limited,dcm_cycles=dcm)
    if observed['available']:
        observed['reason']='独立开关模型完成双向恒阻阶跃'
    if limited and not finite:
        observed.update(available=False,reason='独立动态预测触及逐周期限流，需要单独核对保护范围')
    observed['trace']=dict(time_s=time.tolist(),voltage_V=voltage.tolist(),reference='first_declared_load_ramp_start')
    return observed


def compare(case, controller, definition, settings, raw, *, cancelled=lambda:False, progress=None):
    """Pair physical extrema and full hold waveforms with the declared clock."""
    from spice_accuracy import _cycle_correlation
    from spice_black_box import _chunks

    if not definition.get('complete'):
        return dict(available=False,reason='原生阶跃记录未取得稳定起点或两次完整观察窗')
    design = predict(case,controller,definition,settings,cancelled=cancelled,progress=progress)
    calc = {key:design[key] for key in ('available','reason','method','model','dcm_cycles','current_limit_cycles')
            if key in design}
    if not calc['available']:
        return calc

    origin = definition['stimulus'][0]['time_s']
    trace = design['trace']
    paired = []
    fields = ('before_v','min_v','max_v','final_v','droop_v','overshoot_v','recovery_s')
    for expected,native in zip(design['events'],definition['events']):
        start, span = native['time_s'], native['observed_s']
        axis = np.linspace(start,start+span,4000)
        samples = list(_chunks(raw,native['rail'],'v(sgnd)',start,start+span))
        actual = np.interp(axis,np.concatenate([t for t,_ in samples]),
                            np.concatenate([v for _,v in samples]))
        predicted = np.interp(axis-origin,trace['time_s'],trace['voltage_V'])
        paired.append(dict(rail=native['rail'],before=native['before'],after=native['after'],
                      window_s=span,band_pct=definition['band_pct'],
                      expected={key:expected.get(key) for key in fields},
                      observed={key:native.get(key) for key in fields},
                      correlation=_cycle_correlation(predicted,actual),
                      waveform=dict(time_s=(axis-start).tolist(), design_voltage_V=predicted.tolist(),
                                    simulation_voltage_V=actual.tolist())))
    calc.update(events=paired,scope='防反后端口，按同一负载斜坡起点与观察窗。极值使用原始数值，展示波形统一时间轴。')
    return calc


def predict_startup(case, controller, settings, *, end_s, cancelled=lambda:False,
                    compare_steady=False, capture_current_sense=False):
    """Predict rated constant-resistance startup using the native soft-start setting."""
    p,op = _match_boundary(case,controller,settings,allow_finite_startup=True)
    if controller['SSMODE']!=0. or not controller['TSS']>0.:
        raise ValueError('独立启动计算限于参考电压软启动')
    if not controller['VG']>controller['UVLO']:
        raise ValueError('仿真驱动电源低于启动门限')
    definition = dict(startup=True,stop_s=end_s,low_fraction=1.,slew_s=1.)
    circuit = _Transient(p,op,controller,definition)
    finite = bool(settings['niso_edge_model'])
    bank_samples = None
    sense_samples = None
    if (capture_current_sense and finite and not circuit.buck and
        controller['A_CS']==1. and controller['LIMIT_RAMP']==1.):
        sense_samples = dict(sense_V=[],gate_command=[])
    if compare_steady and finite and not circuit.buck and end_s>201*circuit.T:
        bank_samples = dict(record_from_s=end_s-201*circuit.T,time_s=[],voltage_V=[],switch_V=[],capacitor_A=[])
    if finite:
        from niso_boost_startup_edges import METHOD, FiniteBoostStartup, FiniteBuckStartup
        if circuit.buck:
            model = FiniteBuckStartup
            family = 'peak-current-buck' if circuit.pcm else 'voltage-mode-buck'
            method = family+'-clock-c-esr-coss-cj-startup'
        else:
            model = FiniteBoostStartup
            method = METHOD
        time,voltage,limited,dcm,initial_V,devices = model(circuit,p,controller).run(
            end_s,cancelled,output_bank=bank_samples,current_sense=sense_samples)
        device_scope = '保留 MOS 的 Coss、栅极电容以及整流和体二极管 Cj。'
    else:
        time,voltage,limited,dcm,initial_V,devices = circuit.run(definition,cancelled)
        method = 'fixed-frequency-clock-c-esr-enable-startup'
        device_scope = ''
    if not len(time) or abs(time[-1]-end_s)>1e-12:
        raise ValueError('独立启动波形未取得完整观察窗')
    time[-1] = end_s
    metadata = dict(method=method,
                    initial_state='输出电容放电' if circuit.buck else '输入经 Boost 二极管建立直流预偏置',
                    initial_output_V=float(initial_V),current_limit_cycles=limited,dcm_cycles=dcm,
                    scope='固定直流输入与额定恒阻负载，从仿真零时刻观察。' +
                          ('' if circuit.buck else '初始条件包含开关使能前的无源输入通路。')+device_scope)
    predicted = _Predicted(time,voltage,devices)
    if sense_samples is not None:
        predicted.signals['v(sense)'] = np.asarray(sense_samples['sense_V'])
        predicted.signals['gate_command'] = np.asarray(sense_samples['gate_command'])
    if bank_samples:
        steady = _Predicted(np.asarray(bank_samples['time_s']),np.asarray(bank_samples['voltage_V']))
        steady.signals['v(sw)'] = np.asarray(bank_samples['switch_V'])
        steady.signals.update({f'i(co{i})':trace for i,trace in
            enumerate(np.asarray(bank_samples['capacitor_A']).T,1)})
        predicted.output_bank = steady
        predicted.input_source_resistance_ohm = circuit.rin
    return predicted,metadata


def _startup_device_pair(calculated, native, end_s, frequency, *,
                         ref, peak_label, trend_metric, calculated_signal, native_signal,
                         unit='A', rms_label=None, trend_waveform=False, start_s=0.,
                         primary_stat='maximum'):
    from spice_accuracy import _cycle_correlation
    from spice_analysis import statistics

    first = math.ceil(start_s*frequency-1e-9)
    periodic_edges = np.arange(first,math.floor(end_s*frequency+1e-9)+1)/frequency
    waveform_points = ((first + (np.arange(32*(len(periodic_edges)-1))+.5)/32)/frequency
                       if trend_waveform else None)

    def measure(record,signal):
        index = slice(max(0,np.searchsorted(record.time,start_s,side='left')-1),
                      np.searchsorted(record.time,end_s,side='right')+1)
        time = record.time[index]
        values = signal(record,index)
        result = statistics(time,values,start_s,end_s)
        if trend_metric is None:
            return result,None
        boundaries = np.searchsorted(time,periodic_edges)
        if trend_waveform and len(waveform_points):
            trend = np.interp(waveform_points,time,values)
        elif len(boundaries)>=3 and np.all(np.diff(boundaries)>0):
            trend = np.asarray([np.max(values[a:b]) for a,b in zip(boundaries,boundaries[1:])])
        else:
            trend = None
        return result,trend

    try:
        expected,calc_trend = measure(calculated,calculated_signal)
        observed,actual_trend = measure(native,native_signal)
    except (KeyError,ValueError):
        return []
    if not expected or not observed:
        return []
    trend = (_cycle_correlation(calc_trend,actual_trend)
             if calc_trend is not None and actual_trend is not None else None)
    peak = dict(ref=ref,metric=peak_label,unit=unit,design=expected[primary_stat],simulation=observed[primary_stat])
    if trend is not None:
        peak.update(correlation=trend,trend_metric=ref+' '+trend_metric)
    rows = [peak]
    if rms_label:
        rows.append(dict(ref=ref,metric=rms_label,unit=unit,design=expected['rms'],simulation=observed['rms']))
    return rows


def _startup_inductor(calculated, native, end_s, frequency):
    def current(record,index):
        return record.trace('i(l1)')[index]

    return _startup_device_pair(calculated,native,end_s,frequency,ref='L1',
            peak_label='启动窗电感电流正峰',trend_metric='启动窗电感电流逐周期峰值',
            rms_label='启动窗电感电流 RMS',calculated_signal=current,native_signal=current)


def _startup_semiconductors(calculated,native,end_s,frequency,*,buck,start_s=0.):
    def mos_current(record,index):
        return np.abs(record.trace('i(xq1:smain)')[index])

    def diode_current(record,index):
        return np.maximum(record.trace('i(xd_o1:dmain)')[index],0.)

    def native_vds(record,index):
        source = 'v(qsource)' if buck else 'v(sense)'
        return np.abs(record.trace('v(sw)')[index]-record.trace(source)[index])

    def native_vr(record,index):
        cathode,anode = ('v(rect1)','v(sgnd)') if buck else ('v(cap1)','v(rect1)')
        return record.trace(cathode)[index]-record.trace(anode)[index]

    steady = bool(start_s)
    scope = '稳态' if steady else '启动窗'
    pair = lambda **kwargs:_startup_device_pair(calculated,native,end_s,frequency,start_s=start_s,**kwargs)
    return (pair(ref='Q1',peak_label=scope+' |沟道电流| 峰值',rms_label=scope+'沟道电流 RMS',
                 trend_metric=scope+' |沟道电流| '+('同时钟波形' if steady else '逐周期峰值'),
                 trend_waveform=steady,calculated_signal=mos_current,native_signal=mos_current)
         + pair(ref='Q1',peak_label=scope+' |Vds| 峰值',unit='V',trend_metric=scope+' |Vds| 同时钟波形',trend_waveform=True,
                calculated_signal=lambda raw,i:np.abs(raw.trace('q1_vds')[i]),native_signal=native_vds)
         + pair(ref='D_O1',peak_label=scope+'正向导通电流峰值',rms_label=scope+'正向导通电流 RMS',
                trend_metric=scope+'正向导通电流'+('同时钟波形' if steady else '逐周期峰值'),trend_waveform=steady,
                calculated_signal=diode_current,native_signal=diode_current)
         + pair(ref='D_O1',peak_label=scope+'反向电压峰值',unit='V',trend_metric=scope+'反向电压同时钟波形',trend_waveform=True,
                calculated_signal=lambda raw,i:raw.trace('d_o1_vr')[i],native_signal=native_vr))


def _finite_steady(calculated,native,end_s,frequency):
    from spice_analysis import steady_quality

    samples = getattr(calculated,'output_bank',None)
    if samples is None:
        return None
    start, end = end_s-200/frequency,end_s-10/frequency
    data = dict(start_s=start,end_s=end,clock_cycles=190,waveform_samples_per_cycle=32,
                method='LM5022 同额定启动轨迹的有限边沿稳态窗口')
    if not steady_quality(calculated,frequency,end_s,1)['passed']:
        return dict(data,available=False,reason='独立有限边沿计算未取得稳定额定窗口',devices=[])
    devices = _startup_semiconductors(calculated,native,end,frequency,buck=False,start_s=start)
    matching = {
        '稳态 |沟道电流| 峰值':'|Id| 峰值', '稳态沟道电流 RMS':'沟道电流 RMS',
        '稳态 |Vds| 峰值':'|Vds| 峰值', '稳态正向导通电流峰值':'If 峰值',
        '稳态正向导通电流 RMS':'导通电流 RMS', '稳态反向电压峰值':'反向电压峰值',
    }
    for device in devices:
        device['replaces'] = [f'{device["ref"]} {matching[device["metric"]]}']
    cap_traces = [name for name in samples.signals if name.startswith('i(co')]
    for index, name in enumerate(cap_traces,1):
        native_name = 'i(xc_o1:cmain)' if index==1 else f'i(xc_o1_{index}:cmain)'
        capacitor = _startup_device_pair(samples,native,end,frequency,start_s=start,ref=f'C_O{index}',
            peak_label='稳态纹波 AC RMS',trend_metric='稳态纹波电流同时钟波形',
            trend_waveform=True,primary_stat='ac_rms',
            calculated_signal=lambda raw,i:raw.trace(name)[i],
            native_signal=lambda raw,i:raw.trace(native_name)[i])
        for row in capacitor:
            row['replaces'] = [f'C_O{index} 纹波 AC RMS']
        devices.extend(capacitor)
    voltage = _startup_device_pair(samples,native,end,frequency,start_s=start,ref='OUT1 电容组',
        peak_label='稳态端电压峰值',trend_metric='稳态端电压纹波同时钟波形',unit='V',trend_waveform=True,
        calculated_signal=lambda raw,i:raw.trace('v(out1)')[i],
        native_signal=lambda raw,i:raw.trace('v(cap1)')[i]-raw.trace('v(sgnd)')[i])
    for row in voltage:
        row['replaces'] = [f'C_O{i} 端电压绝对峰值' for i in range(1,len(cap_traces)+1)]
    devices.extend(voltage)
    available = len(devices)==7+len(cap_traces)
    return dict(data,available=available,
                reason='' if available else '有限边沿稳态窗口缺少物理支路探针',devices=devices)


def _finite_input(case,calculated,native,start,end,startup_end,frequency):
    """Compare input current with the exported stiff-source C/ESR network."""
    from niso_boost_startup_edges import _RELATIVE_TOLERANCE, input_rc

    p = case['p']
    capacitors = bank(p,'input')
    source_r = calculated.input_source_resistance_ohm
    data = dict(available=False,source_resistance_ohm=source_r,
                method='固定直流源及防反旁路电阻的逐颗输入 C/ESR 分流',
                scope='等效直流源在使能前已建立。输入源送出电流取 −I(VIN_SOURCE)。')
    if bank_uses_curves(capacitors) or any(part['ESR']<=0. for part in capacitors):
        return dict(data,reason='输入电容分流复核需固定 C/ESR 和正 ESR'),[],[]
    try:
        coil = calculated.trace('i(l1)')
        ripple,isource = input_rc(calculated.time,coil,capacitors,source_r)
    except (ValueError,ArithmeticError,np.linalg.LinAlgError) as error:
        return dict(data,reason=str(error)),[],[]
    bound = source_r*float(np.max(np.abs(isource-coil)))
    data['omitted_bus_feedback_bound_V'] = bound
    if bound>_RELATIVE_TOLERANCE*p['V_in']:
        return dict(data,reason='输入分流对功率级的反作用超过独立积分相对容差'),[],[]

    expected = _Predicted(calculated.time,calculated.trace('v(out1)'))
    expected.signals['i(input_source)'] = isource
    steady, startup = [], []
    for i,trace in enumerate(ripple,1):
        ref = f'C_IN{i}'
        calc_name, observed_name = f'i(ci{i})',f'i(xc_in{i}:cmain)'
        expected.signals[calc_name] = trace
        rows = _startup_device_pair(expected,native,end,frequency,start_s=start,ref=ref,
            peak_label='稳态纹波 AC RMS',trend_metric='稳态纹波电流同时钟波形',
            trend_waveform=True,primary_stat='ac_rms',
            calculated_signal=lambda raw,k:raw.trace(calc_name)[k],
            native_signal=lambda raw,k:raw.trace(observed_name)[k])
        for row in rows:
            row['replaces'] = [ref+' 纹波 AC RMS']
        steady.extend(rows)
    args = dict(ref='输入源',calculated_signal=lambda raw,k:raw.trace('i(input_source)')[k],
                native_signal=lambda raw,k:-raw.trace('i(vin_source)')[k])
    steady.extend(_startup_device_pair(expected,native,end,frequency,start_s=start,**args,
        peak_label='稳态送出电流正峰',rms_label='稳态送出电流 RMS',
        trend_metric='稳态送出电流同时钟波形',trend_waveform=True))
    startup.extend(_startup_device_pair(expected,native,startup_end,frequency,**args,
        peak_label='启动窗送出电流正峰',rms_label='启动窗送出电流 RMS',
        trend_metric='启动窗送出电流逐周期峰值'))
    if len(steady)!=len(capacitors)+2 or len(startup)!=2:
        return dict(data,reason='输入分流复核缺少输入电容或电源的物理探针'),[],[]
    expected.signals['v(input_bank)'] = p['V_in']-source_r*isource
    voltage = _startup_device_pair(expected,native,end,frequency,start_s=start,
        ref='输入电容组',peak_label='稳态端电压绝对峰值',unit='V',trend_metric=None,
        calculated_signal=lambda raw,k:np.abs(raw.trace('v(input_bank)')[k]),
        native_signal=lambda raw,k:np.abs(raw.trace('v(vin_bus)')[k]))
    for row in voltage:
        row['replaces'] = [f'C_IN{i} 端电压绝对峰值' for i in range(1,len(capacitors)+1)]
    steady.extend(voltage)
    steady.extend(_steady_inductor_voltage(calculated,native,p['V_in'],source_r,isource,start,end,frequency))
    for row in steady+startup:
        row.setdefault('replaces',[])
    return dict(data,available=True,reason=''),steady,startup


def _steady_inductor_voltage(calculated,native,vin,source_r,isource,start,end,frequency):
    tail = getattr(calculated,'output_bank',None)
    if tail is None or 'v(sw)' not in tail.signals:
        return []
    bus = vin-source_r*np.interp(tail.time,calculated.time,isource)
    tail.signals['v(l1_terminal)'] = bus-tail.trace('v(sw)')
    signals = dict(calculated_signal=lambda raw,i:raw.trace('v(l1_terminal)')[i],
                   native_signal=lambda raw,i:raw.trace('v(vin_bus)')[i]-raw.trace('v(sw)')[i])
    return (_startup_device_pair(tail,native,end,frequency,start_s=start,ref='L1',unit='V',
                peak_label='稳态端电压正峰',rms_label='稳态端电压 RMS',
                trend_metric='稳态端电压同时钟波形',trend_waveform=True,**signals)
            + _startup_device_pair(tail,native,end,frequency,start_s=start,ref='L1',unit='V',
                peak_label='稳态端电压负峰',trend_metric=None,primary_stat='minimum',**signals))


def _boost_current_sense(case,controller,calculated,native,end_s,steady):
    """Meter the physical sense resistor and the post-blank limit input."""
    if 'gate_command' not in calculated.signals:
        return None,[],[]
    frequency = controller['FSW']
    blank, limit = controller['TBLANK'],controller['CS_LIM']
    metadata = dict(available=False,threshold_V=limit,blanking_s=blank,
                    gate_command_over_fraction=.5,
                    scope='有效限流输入取消隐后且开通命令超过一半的 V(ramp)，每周期只计一次。')
    records, crossings = [], []
    for recorded, is_native in ((calculated,False),(native,True)):
        idx = slice(None,np.searchsorted(recorded.time,end_s,side='right')+1)
        t = recorded.time[idx]
        ages = np.mod(t,1/frequency)
        try:
            sense = recorded.trace('v(sense)')[idx]
            if is_native:
                gate = (recorded.trace('v(gate)')[idx]-sense)/controller['VG']
                ramp = recorded.trace('v(ramp)')[idx]
            else:
                gate = recorded.trace('gate_command')[idx]
                ramp = sense+controller['SLOPE']*ages
        except KeyError:
            return dict(metadata,reason='缺少 CS、驱动命令或比较器输入探针'),[],[]
        active = (ages>=blank)&(gate>.5)
        if not np.any(active&(t<=end_s)):
            return dict(metadata,reason='启动窗未取得消隐后的有效开通命令'),[],[]
        reached = active&(ramp>=limit)&(t<=end_s)
        crossings.append(len(np.unique(np.floor(frequency*t[reached]))))
        sample = _Predicted(t,np.zeros_like(t))
        sample.signals.update({'v(sense)':sense,'limit_input':np.where(active,ramp,0.)})
        records.append(sample)

    meter = lambda key:lambda raw,i:raw.trace(key)[i]
    voltage = meter('v(sense)')
    ramp = meter('limit_input')
    startup = _startup_device_pair(*records,end_s,frequency,ref='CS',unit='V',
        peak_label='启动窗采样端电压正峰',trend_metric=None,calculated_signal=voltage,native_signal=voltage)
    startup.extend(_startup_device_pair(*records,end_s,frequency,ref='CS',unit='V',
        peak_label='启动窗有效限流输入正峰',trend_metric='启动窗有效限流输入同时钟波形',
        trend_waveform=True,calculated_signal=ramp,native_signal=ramp))
    startup.append(dict(ref='CS',metric='启动窗跨限流阈值周期数',unit='周期',
                        design=crossings[0],simulation=crossings[1]))
    observed = records[1]
    sample_stop = np.searchsorted(observed.time,end_s,side='right')
    at = observed.time[np.argmax(observed.trace('limit_input')[:sample_stop])]
    clock = math.floor(at*frequency)
    start = max(float(observed.time[0]),float(records[0].time[0]),(clock-1)/frequency)
    stop = min((clock+2)/frequency,end_s)
    if start<stop:
        shown = np.linspace(start,stop,513)
        metadata['waveform'] = dict(time_s=shown.tolist(),
            design_V=np.interp(shown,records[0].time,records[0].trace('limit_input')).tolist(),
            simulation_V=np.interp(shown,observed.time,observed.trace('limit_input')).tolist())

    rated = []
    if steady and steady['available']:
        start,end = steady['start_s'],steady['end_s']
        rated.extend(_startup_device_pair(*records,end,frequency,start_s=start,ref='CS',unit='V',
            peak_label='稳态采样端电压正峰',trend_metric=None,calculated_signal=voltage,native_signal=voltage))
        resistance = case['p']['Rs']
        current = lambda raw,i:voltage(raw,i)/resistance
        rated.extend(_startup_device_pair(*records,end,frequency,start_s=start,ref='Q1 Rs 支路',
            peak_label='稳态电流正峰',rms_label='稳态电流 RMS',
            trend_metric='稳态电流同时钟波形',trend_waveform=True,
            calculated_signal=current,native_signal=current))
        rated.extend(_startup_device_pair(*records,end,frequency,start_s=start,ref='Q1 Rs 支路',
            peak_label='稳态电流有符号均值',trend_metric=None,primary_stat='mean',
            calculated_signal=current,native_signal=current))
        names = {'稳态采样端电压正峰':'Vcs 峰值','稳态电流正峰':'MOS Q1 电流 峰值',
                 '稳态电流 RMS':'MOS Q1 电流 RMS','稳态电流有符号均值':'MOS Q1 电流 平均值'}
        for row in rated:
            row['replaces'] = []
            row['replaces_power_stage'] = [names[row['metric']]]
    return dict(metadata,available=True,reason=''),startup,rated


def compare_startup(case, controller, settings, native_raw, *, end_s, cancelled=lambda:False,
                    compare_steady=False):
    """Pair output crossing times and waveform on the actual startup timebase."""
    from spice_black_box import pair_startup

    try:
        calculation,metadata = predict_startup(case,controller,settings,end_s=end_s,cancelled=cancelled,
                                               compare_steady=compare_steady,capture_current_sense=True)
        initial_measured = float(native_raw.trace('v(out1)')[0])-float(native_raw.trace('v(sgnd)')[0])
        metadata['initial_observed_V'] = initial_measured
        result = pair_startup(calculation,native_raw,case,end_s=end_s,
                              frequency_hz=controller['FSW'],native_return_node='v(sgnd)')
    except (KeyError,ValueError,RuntimeError,ArithmeticError) as error:
        return dict(available=False,reason=str(error),ports=[])
    for port in result['ports']:
        # Above-threshold prebias is an initial condition with no 10% crossing.
        lower_threshold = .1*case['p']['V_out']
        for view,initial in (('expected',metadata['initial_output_V']),('observed',initial_measured)):
            if initial>=lower_threshold:
                port[view].update(t10_s=None,rise_s=None)
                port['metric_reasons'] = dict(t10_s='初始端口电压已达到 10%',rise_s='初始端口电压已达到 10%')
    if result['available']:
        frequency = controller['FSW']
        result['devices'] = _startup_inductor(calculation,native_raw,end_s,frequency)
        result['devices'].extend(_startup_semiconductors(
            calculation,native_raw,end_s,frequency,buck=case['p']['topology']=='BUCK'))
        steady = _finite_steady(calculation,native_raw,end_s,frequency)
        if steady is not None:
            result['steady_accuracy'] = steady
            if steady['available']:
                boundary,rated,source = _finite_input(case,calculation,native_raw,steady['start_s'],
                                                      steady['end_s'],end_s,frequency)
                steady['input_boundary'] = boundary
                steady['devices'].extend(rated)
                result['devices'].extend(source)
        sense,startup,rated = _boost_current_sense(case,controller,calculation,native_raw,end_s,steady)
        if sense:
            result['current_sense'] = sense
            result['devices'].extend(startup)
            if steady:
                steady['devices'].extend(rated)
    return result | metadata
