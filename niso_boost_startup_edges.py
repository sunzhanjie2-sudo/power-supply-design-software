"""Independent constant-capacitance startup for fixed-frequency Buck and Boost."""

import math

import numpy as np
from scipy.integrate import solve_ivp

from boost_esl import _DIODE_OFF, _DIODE_ON, _GMIN, _GATE_RISE, _JUNCTION_SERIES, _diode, _rectifier
from calculation_scheduler import CalculationCancelled


METHOD = 'lm5022-clock-c-esr-coss-cj-startup'
_CLOCK_RISE_HALF = .5e-9
_OUTPUT_BYPASS = 1e-6
_RELATIVE_TOLERANCE = 6e-7


def matches(p, settings, controller):
    """Identify the released constant-capacitance startup boundary."""
    from capacitor_banks import bank
    from capacitor_impedance import bank_uses_curves
    from nonisolated import profile

    if (p['topology'] not in ('BUCK','BOOST') or not settings['niso_edge_model'] or settings['include_cap_esl'] or
        settings['short_mode'] or controller['CS_TAU'] or controller['SSMODE'] or
        p.get('d_in_enable') or p.get('d_out_enable')):
        return False
    output = bank(p)
    return (profile(p)['id'] in (1,2,3) and not bank_uses_curves(output) and
            all(x['ESR']>0. for x in output))


def input_rc(time, inductor, capacitors, source_r):
    """Solve the explicit source resistor and parallel C/ESR branches.

    Currents flow from the source toward the converter and from the input
    bus into each capacitor. The forcing current is linear between samples.
    States are voltage droops relative to the ideal DC source.
    """
    g = 1/np.asarray([part['ESR'] for part in capacitors])
    sqrt_c = np.sqrt([part['C'] for part in capacitors])
    pole = g/sqrt_c**2
    factor = source_r/(1+source_r*np.sum(g))
    scaled = g/sqrt_c
    eigenvalues, basis = np.linalg.eigh(factor*np.outer(scaled,scaled)-np.diag(pole))
    gain = basis.T@(factor*scaled)
    dt, delta_i = np.diff(time), np.diff(inductor)
    if np.any(dt<=0.) or np.any(eigenvalues>=0.):
        raise ValueError('输入电容分流需要严格递增时间和稳定的 C/ESR 支路')

    state = np.empty((len(g),len(time)))
    state[:,0] = basis.T@(source_r*inductor[0]*sqrt_c)
    for index,(lam,b) in enumerate(zip(eigenvalues,gain)):
        argument = lam*dt
        decay = np.exp(argument)
        phi1 = np.expm1(argument)/argument
        small = np.abs(argument)<1e-4
        phi2 = np.empty_like(argument)
        large = argument[~small]
        phi2[~small] = (np.expm1(large)-large)/large**2
        short = argument[small]
        phi2[small] = .5+short*(1/6+short*(1/24+short/120))
        increments = b*dt*(inductor[:-1]*phi1+delta_i*phi2)
        mode = state[index]
        for k,(decay_factor,increment) in enumerate(zip(decay,increments),1):
            mode[k] = decay_factor*mode[k-1]+increment
    drops = (basis@state)/sqrt_c[:,None]
    bus_drop = factor*(inductor+g@drops)
    ripple = g[:,None]*(drops-bus_drop)
    current = inductor+np.sum(ripple,axis=0)
    return ripple,current


