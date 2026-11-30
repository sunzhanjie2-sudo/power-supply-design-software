"""Independent CCM Boost periodic solution with finite commutation and output ESL.

The power-stage boundaries match the reference behavior deck: a stiff input,
a resistive load, a smoothly controlled switch, fixed device capacitances
when enabled, and parallel series-RLC capacitors. The feedback setpoint
determines pulse width; neither RAW data nor measured duty enters the solve.
"""

import math

import numpy as np
from scipy.integrate import solve_ivp
from scipy.optimize import root

from calculation_scheduler import check_calculation_cancelled


_GATE_RISE = 5e-9
_GMIN = 1e-12
_DIODE_OFF = 1e-10 + 1e-12
_DIODE_ON = 1000. + 1e-12
_JUNCTION_SERIES = .1
CAP_PARALLEL_RATIO = 1e-6  # Match the regularization of LTspice Rser/Lser capacitors.
METHOD = 'boost-ccm-commutation-rlc-1'


def _diode(v, knee):
    return _DIODE_OFF*v + (_DIODE_ON-_DIODE_OFF)*max(0.,v-knee)


def _rectifier(z, a, knee, j_offset=0., j_conductance=0.):
    """Solve j=I_d(a-z*j) plus a series junction-capacitor current."""
    low = a*(j_conductance+_DIODE_OFF) + j_offset
    low_current = low/(1+z*(j_conductance+_DIODE_OFF))
    if (a-z*low_current)<=knee:
        return low_current
    high = low + (a-knee)*(_DIODE_ON-_DIODE_OFF)
    return high/(1+z*(j_conductance+_DIODE_ON))


