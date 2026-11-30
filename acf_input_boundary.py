"""Independent input capacitor and blocking-diode metrology for ACF."""

import numpy as np
from scipy.integrate import solve_ivp
from scipy.optimize import root

from capacitor_banks import bank
from capacitor_impedance import bank_uses_curves


def predict(p, op, settings, *, cancelled=lambda:False):
    """Drive the fixed native input boundary with a solved design winding period.

    Includes the unilateral 1 mΩ GPWR_DIODE conductance (or its stated
    bypass) and fixed C+ESR branches. Its diode junction displacement and
    reverse leakage are negligible in this slow input port measurement.
    """
    from calculation_scheduler import CalculationCancelled

    solution = op.get('acf_solution')
    if not solution or not op.get('acf_model',{}).get('current_mesh_verified'):
        return dict(available=False, reason='缺少经网格校核的正激周期绕组电流')
    if settings.get('frequency_hz') and not np.isclose(settings['frequency_hz'],p['f_sw']):
        return dict(available=False, reason='仿真频率与周期计算不同')
    caps = bank(p,'input')
    if (bank_uses_curves(caps) or any(c['ESR']<=0. for c in caps)
            or (settings.get('include_cap_esl') and any(c['ESL']>0. for c in caps))):
        return dict(available=False, reason='输入边界需要固定 C、正值 ESR 且不启用 ESL')
    cap_values = np.array([c['C'] for c in caps])
    branch_g = np.array([1/c['ESR'] for c in caps])
    g_total = np.sum(branch_g)
    blocking = bool(p.get('d_in_enable'))
    source_r = .001 if blocking else 1e-6
    source_g = 1/source_r
    source_zero = p['V_in']-(p['Vf_din'] if blocking else 0.)
    t = np.asarray(solution['t'])
    demand = np.asarray(solution['i_primary'])
    period = float(t[-1])

    def rates(state, load):
        weighted = branch_g @ state
        opened = (weighted-load)/g_total
        bus = (weighted-load+source_g*source_zero)/(g_total+source_g)
        if blocking:
            bus = np.where(opened <= source_zero,bus,opened)
        factor = branch_g[:,None] if state.ndim==2 else branch_g
        return (bus-state)*factor, bus

    def propagate(start, trace=False):
        if cancelled():
            raise CalculationCancelled()
        integration = solve_ivp(lambda ts,y:rates(y,np.interp(ts,t,demand))[0]/cap_values,
                                (0.,period),start,max_step=period/512,method='Radau',
                                atol=1e-10,rtol=1e-8,t_eval=t if trace else [period])
        if not integration.success:
            raise ValueError('正激输入电容周期积分未收敛')
        return integration.y

    def residual(start):
        return (propagate(start)[:,-1]-start)*cap_values/period

    initial = root(residual,np.full(len(caps),source_zero-source_r*np.mean(demand))).x
    closure = float(np.max(np.abs(residual(initial))))
    if not np.isfinite(closure) or closure>1e-5:
        return dict(available=False, reason='正激输入电容周期净电荷未闭合')
    states = propagate(initial,True)
    currents, bus = rates(states,demand)
    conduction = demand + np.sum(currents,axis=0)
    rms = lambda values: np.sqrt(np.trapezoid(values**2,t,axis=-1)/period)
    return dict(available=True, source_resistance_ohm=source_r, charge_residual_eq_A=closure,
                cap_rms_A=rms(currents).tolist(), cap_bus_peak_V=float(np.max(np.abs(bus))),
                input_diode_rms_A=float(rms(conduction)), input_diode_peak_A=float(np.max(conduction)),
                input_diode_reverse_V=float(max(0.,np.max(bus)-p['V_in'])),
                method='设计原边周期电流、仿真输入防反管与固定电容 C/ESR 的周期电荷平衡')
