"""Independent time-domain calculation for normal total-current-feedback COT operation."""

import numpy as np
from scipy.integrate import solve_ivp

from capacitor_banks import bank
from capacitor_impedance import bank_uses_curves
from cot_advanced_spice import configuration
from cot_loop import controller_gains
from cot_switching_boundary import _PortRecord


def _parallel_bank(capacitors):
    groups = {}
    for item in capacitors:
        key = item['C'],item['ESR']
        groups[key] = groups.get(key,0)+1
    return (np.array([count*c for (c,_),count in groups.items()]),
            np.array([count/r for (_,r),count in groups.items()]))


class CurrentFeedbackCircuit:
    method = 'COT 总电流反馈 · 独立开关时域'

    def __init__(self,case,settings,maximum_frequency):
        p = case['p']
        cfg = configuration(p)
        if (cfg['model']!='current_feedback' or cfg['light_load']!='forced' or cfg['prebias_V']
                or p.get('d_in_enable') or p.get('d_out_enable') or cfg['source_inductance_H']<=0):
            raise ValueError('总电流反馈参考需要同步双向、无预偏置、直接输出和显式输入串联电感')
        if any(bank_uses_curves(caps) or any(c['ESR']<=0 or (settings['include_cap_esl'] and c['ESL']>0)
                                            for c in caps) for caps in (bank(p),bank(p,'input'))):
            raise ValueError('总电流反馈参考需要固定 C/ESR 电容组')
        self.case,self.settings,self.maximum_frequency = case,settings,maximum_frequency

    def transient(self,stop_s,load_ramps,initial_load,cancelled,*,record_currents=False):
        return solve(self.case,self.settings,self.maximum_frequency,stop_s,initial_load,load_ramps,
                     cancelled=cancelled,record_currents=record_currents)