class _Boost:
    def __init__(self,p,op):
        from capacitor_banks import bank
        from capacitor_impedance import bank_uses_curves

        if p['topology']!='BOOST' or op['mode']!='CCM' or p.get('d_in_enable') or p.get('d_out_enable'):
            raise ValueError('Boost 有限边沿目前只覆盖 CCM、无额外输入及输出串联二极管的工况')
        self.p,self.op = p,op
        self.period = 1./op['f_sw']
        self.load = p['V_out']**2/p['P_out']
        self.dcr = op['niso_model']['dcr']
        self.source_resistor = p['Rs']
        self.log_on = -math.log(p['Rds_on'])
        self.log_off = math.log(1e-9)
        self.knee = p['Vf_diode']
        settings = p['spice_config']
        dynamic = bool(settings.get('niso_edge_model'))
        self.coss = p['Coss'] if dynamic else 0.
        self.cj = float(settings.get('diode_cj_pf',20.))*1e-12 if dynamic else 0.
        self.gate_tau = (p['Qg']/p['Vgs']*float(settings.get('driver_resistance',2.))
                         if dynamic else 0.)
        if dynamic and min(self.coss,self.cj,self.gate_tau)<=0:
            raise ValueError('常数器件边沿需要正的 Coss、Cj 和等效栅极充电时间')
        caps = bank(p)
        if bank_uses_curves(caps):
            raise ValueError('Boost 有限边沿目前使用固定 C/ESR/ESL 参数')
        self.c,self.r,self.l = np.asarray([(k['C'],k['ESR'],k['ESL']) for k in caps],float).T
        self.inductive = self.l>0.
        self.direct = ~self.inductive
        if not np.any(self.inductive) or np.any(self.r[self.direct]<=0.):
            raise ValueError('Boost 有限边沿需启用非零 ESL，无串联电感的支路须有正 ESR')
        self.count = len(caps)
        self.output_node = 1+self.count+int(np.sum(self.inductive))
        self.edge_start = self.output_node+1
        self.c_parallel = float(np.sum(self.c[self.inductive]))*CAP_PARALLEL_RATIO

    def _gate_g(self,g):
        ratio=max(0.,min(1.,(g-.3)/.4))
        return _GMIN+math.exp(self.log_off+(self.log_on-self.log_off)*ratio**2*(3-2*ratio))

    def _flows(self,x,command):
        il = x[0]
        v_cap = x[1:1+self.count]
        current_esl = x[1+self.count:self.output_node]
        out = x[self.output_node]
        resistance = self.source_resistor
        if self.coss:
            vds,junction,body_junction,gate = x[self.edge_start:self.edge_start+4]
            g = self._gate_g(gate)
            a = vds+resistance*il-out
            rect = _rectifier(resistance,a,self.knee,-junction/_JUNCTION_SERIES,1./_JUNCTION_SERIES)
            switch_total = il-rect
            v_sw = vds+resistance*switch_total
            body_c = (vds-body_junction)/_JUNCTION_SERIES
            mos = g*vds
            diode_v = v_sw-out
            rates = ((switch_total-mos+_diode(-vds,.8)-body_c)/self.coss,
                     (diode_v-junction)/(_JUNCTION_SERIES*self.cj),body_c/self.cj,
                     (command-gate)/self.gate_tau)
        else:
            g = self._gate_g(command)+_DIODE_OFF
            # This below-CCM-current-independent conductance elimination is
            # written in normalized voltages to avoid ~1/G cancellation.
            switch_z = resistance+1./g
            a = switch_z*il-out
            rect = _rectifier(switch_z,a,self.knee)
            active = (a-switch_z*rect)>self.knee
            slope = _DIODE_ON if active else _DIODE_OFF
            fixed = (slope-_DIODE_OFF)*self.knee
            switch_total = (il+slope*out+fixed)/(1.+slope*switch_z)
            vds = switch_total/g
            v_sw = vds+resistance*switch_total
            mos = (g-_DIODE_OFF)*vds
            rates = ()
        current = np.empty(self.count)
        current[self.inductive] = current_esl
        current[self.direct] = (out-v_cap[self.direct])/self.r[self.direct]
        rates_esl = (out-v_cap[self.inductive]-self.r[self.inductive]*current_esl)/self.l[self.inductive]
        cap_rate = (rect-np.sum(current)-out/self.load)/self.c_parallel
        return (out,rect,mos,vds,v_sw,current,rates_esl,cap_rate,rates)

    def _rhs(self,x,command):
        out,_,_,_,sw,i_cap,esl,cap_rate,rates = self._flows(x,command)
        l_rate = (self.p['V_in']-self.dcr*x[0]-sw)/self.p['L']
        return np.r_[l_rate,i_cap/self.c,esl,cap_rate,rates,out]

    def _period(self,x,duty,*,save=False):
        stop = duty*self.period
        if not _GATE_RISE<stop<self.period-_GATE_RISE:
            raise ValueError('Boost 导通时间不能形成两段独立边沿')
        segments = ((0.,_GATE_RISE,0.,1.),(_GATE_RISE,stop,1.,1.),
                    (stop,stop+_GATE_RISE,1.,0.),(stop+_GATE_RISE,self.period,0.,0.))
        x = np.r_[x,0.]
        pieces = []
        for start,end,begin,finish in segments:
            slope = (finish-begin)/(end-start)

            def rhs(t,y):
                return self._rhs(y,begin+(t-start)*slope)

            result = solve_ivp(rhs,(start,end),x,method='BDF',rtol=4e-8,atol=2e-10,
                               dense_output=save)
            if not result.success:
                raise ValueError('Boost 有限边沿周期积分未完成')
            x = result.y[:,-1]
            if save:
                pieces.append((result,begin,slope))
        return x[:-1],x[-1]/self.period,pieces

    def solve(self):
        check_calculation_cancelled()
        op = self.op
        il = op['I_L_min']
        seed = np.r_[il,np.full(self.count,self.p['V_out']),np.zeros(np.sum(self.inductive)),self.p['V_out']]
        if self.coss:
            v_sw = self.p['V_out']+self.knee
            seed = np.r_[seed,v_sw,self.knee,v_sw,0.]
        scales = np.r_[max(1.,il),np.full(self.count,.1),np.ones(len(seed)-1-self.count)]
        fixed_d = op['D']
        initial = np.r_[seed/scales,0.]

        def residual(x):
            check_calculation_cancelled()
            state = x[:-1]*scales
            duty = fixed_d+.01*x[-1]
            end,mean,_ = self._period(state,duty)
            return np.r_[(end-state)/scales,(mean-self.p['V_out'])*10]

        solved = root(residual,initial,method='hybr',options=dict(xtol=2e-7,eps=1e-9,maxfev=60))
        closure = float(np.max(np.abs(residual(solved.x))))
        if closure>3e-5:
            raise ValueError(f'Boost 有限边沿周期或平均输出未闭合（残差 {closure:.3g}）')
        duty = fixed_d+.01*solved.x[-1]
        _,mean,pieces = self._period(solved.x[:-1]*scales,duty,save=True)
        return self.result(pieces,duty,mean,closure)

    def result(self,pieces,duty,mean,closure):
        arrays = []
        for solution,level,slope in pieces:
            # Preserve adaptive edge samples. A uniform grid is supplemental
            # for phase and RMS calculations, never a substitute for peaks.
            time = np.unique(np.r_[solution.t,np.linspace(solution.t[0],solution.t[-1],1025)])
            state = solution.sol(time)
            commands = level+(time-time[0])*slope
            def signals(x,command):
                out,rect,mos,vds,sw,current,_,cap_rate,_ = self._flows(x,command)
                current = current + (self.c * self.inductive * CAP_PARALLEL_RATIO) * cap_rate
                return np.r_[out,rect,x[0]-rect,vds,out-sw,mos,current]
            trace = np.asarray([signals(x,command) for x,command in zip(state.T,commands)])
            arrays.append(np.column_stack((time,state[0],trace)))
        out = np.concatenate([a[:-1] for a in arrays[:-1]]+[arrays[-1]])
        t,il,voltage,rect,switch,vds,reverse,mos = out[:,:8].T
        branch = out[:,8:]
        if np.min(il)<=0. or np.min(vds)<-.8 or not np.isfinite(out).all():
            raise ValueError('Boost 有限边沿结果超出连续电流或体二极管有效边界')
        def stats(y):
            mean = np.trapezoid(y,t,axis=0)/self.period
            rms = np.sqrt(np.trapezoid(y*y,t,axis=0)/self.period)
            return dict(average=float(mean),rms=float(rms),peak=float(np.max(y)))

        branch_mean = np.trapezoid(branch,t,axis=0)/self.period
        branch_rms = np.sqrt(np.trapezoid((branch-branch_mean)**2,t,axis=0)/self.period)
        diode_conduction = np.array([_diode(-v,self.knee) for v in reverse])
        metrics = dict(ripple_pp=float(np.ptp(voltage)),vds_peak=float(np.max(vds)),diode_reverse=float(np.max(reverse)),
                       diode=stats(rect),diode_conduction=stats(diode_conduction),switch=stats(switch),
                       mos_channel=stats(mos),capacitor_rms_A=branch_rms.tolist())
        # Same time origin as V(gate_cmd) at its rising midpoint. Retain
        # the actual last half-rise using the preceding period's samples.
        phase = np.mod(t[:-1]-.5*_GATE_RISE,self.period)
        order = np.argsort(phase)
        phase = phase[order]
        wave = np.column_stack((il,voltage,rect,switch,vds))[:-1][order]
        first = wave[-1]+(wave[0]-wave[-1])*(self.period-phase[-1])/(self.period+phase[0]-phase[-1])
        if phase[0]>0:
            phase, wave = np.r_[0.,phase],np.vstack((first,wave))
        phase,wave = np.r_[phase,self.period],np.vstack((wave,wave[0]))
        return dict(t=phase,iL=wave[:,0],vout=wave[:,1],i_d=wave[:,2],i_sw=wave[:,3],v_sw=wave[:,4],
                    duty=float(duty),mean_V=mean,closure=closure,parallel_capacitance_F=self.c_parallel,
                    method=METHOD,**metrics)


def solve(p,op):
    """Return steady traces without using any simulator values."""
    return _Boost(p,op).solve()