class _FiniteStartup:
    """Integrate controller, gate, and power-stage states on the declared clock."""

    def __init__(self, control, p, ctrl):
        self.control = control
        self.cap_end = control.cap_end
        self.coss = p['Coss']
        self.cj = ctrl['DIODE_CJ']
        self.tau = p['Qg']/p['Vgs']*ctrl['RDRV']
        if min(self.coss,self.cj,self.tau)<=0.:
            raise ValueError('有限边沿需要正的 Coss、Cj 和等效栅极充电时间')
        if control.blanking<=ctrl['TPROP']+_CLOCK_RISE_HALF+_GATE_RISE:
            raise ValueError('有限边沿启动需消隐覆盖栅极命令上升段')
        if control.hard_stop+ctrl['TPROP']+_GATE_RISE>=control.T:
            raise ValueError('有限边沿启动需要完整的命令下降段')
        self.delay = ctrl['TPROP']
        self.edge_begin = self.cap_end+3
        self.gload = 1/(control.R+_OUTPUT_BYPASS)
        self.r_output = 1/(control.gcap+self.gload)
        self.log_off = math.log(1e-9)
        self.log_swing = -math.log(control.rds)-self.log_off
        self.jacobian = None
        self.load_step = False
        self.record_from_s = 0.
        self.load_plateaus = None

    def load_conductance(self,t):
        if not self.load_step:
            return self.gload
        c = self.control
        if self.load_plateaus is not None:
            first,last,low_before,high,low_after = self.load_plateaus
            if t<=first:
                return low_before
            if t>=last and t-last>=c.slew:
                return low_after
            if t<=last and t-first>=c.slew:
                return high
        return c.conductance(t)

    def channel(self, vds, gate):
        drive = max(0.,min(1.,(gate-.3)/.4))
        return (_GMIN+math.exp(self.log_off+self.log_swing*drive**2*(3-2*drive)))*vds

    def rhs(self, t, x, command):
        c = self.control
        output,drain,sw,diode_v,channel = self.flow(x,t)
        vds,junction,body,gate = x[self.edge_begin:]
        body_cap = (vds-body)/_JUNCTION_SERIES
        error = c.error(t,output)
        duty_command = c.command(x)
        holding = (duty_command>=c.maximum and error>0.) or (duty_command<=0. and error<0.)
        integ,lp1,lp2 = x[self.cap_end:self.edge_begin]
        derivative = np.empty_like(x)
        if c.buck:
            derivative[0] = (sw-output-c.dcr*x[0])/c.L
        else:
            derivative[0] = (c.bus-(c.rin+c.dcr)*x[0]-sw)/c.L
        derivative[1:self.cap_end] = c.inverse_esr*(output-x[1:self.cap_end])/c.caps
        derivative[self.cap_end:self.edge_begin] = [
            0. if holding or t<c.enable_time else c.kp*error,
            c.pole*(integ+c.kzero*error-lp1),c.pole2*(lp1-lp2)]
        derivative[self.edge_begin:] = [
            (drain-channel+_diode(-vds,.8)-body_cap)/self.coss,
            (diode_v-junction)/(_JUNCTION_SERIES*self.cj),body_cap/self.cj,
            (command-gate)/self.tau]
        return derivative

    def run(self, end_s, cancelled, *, output_bank=None, current_sense=None, progress=None):
        c = self.control
        cycles = math.ceil(end_s/c.T-1e-8)
        if cycles>10000:
            raise ValueError('有限边沿启动观察周期超过计算范围')
        x = self._initial()
        starting = self.flow(x,0.)[0]*(1-_OUTPUT_BYPASS*self.load_conductance(0.))
        time, volt, devices = [], [], []
        limited = dcm = 0
        near_zero = False

        def integrate(a,b,state,begin,finish=None,event=None):
            nonlocal near_zero
            if b<=a:
                return a,state,False
            slope = 0. if finish is None else (finish-begin)/(b-a)
            result = solve_ivp(lambda t,z:self.rhs(t,z,begin+slope*(t-a)),(a,b),state,
                               method='BDF',jac=self.jacobian,
                               rtol=_RELATIVE_TOLERANCE,atol=2e-9,max_step=c.T/12,
                               dense_output=not self.load_step or b>=self.record_from_s,events=event)
            if not result.success:
                raise ValueError('有限边沿启动积分失败')
            t_end = float(result.t[-1])
            if self.load_step:
                near_zero |= bool(np.any(result.y[0]<=0.))
                if t_end<self.record_from_s:
                    return t_end,result.y[:,-1],result.status==1
            regular = np.linspace(a,t_end,max(2,math.ceil((t_end-a)/c.T*64)))
            nodes = np.unique(np.r_[result.t,regular])
            if time:
                nodes = nodes[nodes>time[-1]]
            if self.load_step:
                # The BDF solver already supplies states at its accepted
                # times. Interpolate only the supplemental scheduled samples.
                at = np.searchsorted(result.t,nodes)
                accepted = result.t[at]==nodes
                states = np.empty((len(nodes),len(state)))
                states[accepted] = result.y[:,at[accepted]].T
                if np.any(~accepted):
                    states[~accepted] = result.sol(nodes[~accepted]).T
                time.extend(nodes.tolist())
                volt.extend(self.load_port_voltage(nodes,states).tolist())
                return t_end,result.y[:,-1],result.status==1
            states = result.sol(nodes).T
            if np.any(states[:,0]<=0.):
                if not c.buck:
                    raise ValueError('Boost 有限边沿启动进入断续导通，须另行核对')
                near_zero = True
            for t,z in zip(nodes,states):
                vcap,drain,switch_v,diode_v,channel = self.flow(z,t)
                volt.append(vcap*(1-_OUTPUT_BYPASS*self.load_conductance(t)))
                blocking_voltage = float(z[self.edge_begin])*(-1 if c.buck else 1)
                devices.append((float(z[0]),channel,_diode(diode_v,c.vd),blocking_voltage,-diode_v))
                time.append(float(t))
                if output_bank is not None and t>=output_bank['record_from_s']:
                    current = (vcap-z[1:self.cap_end])*c.inverse_esr
                    output_bank['time_s'].append(float(t))
                    output_bank['voltage_V'].append(vcap)
                    output_bank['switch_V'].append(switch_v)
                    output_bank['capacitor_A'].append(current)
                if current_sense is not None:
                    current_sense['sense_V'].append(c.rs*drain)
                    current_sense['gate_command'].append(begin+slope*(t-a))
            return t_end,result.y[:,-1],result.status==1

        for k in range(cycles):
            if cancelled():
                raise CalculationCancelled()
            if progress and k%max(1,cycles//20)==0:
                progress(f'独立开关时域计算 · {k/cycles:.0%}')
            start = k*c.T
            stop = min(end_s,start+c.T)
            near_zero = False
            rise = start+self.delay+_CLOCK_RISE_HALF
            if c.command(x)<=0. or start<c.enable_time or rise>=stop:
                _,x,_ = integrate(start,stop,x,0.)
                if self.load_step and near_zero:
                    dcm += 1
                continue
            _,x,_ = integrate(start,rise,x,0.)
            end_rise = min(stop,rise+_GATE_RISE)
            _,x,_ = integrate(rise,end_rise,x,0.,(end_rise-rise)/_GATE_RISE)

            def comparator(t,z):
                age = t-start
                if self.load_step and age<c.blanking-1e-15:
                    return -1.
                sense = c.rs*self.flow(z,t)[1]
                command = min(c.maximum,max(0.,c.command(z)))
                modulation = sense+c.slope*age if c.pcm else c.vm*age/c.T
                normal = modulation-command if age>=c.on_min-1e-15 else -1.
                protect = sense+c.limit_slope*age-c.cs_limit if age>=c.blanking-1e-15 else -1.
                return max(normal,protect)

            comparator.direction = 1
            comparator.terminal = True
            trip,x,hit = integrate(end_rise,min(stop,start+c.hard_stop),x,1.,event=comparator)
            if hit and c.rs*self.flow(x,trip)[1]+c.limit_slope*(trip-start)>=c.cs_limit-1e-7:
                limited += 1
            fall = min(stop,trip+self.delay)
            _,x,_ = integrate(trip,fall,x,1.)
            end_fall = min(stop,fall+_GATE_RISE)
            _,x,_ = integrate(fall,end_fall,x,1.,1.-(end_fall-fall)/_GATE_RISE)
            _,x,_ = integrate(end_fall,stop,x,0.)
            if near_zero:
                dcm += 1
        return np.asarray(time),np.asarray(volt),limited,dcm,starting,devices


class FiniteBoostStartup(_FiniteStartup):
    def __init__(self,control,p,ctrl,*,load_step=False):
        super().__init__(control,p,ctrl)
        self.load_step = load_step
        if load_step:
            self.record_from_s = max(0.,control.edges[0][0]-.004)
            self.identity = np.eye(self.edge_begin+4)
            self.jacobian = self._load_jacobian
            if len(control.edges)==2:
                first,last = (edge for edge,_ in control.edges)
                if last-first>=2*control.slew:
                    self.load_plateaus = (first,last,control.conductance(first),
                                          control.conductance((first+control.slew+last)/2),
                                          control.conductance(last+2*control.slew))

    def flow(self, x, t=0.):
        c = self.control
        i, v_cap = x[0], x[1:self.cap_end]
        vds,junction,_,gate = x[self.edge_begin:]
        r_output = 1/(c.gcap+self.load_conductance(t)) if self.load_step else self.r_output
        base_v = float(c.inverse_esr@v_cap)*r_output
        # The rectifier terminal current includes its 0.1 Ω series Cj branch.
        rectifier = _rectifier(c.rs+r_output,vds+c.rs*i-base_v,c.vd,
                              -junction/_JUNCTION_SERIES,1/_JUNCTION_SERIES)
        drain = i-rectifier
        sw = vds+c.rs*drain
        output = base_v+r_output*rectifier
        return output,drain,sw,sw-output,self.channel(vds,gate)

    def load_port_voltage(self,time,states):
        """Evaluate the same rectifier/output equations over saved step samples."""
        c = self.control
        fraction = c.low+sum(delta*np.clip((time-edge)/c.slew,0.,1.) for edge,delta in c.edges)
        load = fraction/(c.R+c.rout*fraction)
        r_output = 1/(c.gcap+load)
        base_v = (states[:,1:self.cap_end]@c.inverse_esr)*r_output
        vds,junction = states[:,self.edge_begin:self.edge_begin+2].T
        open_voltage = vds+c.rs*states[:,0]-base_v
        resistance = c.rs+r_output
        inverse_jr = 1/_JUNCTION_SERIES
        off_g,on_g = inverse_jr+_DIODE_OFF,inverse_jr+_DIODE_ON
        low = open_voltage*off_g-junction/_JUNCTION_SERIES
        off_current = low/(1+resistance*off_g)
        high = low+(open_voltage-c.vd)*(_DIODE_ON-_DIODE_OFF)
        on_current = high/(1+resistance*on_g)
        rectifier = np.where(open_voltage-resistance*off_current<=c.vd,off_current,on_current)
        return (base_v+r_output*rectifier)*(1-_OUTPUT_BYPASS*load)

    def _initial(self):
        c = self.control
        if self.load_step:
            # The slow ramp starts with the low load already applied, before
            # enable. The passive diode path determines the DC prebias.
            load = self.load_conductance(0.)
            current = (c.bus-c.vd)/(1/load+c.rin+c.dcr+.001)
            voltage = current/load
            lead = c.kzero*c.error(0.,voltage)
            state = np.r_[current,np.full(self.cap_end-1,voltage),0.,lead,lead]
        else:
            state = c.initial()
        junction = c.vd+.001*state[0]
        vds = state[1]+junction
        return np.r_[state,vds,junction,vds,0.]

    def _load_jacobian(self,t,x):
        """Local derivatives for the CCM/DCM network with a time-varying load."""
        c = self.control
        ident = self.identity
        e_l = ident[0]
        e_s,e_j,e_b,e_g = ident[self.edge_begin:]
        e_integ,e_lp1,e_lp2 = ident[self.cap_end:self.edge_begin]
        vds,_,_,gate = x[self.edge_begin:]
        output,_,_,diode_v,_ = self.flow(x,t)
        r_output = 1/(c.gcap+self.load_conductance(t))
        base_gradient = r_output*(c.inverse_esr@ident[1:self.cap_end])
        inverse_jr = 1/_JUNCTION_SERIES
        diode_g = _DIODE_ON if diode_v>c.vd else _DIODE_OFF
        combined_g = diode_g+inverse_jr
        d_rectifier = (combined_g*(e_s+c.rs*e_l-base_gradient)-inverse_jr*e_j)
        d_rectifier /= 1.+(c.rs+r_output)*combined_g
        d_drain = e_l-d_rectifier
        d_sw = e_s+c.rs*d_drain
        d_output = base_gradient+r_output*d_rectifier
        drive = max(0.,min(1.,(gate-.3)/.4))
        conduction = math.exp(self.log_off+self.log_swing*drive**2*(3-2*drive))
        d_channel = (_GMIN+conduction)*e_s
        d_channel += conduction*self.log_swing*15*drive*(1-drive)*vds*e_g
        d_body = -(_DIODE_ON if -vds>.8 else _DIODE_OFF)*e_s
        d_body_c = (e_s-e_b)*inverse_jr
        d_error = -c.H*d_output
        error,command = c.error(t,output),c.command(x)
        clamped = (command>=c.maximum and error>0.) or (command<=0. and error<0.)
        rows = np.empty_like(ident)
        rows[0] = (-(c.rin+c.dcr)*e_l-d_sw)/c.L
        rows[1:self.cap_end] = ((c.inverse_esr/c.caps)[:,None]*
                                (d_output-ident[1:self.cap_end]))
        rows[self.cap_end] = 0. if clamped or t<c.enable_time else c.kp*d_error
        rows[self.cap_end+1] = c.pole*(e_integ+c.kzero*d_error-e_lp1)
        rows[self.cap_end+2] = c.pole2*(e_lp1-e_lp2)
        rows[self.edge_begin:] = [
            (d_drain-d_channel+d_body-d_body_c)/self.coss,
            (d_sw-d_output-e_j)*inverse_jr/self.cj,
            d_body_c/self.cj,
            -e_g/self.tau]
        return rows


class FiniteBuckStartup(_FiniteStartup):
    def __init__(self,control,p,ctrl):
        super().__init__(control,p,ctrl)
        self.identity = np.eye(self.edge_begin+4)
        self.jacobian = self._jacobian

    def flow(self, x, t=0.):
        c = self.control
        i, v_cap = x[0], x[1:self.cap_end]
        vsd,junction,_,gate = x[self.edge_begin:]
        r_source = c.rin+c.rs
        diode_open_voltage = vsd+r_source*i-c.bus
        rectifier = _rectifier(r_source,diode_open_voltage,c.vd,
                              -junction/_JUNCTION_SERIES,1/_JUNCTION_SERIES)
        drain = i-rectifier
        sw = c.bus-r_source*drain-vsd
        output = (float(c.inverse_esr@v_cap)+i)*self.r_output
        return output,drain,sw,-sw,self.channel(vsd,gate)

    def _initial(self):
        state = self.control.initial()
        vsd = self.control.bus-state[1]
        return np.r_[state,vsd,-state[1],vsd,0.]

    def _jacobian(self,t,x):
        """Exact local derivatives of the stiff switch and diode branches."""
        c = self.control
        ident = self.identity
        e_l = ident[0]
        e_s,e_j,e_b,e_g = ident[self.edge_begin:]
        e_integ,e_lp1,e_lp2 = ident[self.cap_end:self.edge_begin]
        vsd,_,_,gate = x[self.edge_begin:]
        output,_,_,diode_v,_ = self.flow(x)
        source_r = c.rin+c.rs
        inverse_jr = 1/_JUNCTION_SERIES
        diode_g = _DIODE_ON if diode_v>c.vd else _DIODE_OFF
        combined_g = diode_g+inverse_jr
        d_rectifier = (combined_g*(e_s+source_r*e_l)-inverse_jr*e_j)/(1+source_r*combined_g)
        d_drain = e_l-d_rectifier
        d_sw = -source_r*d_drain-e_s
        d_output = self.r_output*(e_l+c.inverse_esr@ident[1:self.cap_end])
        drive = max(0.,min(1.,(gate-.3)/.4))
        conduction = math.exp(self.log_off+self.log_swing*drive**2*(3-2*drive))
        d_channel = (_GMIN+conduction)*e_s
        d_channel += conduction*self.log_swing*15*drive*(1-drive)*vsd*e_g
        d_body = -(_DIODE_ON if -vsd>.8 else _DIODE_OFF)*e_s
        d_body_c = (e_s-e_b)*inverse_jr
        d_error = -c.H*d_output
        error, command = c.error(t,output), c.command(x)
        clamped = (command>=c.maximum and error>0.) or (command<=0. and error<0.)
        rows = np.empty_like(ident)
        rows[0] = (d_sw-d_output-c.dcr*e_l)/c.L
        rows[1:self.cap_end] = ((c.inverse_esr/c.caps)[:,None]*
                                (d_output-ident[1:self.cap_end]))
        rows[self.cap_end] = 0. if clamped or t<c.enable_time else c.kp*d_error
        rows[self.cap_end+1] = c.pole*(e_integ+c.kzero*d_error-e_lp1)
        rows[self.cap_end+2] = c.pole2*(e_lp1-e_lp2)
        rows[self.edge_begin:] = [
            (d_drain-d_channel+d_body-d_body_c)/self.coss,
            (-d_sw-e_j)*inverse_jr/self.cj,
            d_body_c/self.cj,
            -e_g/self.tau]
        return rows
