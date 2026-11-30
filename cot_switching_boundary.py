"""Independent hybrid transient of the legacy COT controller and C+ESR power stage."""

from dataclasses import dataclass

import numpy as np
from scipy.integrate import solve_ivp

from capacitor_banks import bank
from capacitor_impedance import bank_uses_curves
from cot_advanced_spice import configuration, enabled
from cot_loop import controller_gains


MODEL_VERSION = 'COT cadence PI · 独立开关时域 1.0'


@dataclass
class _PortRecord:
    time: np.ndarray
    voltage: np.ndarray
    currents: dict | None = None

    def trace(self, name):
        if name == 'v(out1)':
            return self.voltage
        return (self.currents or {})[name]


class _Circuit:
    method = MODEL_VERSION

    def __init__(self, case, settings, maximum_frequency_hz):
        p=case['p']
        op=case['result']['op']
        cot=op['cot']
        caps=bank(p)
        if p.get('d_out_enable') or bank_uses_curves(caps) or any(c['ESR']<=0 for c in caps):
            raise ValueError('当前时域参考需要固定 C+ESR 和直接连接的输出端口')
        if settings.get('include_cap_esl') and any(c['ESL']>0. for c in caps):
            raise ValueError('当前时域参考尚未覆盖输出电容 ESL')
        self.n=cot['phases']
        self.l=p['L']
        self.vbus=case['voltage']-(p['Vf_din'] if p.get('d_in_enable') else 0.)
        self.vset=cot['output_cap_voltage_V']
        self.dcr=cot['phase_dcr_ohm']
        self.rh=max(p['Rds_on'],1e-6)+p.get('Rs',0.)
        self.rl=max(p['Rds_aux'],1e-6)
        self.load_ohm=p['V_out']**2/p['P_out']
        self.target_frequency=cot['target_frequency_Hz']
        self.kp,self.ki=controller_gains(p,op)
        self.start_s=settings['enable_delay_ms']*1e-3
        self.ss_s=max(settings['soft_start_ms']*1e-3,1e-9)
        self.ton = p.get('cot_ton_s',0.) or self.vset/(self.vbus*self.target_frequency)
        anti_overlap=max(p.get('cot_min_off_s',0.),2e-9,self.ton*.0001)
        self.maximum_rate=min(2*maximum_frequency_hz,1/(self.ton+anti_overlap))
        amplitude=self.vbus-(op['I_out']/self.n)*(self.rh-self.rl)
        if amplitude<=0. or not 0.<self.ton<1/self.maximum_rate:
            raise ValueError('COT 驱动频率或占空比边界无效')
        self.feedforward=(self.vset+(op['I_out']/self.n)*(self.rl+self.dcr))/(self.ton*amplitude)
        # Equal capacitors begin at the same voltage and have identical KCL,
        # so combine only those exact duplicate states before integration.
        groups={}
        for item in caps:
            ident=(item['C'],item['ESR'])
            groups[ident]=groups.get(ident,0)+1
        self.capacitance=np.array([size*c for (c,_),size in groups.items()])
        self.esr_conductance=np.array([size/r for (_,r),size in groups.items()])
        self.sum_esr_conductance=float(np.sum(self.esr_conductance))

    def voltage(self, state, load_fraction):
        return (np.sum(state[:self.n],axis=0)+self.esr_conductance@state[self.n:-2]) / (
            self.sum_esr_conductance+load_fraction/self.load_ohm)

    def transient(self, stop_s, load_ramps, load_initial, cancelled, *, record_currents=False):
        """Integrate between PI-clock crossings and exact one-shot turn-offs."""
        from calculation_scheduler import CalculationCancelled

        if not self.start_s<stop_s:
            raise ValueError('仿真时间不覆盖使能')
        if any(not (0.<=time<time+slew<=stop_s and 0.<value<=1.5) for time,slew,value in load_ramps):
            raise ValueError('负载斜坡时间或比例超出有效仿真范围')
        changes=[]
        prior=load_initial
        for start,duration,next_fraction in load_ramps:
            changes.append((start,duration,next_fraction-prior))
            prior=next_fraction

        def load_fraction(t):
            return load_initial+sum(delta*np.clip((t-start)/duration,0.,1.) for start,duration,delta in changes)

        def scalar_load(t):
            return load_initial+sum(delta*min(1.,max(0.,(t-start)/duration)) for start,duration,delta in changes)

        state=np.zeros(self.n+len(self.capacitance)+2)
        on=np.zeros(self.n,dtype=bool)
        off_at=np.full(self.n,np.inf)
        tick=1
        now=self.start_s
        order=0
        time_points=[np.array([0.])]
        voltage_points=[np.array([0.])]
        current_points=[np.zeros((self.n,1))] if record_currents else None
        breaks=sorted({stop_s, self.start_s+self.ss_s,*(point for start,slew,_ in load_ramps for point in (start,start+slew))})
        while now<stop_s-1e-15:
            if order%48==0 and cancelled():
                raise CalculationCancelled()
            order+=1
            end=min(float(np.min(off_at)),next(b for b in breaks if b>now+1e-16))
            if end>stop_s:
                end=stop_s
            on_voltage=on*self.vbus
            on_resistance=self.dcr+np.where(on,self.rh,self.rl)
            phase_threshold=tick/self.n

            def rates(t,y):
                i,v_cap=y[:self.n],y[self.n:-2]
                v=float(self.voltage(y,scalar_load(t)))
                reference=min(1.,max(0.,(t-self.start_s)/self.ss_s))
                error=reference-v/self.vset
                request=self.feedforward*reference+self.kp*error+y[-2]
                cadence=min(self.maximum_rate,max(0.,request))
                di=(on_voltage-on_resistance*i-v)/self.l
                dv=self.esr_conductance*(v-v_cap)/self.capacitance
                return np.r_[di,dv,self.ki*error+2000*(cadence-request),cadence]

            def next_trigger(_t,y):
                return y[-1]-phase_threshold

            next_trigger.terminal=True
            next_trigger.direction=1
            result=solve_ivp(rates,(now,end),state,events=next_trigger,rtol=2e-7,atol=5e-10,
                             max_step=min(self.ton/(3.5),1/(self.n*self.maximum_rate*2)))
            if not result.success or result.t[-1]<=now:
                raise ValueError('COT 独立时域未取得连续的开关状态')
            time_points.append(result.t[1:])
            voltage_points.append(self.voltage(result.y[:,1:],load_fraction(result.t[1:])))
            if current_points is not None:
                current_points.append(result.y[:self.n,1:].copy())
            now=float(result.t[-1])
            state=result.y[:,-1]
            finished=off_at<=now+1e-15
            off_at[finished]=np.inf
            on[finished]=False
            if result.status==1:
                phase=(tick-1)%self.n
                if on[phase]:
                    raise ValueError('COT 时钟重触发正在导通的单稳态')
                on[phase]=True
                off_at[phase]=now+self.ton
                tick+=1
                state[-1]=phase_threshold
        time=np.concatenate(time_points)
        voltage=np.concatenate(voltage_points)
        if not np.all(np.isfinite(voltage)) or time[-1]<stop_s-1e-12:
            raise ValueError('COT 独立时域输出未完成')
        if self.start_s>0.:
            time=np.insert(time,1,self.start_s)
            voltage=np.insert(voltage,1,0.)
        currents = None
        if current_points is not None:
            phases = np.concatenate(current_points,axis=1)
            if self.start_s>0.:
                phases = np.insert(phases,1,0.,axis=1)
            currents = {f'i(l{i})': row for i,row in enumerate(phases,1)}
        return _PortRecord(time,voltage,currents)


