"""Independent rated startup of the generic active-clamp forward circuit."""
import math

import numpy as np
from scipy.optimize import brentq

from acf_periodic import PeriodicForward
from calculation_scheduler import CalculationCancelled, check_calculation_cancelled
from capacitor_banks import bank
from isolated_outputs import output_specs
from winding_coupling import resolve_winding_geometry, resolve_winding_model


METHOD = 'acf-coupled-winding-source-sense-clock-startup'
STARTUP_WINDOW_S = .035
POINTS_PER_CYCLE = 1024
_LATCH_EDGE_S = 5e-9


class StartupTrace:
    def __init__(self, time, voltages):
        self.time, self.voltages = time, voltages

    def trace(self, name):
        if name.startswith('v(out'):
            return self.voltages[int(name[5:-1])-1]
        raise KeyError(name)


class _Stage:
    """Implicit winding, clamp, capacitor and source-sense circuit."""

    def __init__(self, p, rails, geometry, model, controller, caps, source_caps, h):
        q = dict(p, f_sw=controller['FSW'], forward_dead_time=controller['TDEAD'],parasitic_config={},
                 spice_config=dict(p.get('spice_config') or {},diode_cj_pf=controller['DIODE_CJ']*1e12))
        self.power = power = PeriodicForward(q,rails,geometry,model)
        self.h = h
        self.blocks = np.array([bool(rail.get('d_out_enable')) for rail in rails])
        self.output_g = 1. / (power.load + .001*self.blocks)
        self.cap_g = [np.array([1./item['ESR'] for item in group]) for group in caps]
        self.cap_total_g = np.array([group.sum() for group in self.cap_g])
        indices = np.r_[power.size,power.size+np.cumsum([len(group) for group in caps])]
        self.storage = [slice(a,b) for a,b in zip(indices,indices[1:])]
        self.source_states = slice(indices[-1], indices[-1]+len(source_caps))
        self.sense_node = self.source_states.stop
        self.gate_node = self.sense_node+1
        self.size = self.gate_node+1
        self.source_g = np.array([1./item['ESR'] for item in source_caps])
        self.source_total_g = self.source_g.sum()
        self.source_has_diode = bool(p.get('d_in_enable'))
        self.source_voltage = power.vin
        self.source_threshold = self.source_total_g*self.source_voltage
        self.mass = np.zeros((self.size,self.size))
        self.mass[:power.size,:power.size] = power.E
        self.output_numerator = np.zeros((power.n,self.size))
        for j,(index,group,cap_g) in enumerate(zip(self.storage,caps,self.cap_g,strict=True)):
            self.mass[index,index] = np.diag([item['C'] for item in group])
            self.output_numerator[j,power.n+1+j] = 1.
            self.output_numerator[j,index] = cap_g
        self.mass[self.source_states,self.source_states] = np.diag([item['C'] for item in source_caps])
        self.source_numerator = np.zeros(self.size)
        self.source_numerator[0] = -1.
        self.source_numerator[self.source_states] = self.source_g
        self.diode_count = len(power._diode_threshold)
        self.rail_checks = slice(self.diode_count,self.diode_count+power.n)
        self.checks = np.zeros((self.rail_checks.stop+1,self.size))
        self.checks[:self.diode_count,power.v] = power._diode_map
        self.checks[self.rail_checks] = self.output_numerator
        self.checks[-1] = self.source_numerator
        self.cache = {}
        self.drive=controller['VG']
        self.driver_R=controller['RDRV']
        self.Rs=p['Rs']
        if self.Rs<=0.:
            raise ValueError('正激独立源极模型需要正的采样电阻')
        self.on_g=1./p['Rds_on']
        self.log_g=math.log(self.on_g/1.e-9)
        power=self.power
        d,s,g=power.base,self.sense_node,self.gate_node
        # Relocate Q1 Coss from drain-ground to drain-sense.
        direct=power.E[d,d]
        self.mass[d,s]-=direct
        self.mass[s,d]-=direct
        self.mass[s,s]+=direct
        gate_C=max(p['Qg']/p['Vgs'],1.e-12)
        self.mass[g,g]+=gate_C
        self.mass[s,s]+=gate_C
        self.mass[g,s]-=gate_C
        self.mass[s,g]-=gate_C
        self.mass[power.cs,power.cs]=max(controller['CS_TAU'],1.e-15)
        self.checks[0,s]=1.
        self.link=np.zeros(self.size)
        self.link[d],self.link[s]=1.,-1.
        self._dc=np.zeros(self.size)
        self._dc[g]=1./self.driver_R

    def initial(self):
        power = self.power
        state = np.zeros(self.size)
        # EN is delayed. The source, drain and the clamp dielectric are at
        # their DC operating point before any drive pulses, the rails at zero.
        state[power.base] = state[power.c] = self.source_voltage
        state[self.source_states] = self.source_voltage
        for index,(a,b) in enumerate(power.cj_pairs,power.cj.start):
            state[index] = state[a]-(state[b] if b is not None else 0.)
        return state

    def step(self, x, previous, drive, aux, diodes, output_on, input_on):
        power = self.power
        sense,gate = self.sense_node,self.gate_node
        coefficient=1. if previous is None else 1.5
        history=x if previous is None else 2.*x-.5*previous
        for _ in range(20):
            transition=self._flow(aux,diodes,output_on,input_on,coefficient)
            flow,forcing,gate_response,mos,alpha,monitor,limits,gain,total=transition
            unconstrained=flow@history+forcing+gate_response*drive
            # A trial switch conductance is a rank-one update to the MNA matrix.
            # Solve the continuous switch law at the same implicit time point.
            vds=unconstrained[power.base]-unconstrained[sense]
            vgs=unconstrained[gate]-unconstrained[sense]
            feedback=(mos[gate]-mos[sense])*vds

            def gate_at(conductance):
                return vgs - feedback*conductance/(1.+alpha*conductance)

            vlow,vhigh=.3*self.drive,.7*self.drive
            if gate_at(1.e-9)<=vlow:
                channel=1.e-9
            elif gate_at(self.on_g)>=vhigh:
                channel=self.on_g
            else:
                def conductance(normalized):
                    return 1.e-9*math.exp(self.log_g*normalized**2*(3.-2.*normalized))
                threshold=brentq(lambda fraction:gate_at(conductance(fraction))-
                                 (vlow+fraction*(vhigh-vlow)),0.,1.,xtol=1.e-11)
                channel=conductance(threshold)
            new=unconstrained-mos*(vds*channel/(1.+alpha*channel))
            numerator=self.output_numerator@new
            if not (monitor@new<limits).all():
                threshold=power._diode_map@new[power.v]-power._diode_threshold
                threshold[0]+=new[sense]
                next_diodes=np.where(abs(threshold)<1.e-9,diodes,threshold>0.)
                residual=numerator/self.cap_total_g-power.block
                next_output=np.where(self.blocks & (abs(residual)<1.e-9),output_on,
                                     (~self.blocks)|(residual>0.))
                next_input=not self.source_has_diode or self.source_numerator@new<=self.source_threshold
                if not (np.array_equal(next_diodes,diodes) and np.array_equal(next_output,output_on)
                        and next_input==input_on):
                    diodes,output_on,input_on=next_diodes,next_output,next_input
                    continue
            cap=(numerator+gain*power.block)/total
            port=np.where(output_on,(cap-power.block)*power.load*self.output_g,0.)
            return new,cap,port,diodes,output_on,input_on
        raise ValueError('正激源极采样模型的二极管状态未收敛')

    def _flow(self,aux,diodes,output_on,input_on,coefficient):
        key=(aux,diodes.tobytes(),output_on.tobytes(),input_on,coefficient)
        if key in self.cache:
            return self.cache[key]
        power=self.power
        d,s,g,cs=power.base,self.sense_node,self.gate_node,power.cs
        matrix=np.zeros((self.size,self.size))
        drive=np.zeros(self.size)
        a,b=power._matrices(False,False,diodes)
        matrix[:power.size,:power.size]=a
        matrix[d+1,d+1]-=aux
        drive[:power.size]=b
        # Original Q1 body junction series-RC goes from drain to sense.
        rc=1./power.parasitics['r_cj']
        cbody=power.cj.start
        matrix[d,s]+=rc
        matrix[s,d]+=rc
        matrix[cbody,s]-=rc
        matrix[s,cbody]-=rc
        matrix[s,s]-=rc+1./self.Rs+1.
        matrix[cs,s]+=1.
        matrix[s,cs]+=1.
        matrix[g,g]-=1./self.driver_R+1.e-9
        if diodes[0]:
            matrix[d,s]+=1000.
            matrix[s,d]+=1000.
            matrix[s,s]-=1000.
            drive[s]+=800.
        gain=self.output_g*output_on
        total=self.cap_total_g+gain
        vc=self.output_numerator/total[:,None]
        bias=gain*power.block/total
        matrix[:power.size]+=power.B@vc
        drive[:power.size]+=power.B@(bias-power.block)
        for j,index in enumerate(self.storage):
            cap_g=self.cap_g[j]
            matrix[index]=cap_g[:,None]*vc[j]
            matrix[index,index]-=np.diag(cap_g)
            drive[index]=cap_g*bias[j]
        supply=1000. if input_on else 1.e-10
        if not self.source_has_diode:
            supply=1.e6
        total_supply=supply+self.source_total_g
        bus=self.source_numerator/total_supply
        bus_bias=supply*self.source_voltage/total_supply
        matrix[0]+=bus
        drive[0]=bus_bias
        matrix[self.source_states]=self.source_g[:,None]*bus
        matrix[self.source_states,self.source_states]-=np.diag(self.source_g)
        drive[self.source_states]=self.source_g*bus_bias
        inv=np.linalg.solve(coefficient*self.mass-self.h*matrix,np.eye(self.size))
        mos=inv@(self.h*self.link)
        alpha=mos[d]-mos[s]
        pol=np.r_[np.where(diodes,-1.,1.),np.where(self.blocks,np.where(output_on,-1.,1.),0.),
                  (-1. if not input_on else 1.) if self.source_has_diode else 0.]
        limits=np.r_[pol[:self.diode_count]*power._diode_threshold+.99e-9,
                     np.where(self.blocks,pol[self.rail_checks]*self.cap_total_g*power.block+
                              .99e-9*self.cap_total_g,np.inf),
                     pol[-1]*self.source_threshold if self.source_has_diode else np.inf]
        result=inv@self.mass,inv@(self.h*drive),inv@(self.h*self._dc),mos,alpha,self.checks*pol[:,None],limits,gain,total
        if len(self.cache)>=8192:
            self.cache.clear()
        self.cache[key]=result
        return result

