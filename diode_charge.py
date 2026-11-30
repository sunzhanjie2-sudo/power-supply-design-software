"""Charge-conserving SPICE junction model for a series recovery fixture.

Voltages and currents are positive from anode to cathode. Parameters are
defined at the fixture temperature. An explicitly specified breakdown current
adds the nominal-temperature avalanche branch of the native diode model.
"""

from dataclasses import dataclass
import math

import numpy as np
from scipy.integrate import solve_ivp
from scipy.optimize import brentq


@dataclass(frozen=True)
class DiodeJunction:
    saturation_A: float
    ideality: float
    series_ohm: float
    transit_s: float
    junction_F: float
    grading: float
    potential_V: float = 1.
    forward_coefficient: float = .5
    temperature_C: float = 27.
    breakdown_V: float | None = None
    recombination_A: float = 0.
    recombination_ideality: float = 2.
    high_injection_A: float | None = None
    breakdown_current_A: float | None = None
    breakdown_ideality: float = 1.

    def __post_init__(self):
        values = (value for value in vars(self).values() if value is not None)
        if not all(math.isfinite(value) for value in values):
            raise ValueError('二极管电荷模型需要有限参数')
        if min(self.saturation_A,self.ideality,self.junction_F,self.potential_V,self.recombination_ideality)<=0:
            raise ValueError('IS、N、CJO、VJ 和 NR 须为正')
        if min(self.series_ohm,self.transit_s,self.recombination_A)<0 or self.temperature_C<=-273.15:
            raise ValueError('RS、TT、ISR 须为非负，温度须高于绝对零度')
        if not 0 <= self.grading < 1 or not 0 <= self.forward_coefficient < 1:
            raise ValueError('M 和 FC 须满足 0 ≤ 值 < 1')
        if self.breakdown_V is not None and self.breakdown_V <= 0:
            raise ValueError('反向击穿电压须为正')
        if self.breakdown_current_A is not None and (self.breakdown_V is None or self.breakdown_current_A <= 0.):
            raise ValueError('反向击穿电流需要正的 IBV 和 BV')
        if self.breakdown_ideality <= 0.:
            raise ValueError('反向击穿系数 NBV 须为正')
        if self.high_injection_A is not None and self.high_injection_A <= 0:
            raise ValueError('高注入拐点电流须为正')

    @property
    def thermal_scale_V(self):
        return self.ideality * 8.617333262e-5 * (self.temperature_C + 273.15)

    @property
    def avalanche_supported(self):
        return self.breakdown_current_A is not None

    @property
    def unsupported_breakdown_V(self):
        return None if self.avalanche_supported else self.breakdown_V

    @property
    def avalanche_scale_V(self):
        return self.thermal_scale_V * self.breakdown_ideality / self.ideality

    def _avalanche(self, voltage_V):
        scale = self.avalanche_scale_V
        exponent = (-np.asarray(voltage_V) - self.breakdown_V) / scale
        safe = np.minimum(exponent, 60.)
        magnitude = self.breakdown_current_A * np.exp(safe)
        return -magnitude * (1. + np.maximum(exponent - safe, 0.)), magnitude / scale

    def avalanche_current(self, voltage_V):
        """Intrinsic avalanche current, negative from anode to cathode."""
        if not self.avalanche_supported:
            return np.zeros_like(voltage_V, dtype=float)
        return self._avalanche(voltage_V)[0]

    @staticmethod
    def _exponential(voltage, scale, saturation):
        exponent = voltage / scale
        # Linear continuation far above the normal current domain keeps
        # implicit solver trial points finite. Valid solutions are checked.
        safe = np.minimum(exponent, 60.)
        tail = np.maximum(exponent - safe, 0.)
        return saturation * (np.expm1(safe) + np.exp(safe) * tail), saturation/scale * np.exp(safe)

    def _forward(self, voltage_V):
        voltage = np.asarray(voltage_V)
        current, slope = self._exponential(voltage,self.thermal_scale_V,self.saturation_A)
        if self.high_injection_A is not None:
            # Match the LTspice vendor-card convention, verified by the
            # intrinsic diode's forward DC current at constrained Vj.
            ratio = np.maximum(current,0.)/self.high_injection_A
            root = np.sqrt(1.+ratio)
            slope = slope*(1.+.5*ratio)/((1.+ratio)*root)
            current = current/root
        if self.recombination_A:
            scale = self.thermal_scale_V * (self.recombination_ideality/self.ideality)
            recombination, gradient = self._exponential(voltage,scale,self.recombination_A)
            current += recombination
            slope += gradient
        return current, slope

    def _charge_driving_current(self, voltage_V):
        current, slope = self._forward(voltage_V)
        if self.avalanche_supported:
            avalanche, gradient = self._avalanche(voltage_V)
            current += avalanche
            slope += gradient
        return current, slope

    def conduction(self, voltage_V):
        return self._charge_driving_current(voltage_V)[0]

    def depletion_capacitance(self, voltage_V):
        u = np.asarray(voltage_V) / self.potential_V
        fc, m = self.forward_coefficient, self.grading
        base = 1. - np.minimum(u, fc)
        low = self.junction_F * base ** (-m)
        return low + self.junction_F * m * np.maximum(u - fc, 0.) / (1. - fc) ** (1. + m)

    def depletion_charge(self, voltage_V):
        u = np.asarray(voltage_V) / self.potential_V
        fc, m = self.forward_coefficient, self.grading
        lower = -np.expm1((1. - m) * np.log1p(-np.minimum(u, fc))) / (1. - m)
        above = np.maximum(u - fc, 0.)
        upper = above / (1. - fc) ** m + m * above ** 2 / (2. * (1. - fc) ** (1. + m))
        return self.junction_F * self.potential_V * (lower + upper)

    def stored_charge(self, voltage_V):
        return self.transit_s * self.conduction(voltage_V)

    def diffusion_capacitance(self, voltage_V):
        return self.transit_s*self._charge_driving_current(voltage_V)[1]

    def conduction_and_capacitances(self, voltage_V):
        """Return signed DC current, storage capacitance and depletion capacitance."""
        # Native LTspice AC checks show Cdiff = TT*dIdc/dV, including
        # the reverse breakdown conductance. Do not add a second capacitor.
        conduction, slope = self._charge_driving_current(voltage_V)
        return conduction, self.transit_s*slope, self.depletion_capacitance(voltage_V)

    def current_split(self, junction_V, terminal_A):
        conducted,diffusion,depletion = self.conduction_and_capacitances(junction_V)
        voltage_rate = (terminal_A - conducted) / (diffusion + depletion)
        return conducted, diffusion * voltage_rate, depletion * voltage_rate

    def check_solution(self, junction_V):
        if np.max(junction_V) >= 60. * self.thermal_scale_V:
            raise ValueError('二极管电荷夹具超出正向指数模型范围')
        if self.unsupported_breakdown_V is not None and np.min(junction_V) <= -self.unsupported_breakdown_V:
            raise ValueError('二极管电荷夹具进入反向击穿，当前模型范围不覆盖')
        if self.avalanche_supported and np.min(junction_V) <= -self.breakdown_V - 60. * self.avalanche_scale_V:
            raise ValueError('二极管电荷夹具超出反向击穿指数模型范围')