def model_factory(case, settings, maximum_frequency_hz):
    """Freeze the design parameters of the matching switching architecture."""
    if enabled(configuration(case['p'])):
        from cot_current_feedback_transient import CurrentFeedbackCircuit
        return CurrentFeedbackCircuit(case,settings,maximum_frequency_hz)
    return _Circuit(case,settings,maximum_frequency_hz)


def compare_startup(circuit, case, settings, raw, frequency_hz, *, cancelled):
    from spice_black_box import pair_startup, startup_current_rows

    stop = settings['step_ms']*1e-3
    shutdown = (case['p'].get('cot_config') or {}).get('shutdown_s',0.)
    if shutdown>0.:
        stop = min(stop,shutdown)
    if 'v(fault)' in raw.names and np.any(raw.trace('v(fault)')[:np.searchsorted(raw.time,stop)]>=.5):
        return dict(available=False,reason='观察窗内触发保护，正常控制模型不作启动对照')
    calculated = circuit.transient(stop, (), 1., cancelled,record_currents=True)
    data = pair_startup(calculated,raw,case,end_s=stop,frequency_hz=frequency_hz,native_return_node=None)
    if data['available']:
        count = case['result']['op']['cot']['phases']
        probes = [(f'L{i}',f'i(l{i})',f'i(l{i})',1.) for i in range(1,count+1)]
        if calculated.currents.get('i(input)') is not None:
            probes.append(('输入源','i(input)','i(vin_source)',-1.))
        data['devices'] = startup_current_rows(calculated,raw,probes,end_s=stop,frequency_hz=frequency_hz)
    return dict(data,method=circuit.method)


def compare_steps(circuit, definition, raw, frequency_hz, *, cancelled):
    from spice_black_box import measure_load_steps, paired_voltage

    if not definition.get('complete'):
        return dict(available=False,reason=definition.get('reason') or '未取得完整的仿真阶跃')
    ramps = [(event['time_s'],definition['slew_s'],event['after']) for event in definition['stimulus']]
    calculated = circuit.transient(definition['stop_s'],ramps,definition['low_fraction'],cancelled)
    model = measure_load_steps(calculated,definition['stimulus'],reference_v=definition['reference_v'],
        frequency_hz=frequency_hz,stop_s=definition['stop_s'],band_pct=definition['band_pct'])
    if not model['available']:
        return dict(available=False,reason=model['reason'])
    pairs = []
    fields = ('before_v','min_v','max_v','final_v','droop_v','overshoot_v','recovery_s')
    for expected,observed in zip(model['events'],definition['events'],strict=True):
        start = observed['time_s']
        stop = start+observed['observed_s']
        pairs.append(dict(rail=observed['rail'],before=observed['before'],after=observed['after'],
                          band_pct=definition['band_pct'],window_s=observed['observed_s'],
                          expected={key:expected[key] for key in fields},observed={key:observed[key] for key in fields},
                          **paired_voltage(calculated,raw,observed['rail'],start,stop)))
    return dict(available=True,reason='',method=circuit.method,events=pairs)