def _gate_command(time,rise,fall,voltage):
    if rise<0.:
        return 0.
    ramp=_LATCH_EDGE_S
    fraction=min(1.,max(0.,(time-rise)/ramp))
    if fall is not None:
        fraction*=min(1.,max(0.,(fall+ramp-time)/ramp))
    return voltage*fraction


def _main_gate(value, left, right, rise, fall, voltage, tau, decay):
    if rise<0 or right<=rise:
        return value*decay
    if fall is not None and left>=fall+_LATCH_EDGE_S:
        return value*decay
    if left>=rise+_LATCH_EDGE_S and (fall is None or right<=fall):
        return voltage+(value-voltage)*decay
    cuts = [left]
    for event in (rise,fall):
        if event is not None:
            cuts.extend(t for t in (event,event+_LATCH_EDGE_S) if left<t<right)
    cuts.append(right)

    def target(time):
        level = min(1.,max(0.,(time-rise)/_LATCH_EDGE_S))
        if fall is not None:
            level *= min(1.,max(0.,(fall+_LATCH_EDGE_S-time)/_LATCH_EDGE_S))
        return voltage*level

    for a,b in zip(cuts[:-1],cuts[1:]):
        first,last = target(a),target(b)
        slope = (last-first)/(b-a)
        value = last-tau*slope+math.exp(-(b-a)/tau)*(value-first+tau*slope)
    return value