def series_recovery(model, stimulus, leakage_H, source_ohm, *, sample_s=1e-9):
    """Integrate a PWL source driving leakage L, loop resistance and the diode.

    ``stimulus`` contains [time_s, source_V] pairs starting at zero. The
    initial branch current and junction voltage are the DC solution at the
    first point. The return separates junction currents and signed charges.
    """
    points = np.asarray(stimulus, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2:
        raise ValueError('恢复激励需要 [时间, 电压] 两列')
    t, v = points.T
    if len(t) < 2 or t[0] != 0. or np.any(np.diff(t) <= 0.) or not np.all(np.isfinite(np.r_[t, v])):
        raise ValueError('恢复激励须从零开始，包含至少两个严格递增的有限时间点')
    resistance = source_ohm + model.series_ohm
    finite = all(math.isfinite(x) for x in (leakage_H, source_ohm, sample_s))
    if not finite or min(leakage_H, resistance, sample_s) <= 0. or source_ohm < 0.:
        raise ValueError('恢复夹具需要正的泄漏电感、总串联电阻和采样步长')
    initial_v = brentq(lambda junction: junction + resistance * model.conduction(junction) - v[0],
                       min(v[0], 0.) - 1., max(v[0], 0.) + 1.)
    model.check_solution(initial_v)
    state = np.array([float(model.conduction(initial_v)), initial_v])
    time = [t[:1]]
    samples = [state[:, None]]

    def breakdown(_time, state):
        return state[1] + model.unsupported_breakdown_V

    breakdown.terminal = True
    breakdown.direction = -1
    events = breakdown if model.unsupported_breakdown_V is not None else None
    for start, stop, before, after in zip(t, t[1:], v, v[1:]):
        slew = (after - before) / (stop - start)

        def rhs(now, state):
            current, voltage = state
            conduction,diffusion,depletion = model.conduction_and_capacitances(voltage)
            return ((before + slew * (now - start) - resistance * current - voltage) / leakage_H,
                    (current - conduction) / (diffusion+depletion))

        grid = np.linspace(start, stop, int(math.ceil((stop - start) / sample_s)) + 1)[1:]
        solution = solve_ivp(rhs, (start, stop), state, method='Radau', t_eval=grid,
                             rtol=2e-8, atol=(1e-10, 1e-9), events=events)
        if solution.status == 1:
            raise ValueError('二极管电荷夹具进入反向击穿，当前模型范围不覆盖')
        if not solution.success:
            raise ValueError('二极管电荷恢复积分失败：' + solution.message)
        state = solution.y[:, -1]
        time.append(solution.t)
        samples.append(solution.y)
    time = np.concatenate(time)
    terminal, junction = np.concatenate(samples, axis=1)
    model.check_solution(junction)
    conduction, storage, displacement = model.current_split(junction, terminal)
    return dict(time_s=time, junction_V=junction, terminal_V=junction + model.series_ohm * terminal,
                terminal_A=terminal, conduction_A=conduction, storage_A=storage, depletion_A=displacement,
                avalanche_A=model.avalanche_current(junction),
                stored_C=model.stored_charge(junction), depletion_C=model.depletion_charge(junction))