def solve(case, settings, max_frequency, stop, initial_load, ramps, *, cancelled=lambda:False,record_currents=False):
    from calculation_scheduler import CalculationCancelled

    p, op = case['p'],case['result']['op']
    cfg = configuration(p)
    cot = op['cot']
    n = cot['phases']
    rows = cfg['phase_parameters']
    inductance = p['L']*np.array([r['L_scale'] for r in rows])
    dcr = cot['phase_dcr_ohm']*np.array([r['dcr_scale'] for r in rows])
    rhigh = max(p['Rds_on'],1e-6)*np.array([r['rhigh_scale'] for r in rows])+p['Rs']
    rlow = max(p['Rds_aux'],1e-6)*np.array([r['rlow_scale'] for r in rows])
    ton_scale = np.array([r['ton_scale'] for r in rows])
    sense_gain = np.array([r['sense_gain'] for r in rows])
    sense_offset = np.array([r['sense_offset_A'] for r in rows])
    cout,gout = _parallel_bank(bank(p))
    cin,gin = _parallel_bank(bank(p,'input'))
    gout_total,gin_total = gout.sum(),gin.sum()
    iout = op['I_out']
    reference = cot['output_cap_voltage_V']
    vin = case['voltage']
    fref = cot['target_frequency_Hz']
    ton_ref = p['cot_ton_s'] or reference/(vin*fref)
    dead = cfg['dead_time_s']
    dead_bound = (max(ton_scale),cfg['balance_max_duty']/fref+2*dead
                  +max(p['cot_min_off_s'],2e-9,cot['ton_s']*.0001))
    fcap = min(2*max_frequency,1/(ton_ref*dead_bound[0]+dead_bound[1]))
    kp,ki = controller_gains(p,op)
    rh_nom = max(p['Rds_on'],1e-6)+p['Rs']
    rl_nom = max(p['Rds_aux'],1e-6)
    ff = (reference+iout/n*(rl_nom+cot['phase_dcr_ohm']))/(ton_ref*(vin-iout/n*(rh_nom-rl_nom)))
    rsource, lsource = max(cfg['source_resistance_ohm'],1e-9),cfg['source_inductance_H']
    ss_duration = max(settings['soft_start_ms']*1e-3,1e-9)
    power_ramp = cfg['source_rise_s']
    enable = settings['enable_delay_ms']*1e-3

    out_state = slice(n,n+len(cout))
    in_current = out_state.stop
    in_state = slice(in_current+1,in_current+1+len(cin))
    filter_state = in_state.stop
    balances = slice(filter_state+1,filter_state+n+1)
    integral = balances.stop
    ticks = integral+1
    state = np.zeros(ticks+1)
    # 0 means disabled, 1 low channel, 2 high channel, 3/4 are break-before-make.
    gate = np.zeros(n,dtype=int)
    scheduled = np.full(n,np.inf)
    high_started = np.full(n,np.inf)
    dead_started = np.zeros(n)
    last_turnoff = np.full(n,-np.inf)
    c_switch = max(p['Coss'],1e-15)+max(p['Coss_aux'],1e-15)
    diode_drop = cfg['body_diode_V']
    step_changes = np.diff([initial_load,*[part for _,_,part in ramps]])
    fixed = sorted({stop,enable,power_ramp,*(t for t,edge,_ in ramps for t in (t,t+edge))})
    started = None
    clock_count = 1
    last_t, last_v = [0.], [0.]
    current_points = [np.zeros((n+1,1))] if record_currents else None
    current_indices = [*range(n),in_current]

    def op_at(t,y):
        phases = y[:n]
        load = initial_load+sum(change*min(1.,max(0.,(t-at)/slew))
                                for change,(at,slew,_) in zip(step_changes,ramps))
        source = vin*min(1.,t/power_ramp) if power_ramp else vin
        drive = phases.sum()+gout@y[out_state]
        if cfg['load_mode']=='resistance':
            vout = drive/(gout_total+load/(p['V_out']**2/p['P_out']))
        else:
            knee = max(.01*reference,1e-3)
            vout = max((drive-load*iout)/gout_total,drive/(gout_total+load*iout/knee)) if drive>=0 else drive/gout_total
        vbus = (y[in_current]-np.sum(phases[gate==2])+gin@y[in_state])/gin_total
        soft = 0. if started is None else min(1.,max(0.,(t-started)/ss_duration))
        error = soft-vout/reference
        current_update = sense_gain*phases+sense_offset
        request = (ff*soft+kp*error+y[integral]
                   -cfg['current_feedback_hz_per_a']*(y[filter_state]-iout*soft))
        toner = p['cot_ton_s'] or reference/(max(vbus,reference+1e-3)*fref)
        rate = min(fcap,1/(toner*dead_bound[0]+dead_bound[1]),max(0.,request)) if started is not None else 0.
        ton = np.maximum(2e-9,toner*ton_scale+
                         np.clip(y[balances]/max(vbus,.001),-cfg['balance_max_duty'],cfg['balance_max_duty'])/
                         max(rate,fref/20))
        return source,vout,vbus,error,current_update,request,rate,ton

    def rates(t,y):
        source,vout,bus,error,sensed,request,rate,_ = op_at(t,y)
        currents = y[:n]
        lower = -diode_drop-.005*np.maximum(currents,0.)
        upper = bus+diode_drop+.005*np.maximum(-currents,0.)
        switch_voltage = np.where(gate==2,bus-rhigh*currents,-rlow*currents)
        elapsed = np.maximum(t-dead_started,0.)
        switch_voltage = np.where(gate==3,np.clip(-rlow*currents-elapsed*currents/c_switch,lower,upper),switch_voltage)
        switch_voltage = np.where(gate==4,np.clip(bus-rhigh*currents-elapsed*currents/c_switch,lower,upper),switch_voltage)
        switch_voltage = np.where(gate==0,np.clip(vout,lower,upper),switch_voltage)
        dy = np.empty_like(y)
        dy[:n]=(switch_voltage-dcr*currents-vout)/inductance
        dy[out_state]=gout*(vout-y[out_state])/cout
        dy[in_current]=(source-bus-rsource*y[in_current])/lsource
        dy[in_state]=gin*(bus-y[in_state])/cin
        dy[filter_state]=2*np.pi*cfg['current_filter_hz']*(sensed.sum()-y[filter_state])
        dy[balances]=2*np.pi*cfg['balance_bandwidth_hz']*(cfg['balance_gain_v_per_a']*(sensed.mean()-sensed)-y[balances])
        dy[integral]=ki*error+2000*(rate-request) if started is not None else 0.
        dy[ticks]=rate
        return dy

    def triggered(kind,index,calculate):
        calculate.terminal=True
        calculate.direction=1
        return kind,index,calculate

    now = 0.
    iteration = 0
    while now<stop-1e-15:
        if iteration%48==0 and cancelled():
            raise CalculationCancelled()
        iteration += 1
        if started is None and now>=enable and op_at(now,state)[2]>=cfg['uvlo_on_V']:
            started = now
            gate[:] = 1
        boundary = min(float(scheduled.min()),next(t for t in fixed if t>now+1e-16))
        events = []
        if started is None and now>=enable:
            events.append(triggered('enable',None,lambda t,y:op_at(t,y)[2]-cfg['uvlo_on_V']))
        if started is not None:
            events.append(triggered('tick',None,lambda _t,y:y[ticks]-clock_count/n))
            for phase in np.flatnonzero(gate==2):
                events.append(triggered('off',phase,
                    lambda t,y,i=phase:t-high_started[i]-op_at(t,y)[-1][i]))
                if cfg['phase_limit_A']>0:
                    events.append(triggered('protect',phase,lambda _t,y,i=phase:
                        sense_gain[i]*y[i]+sense_offset[i]-cfg['phase_limit_A']))
            if cfg['ovp_V']:
                events.append(triggered('protect',None,lambda t,y:op_at(t,y)[1]-cfg['ovp_V']))
            if cfg['uvlo_off_V'] and cfg['uvlo_off_V']<cfg['uvlo_on_V']:
                events.append(triggered('protect',None,lambda t,y:cfg['uvlo_off_V']-op_at(t,y)[2]))
        max_step = max(ton_ref/3,1e-8) if started is not None else 3e-6
        result = solve_ivp(rates,(now,boundary),state,rtol=3e-6,atol=2e-9,max_step=max_step,
                           events=[item[-1] for item in events])
        if not result.success or result.t[-1]<=now:
            raise ValueError('积分未完成')
        for time, column in zip(result.t[1:],result.y[:,1:].T):
            last_t.append(time)
            last_v.append(op_at(time,column)[1])
        if current_points is not None:
            current_points.append(result.y[current_indices,1:])
        now,state = float(result.t[-1]),result.y[:,-1]
        if started is not None:
            _,v,bus,_,obs,_,_,_ = op_at(now,state)
            if (v>cfg['ovp_V']>0 or bus<cfg['uvlo_off_V'] or
                    (cfg['phase_limit_A']>0 and np.any((gate==2)&(obs>=cfg['phase_limit_A'])))):
                raise ValueError('独立模型遇到保护边界，需按限流/保护状态继续求解')
        if result.status:
            kind,index,_ = next(item for item,times in zip(events,result.t_events) if len(times))
            if kind=='protect':
                raise ValueError('独立模型遇到保护边界，需按限流/保护状态继续求解')
            if kind=='enable':
                started = now
                gate[:] = 1
            if kind=='tick':
                index = (clock_count-1)%n
                clock_count += 1
                if gate[index]!=1 or now-last_turnoff[index]<p['cot_min_off_s']:
                    raise ValueError('观察到跳过门极触发，需要保留边沿有效窗')
                gate[index] = 3
                dead_started[index] = now
                scheduled[index] = now+dead+.5e-9
            if kind=='off':
                gate[index] = 4
                last_turnoff[index] = dead_started[index] = now
                scheduled[index] = now+dead
        for phase in np.flatnonzero(scheduled<=now+1e-15):
            scheduled[phase] = np.inf
            if gate[phase]==3:
                gate[phase] = 2
                high_started[phase] = now
            else:
                gate[phase] = 1
    currents = None
    if current_points is not None:
        recorded = np.concatenate(current_points,axis=1)
        currents = {f'i(l{i})': row for i,row in enumerate(recorded[:-1],1)}
        currents['i(input)'] = recorded[-1]
    return _PortRecord(np.array(last_t),np.array(last_v),currents)