def _channel(gate, drive, ron, series):
    if gate>=.7*drive:
        return 1./(ron+series)
    if gate<=.3*drive:
        return 1e-9
    v = (gate-.3*drive)/(.4*drive)
    log_g = math.log(1e-9)+v*v*(3.-2.*v)*math.log(1e9/ron)
    if log_g<math.log(1e-7):
        return 1e-9
    # These finite conductance bins are within 0.25% of the smooth law.
    g = math.exp(round(log_g*200.)/200.)
    return g/(1.+series*g)


def _crossing(now, h, previous, current, minimum):
    instant = now-h+h*(-previous)/(current-previous) if previous<0.<current else now-h
    return max(instant, minimum)


def _hardware(case, settings):
    from capacitor_impedance import bank_uses_curves

    p = case['p']
    rails = output_specs(p)
    parasitics = p.get('parasitic_config') or {}
    if (p.get('topology')!='ACF-FORWARD' or not rails or
            any(key!='mode' or value!='fast' for key,value in parasitics.items())):
        raise ValueError('独立正激启动支持通用二极管整流和定值换流模型')
    caps = [bank(rail) for rail in rails]
    source = bank(p,'input')
    if any(not group or bank_uses_curves(group) or any(item['ESR']<=0. or
               (settings.get('include_cap_esl') and item['ESL']>0.) for item in group) for group in [source,*caps]):
        raise ValueError('独立正激启动要求各组采用固定 C/ESR 且仿真关断 ESL')
    geometry = resolve_winding_geometry(p,case['result']['op'],rails)
    model = resolve_winding_model(p,rails,geometry=geometry)
    return rails,geometry,model,caps,source


def predict(case, controller, settings, *, end_s, cancelled=lambda:False, progress=None, retain_steady=False):
    p = case['p']
    rails,geometry,model,caps,source = _hardware(case,settings)
    ctrl = controller
    clock = 1./ctrl['FSW']
    # Keep the gate scale resolved at lower frequencies as well as retaining
    # the tested number of samples per switching period at higher frequencies.
    points = max(POINTS_PER_CYCLE,math.ceil(clock/4e-9))
    h = clock/points
    count = math.floor(min(end_s,STARTUP_WINDOW_S)/h+1e-8)
    active = 1.005e-6+.999*ctrl['TEN']  # EN half edge plus measured-ready fraction in GPROTECT
    if count*h < active+8.*clock or ctrl['VG']<=ctrl['UVLO']:
        raise ValueError('正激启动观察窗或 VCC 无法覆盖有效启机')
    voltage = ctrl['VG']
    tau_main = ctrl['RDRV']*max(p['Qg']/p['Vgs'],1e-12)
    tau_aux = ctrl['RSYNC']*max(p['Qg_aux']/p['Vgs'],1e-12)
    if min(tau_main,tau_aux,ctrl['TSS'],p['Rds_on'],p['Rds_aux'])<=0.:
        raise ValueError('正激驱动、软启动及沟道参数须为正数')
    stage = _Stage(p,rails,geometry,model,ctrl,caps,source,h)
    time = np.arange(count+1,dtype=float)*h
    outputs = np.zeros((len(rails),count+1))
    tail_start = max(0,math.floor((end_s-200.*clock)/h)-1)
    retain = retain_steady and time[-1]>=end_s-1e-10 and 0<tail_start<count
    buses = np.zeros((len(rails)+1,count+1-tail_start)) if retain else None
    initial_step = max(1,math.ceil(active/h))
    vset,comp_max = ctrl['VSET'],ctrl['CMAX']
    kp,feedback = ctrl['KP'],ctrl['FB_SCALE']
    lead = kp/(2.*np.pi*ctrl['FZ1'])
    lp1 = -math.expm1(-h*2.*np.pi*ctrl['FP1'])
    lp2 = -math.expm1(-h*2.*np.pi*ctrl['FP2'])
    main_decay,aux_decay = math.exp(-h/tau_main),math.exp(-h/tau_aux)
    blank = ctrl['TBLANK']
    on_min = max(blank,ctrl['TONMIN'])
    off_max = ctrl['DMAX']*clock
    dead_time = ctrl['TDEAD']
    type3 = ctrl['TYPE']>2.5
    type3_gain = ctrl['FP2']/ctrl['FZ2'] if type3 else 0.
    sense,gate,aux_gate = 0.,0.,0.
    integrator,first,second = 0.,0.,0.
    rise,fall,last_gate_high = -1.,None,0.
    ramp_previous,limit_previous = 0.,0.
    last_limit,overload_started = -math.inf,None
    x,previous = stage.initial(),None
    diodes,output_on,input_on = stage.power._diodes(x)>0.,~stage.blocks,True
    cap = np.zeros(len(rails))
    progress_stride = max(2048,count//5)
    for tick in range(initial_step,count+1):
        if tick%1024==0:
            check_calculation_cancelled()
            if cancelled():
                raise CalculationCancelled()
        if progress and tick%progress_stride==0:
            progress(f'独立正激启动对照 {tick/count:.0%}')
        now, next_time = time[tick-1], time[tick]
        phase = (tick-1)%points
        age = phase*h
        stamp = now-age
        ss = min(1.,max(0.,(now-active)/ctrl['TSS']))
        error = vset*(ss if ctrl['SSMODE']==0 else 1.)-feedback*cap[stage.power.fb]
        comp = type3_gain*first+(1.-type3_gain)*second if type3 else first
        if (error>0. and comp<comp_max) or (error<0. and comp>0.):
            integrator += h*kp*error
        command = min(comp_max,max(0.,comp))
        if ctrl['SSMODE']==2 and ss<.99999:
            soft_limit = ctrl['SSCLO']+(ctrl['SSCHI']-ctrl['SSCLO'])*ss-ctrl['COFF']
            command = min(command,max(0.,soft_limit))
        cutoff = ctrl['CS_LIM']*(ctrl['SSFRAC']+(1.-ctrl['SSFRAC'])*ss if ctrl['SSMODE']==1 else 1.)
        ramp = ctrl['A_CS']*sense+ctrl['SLOPE']*age if ctrl['MODE']>.5 else ctrl['VM']*age/clock
        ramp_diff,limit_diff = ramp-command,sense-cutoff
        main_was_on = gate>voltage/2.
        if main_was_on and age>=blank and limit_diff>=0.:
            last_limit = now
        if ctrl['SCMODE']>0.:
            if main_was_on and age>=ctrl['SCPBLANK'] and sense>=ctrl['SCP']:
                raise ValueError('独立正激启动达到短路保护门限')
            if ctrl['OLPEN'] and ss>=.999 and now-last_limit<ctrl['THOLD']:
                overload_started = now if overload_started is None else overload_started
                if now-overload_started>=ctrl['TOLP']:
                    raise ValueError('独立正激启动达到过载保护门限')
            else:
                overload_started = None
        if phase==0:
            rise = stamp+.5e-9+ctrl['TPROP'] if command>0. else -1.
            fall = None
        if rise>=0. and fall is None:
            first_event = stamp+off_max if age>=off_max else math.inf
            if age>=blank and limit_diff>=0.:
                first_event = min(first_event,_crossing(now,h,limit_previous,limit_diff,stamp+blank))
            if age>=on_min and ramp_diff>=0.:
                first_event = min(first_event,_crossing(now,h,ramp_previous,ramp_diff,stamp+on_min))
            if math.isfinite(first_event):
                fall = first_event+ctrl['TPROP']
        ramp_previous,limit_previous = ramp_diff,limit_diff
        old_gate = gate
        # The auxiliary scheduler uses a gate estimate within this step. The
        # dead time separates its transition from the main switch edge. After
        # stepping the electrical state the true gate and filtered CS take over.
        gate = _main_gate(old_gate,now,next_time,rise,fall,voltage,tau_main,main_decay)
        main_on = gate>voltage/2.
        if main_on:
            last_gate_high = next_time
        elif main_was_on:
            last_gate_high = now+h*(old_gate-voltage/2.)/(old_gate-gate)
        begin = max(now,stamp+dead_time,last_gate_high+dead_time)
        finish = min(next_time,stamp+clock-dead_time)
        aux_gate *= aux_decay
        if not main_on and ss>0. and finish>begin:
            aux_gate += voltage*(-math.expm1(-(finish-begin)/tau_aux))*math.exp(-(next_time-finish)/tau_aux)
        voltage_command = _gate_command(next_time,rise,fall,voltage)
        aux_g = _channel(aux_gate,voltage,p['Rds_aux'],0.)
        new,cap,ports,diodes,output_on,input_on = stage.step(x,previous,voltage_command,aux_g,diodes,output_on,input_on)
        previous,x = x,new
        gate,sense = x[stage.gate_node],x[stage.power.cs]
        first += lp1*(integrator+lead*error-first)
        second += lp2*(first-second)
        outputs[:,tick] = ports
        if retain and tick>=tail_start:
            buses[1:,tick-tail_start] = cap
            supply_g = (1000. if input_on else 1e-10) if stage.source_has_diode else 1e6
            buses[0,tick-tail_start] = (stage.source_numerator@x+supply_g*stage.source_voltage)/(supply_g+stage.source_total_g)
    if not np.isfinite(outputs).all():
        raise ValueError('正激启动计算得到无效端口电压')
    trace = StartupTrace(time,outputs)
    if retain:
        trace.steady_buses = buses
        trace.steady_time = time[tail_start:]
    return trace


def compare_startup(case, controller, settings, native, *, end_s, cancelled=lambda:False, progress=None,
                    compare_steady=False):
    from spice_black_box import pair_startup

    try:
        if progress:
            progress('独立正激启动对照')
        calculated = predict(case,controller,settings,end_s=end_s,cancelled=cancelled,progress=progress,
                             retain_steady=compare_steady)
        compared_end = float(calculated.time[-1])
        pair = pair_startup(calculated,native,case,end_s=compared_end,frequency_hz=controller['FSW'],
                            native_return_node='v(sgnd)')
    except (ValueError, KeyError, ArithmeticError, np.linalg.LinAlgError) as error:
        return dict(available=False,reason=str(error),ports=[])
    full_window = compared_end>=end_s-1e-10
    scope = (f'独立正激模型覆盖完整额定负载启动窗（{compared_end*1e3:.4g} ms）。' if full_window else
             f'独立正激模型对照启动前 {compared_end*1e3:.4g} ms。保留原额定负载启动观察窗。')
    if compare_steady and full_window:
        from acf_port_evidence import compare_steady_ports
        pair['steady_accuracy'] = compare_steady_ports(case,calculated,native,end_s,controller['FSW'])
    return pair | dict(method=METHOD,window_s=compared_end,full_window=full_window,scope=scope)
