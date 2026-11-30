"""Frozen-drive QR electrical cycle with coupled winding and diode charge.

Positive winding currents run from the input bus into the primary drain and
from secondary ground into each rectifier. The winding matrix uses those
current directions. DC input and output-capacitor terminal voltages are fixed
during the cycle. Gate drive is declared PWL channel conductance fraction.
"""

from dataclasses import dataclass
import math

import numpy as np
from scipy.integrate import solve_ivp

from diode_charge import DiodeJunction


@dataclass(frozen=True)
class ClampSwitchDiode:
    """Piecewise-channel clamp diode with a parallel series-RC junction model."""

    forward_V: float
    on_ohm: float
    off_ohm: float
    junction_F: float
    series_ohm: float

    @property
    def breakdown_V(self):
        return None

    def channel(self, terminal_V):
        return (np.asarray(terminal_V) / self.off_ohm +
                np.maximum(np.asarray(terminal_V) - self.forward_V, 0.) * (1./self.on_ohm - 1./self.off_ohm))

    def conduction_and_capacitances(self, junction_V):
        zero = np.zeros_like(junction_V)
        return zero, zero, zero + self.junction_F

    def current_split(self, junction_V, capacitor_A):
        zero = np.zeros_like(junction_V)
        return zero, zero, capacitor_A

    def stored_charge(self, junction_V):
        return np.zeros_like(junction_V)

    def depletion_charge(self, junction_V):
        return self.junction_F * np.asarray(junction_V)

    def check_solution(self, junction_V):
        if not np.all(np.isfinite(junction_V)):
            raise ChargeCycleError('钳位二极管结电压非有限')


@dataclass(frozen=True)
class ChargeClamp:
    diode: DiodeJunction | ClampSwitchDiode
    resistance_ohm: float
    capacitance_F: float
    capacitor_esr_ohm: float = 0.


@dataclass(frozen=True)
class DrainDampingRC:
    """An explicit passive series RC branch from drain to the source return."""

    resistance_ohm: float
    capacitance_F: float

    def __post_init__(self):
        if any(not math.isfinite(x) or x <= 0. for x in (self.resistance_ohm, self.capacitance_F)):
            raise ChargeCycleError('MOS 阻尼支路需要有限正数 R/C')

    @property
    def tau_s(self):
        return self.resistance_ohm * self.capacitance_F

    def equivalent_capacitance(self, frequency_Hz):
        """Imaginary part of the branch admittance divided by angular frequency."""
        if not math.isfinite(frequency_Hz) or frequency_Hz < 0.:
            raise ChargeCycleError('电容表征频率需要有限非负值')
        return self.capacitance_F / (1. + (2.*np.pi*frequency_Hz*self.tau_s)**2)

    def capacitor_from_pwl(self, time_s, drain_V, initial_V):
        """Integrate the RC state exactly for a piecewise-linear drain input."""
        t, v = np.asarray(time_s, float), np.asarray(drain_V, float)
        if (t.ndim != 1 or t.shape != v.shape or not len(t) or not np.all(np.isfinite(np.r_[t, v, initial_V]))
                or np.any(np.diff(t) <= 0.)):
            raise ChargeCycleError('MOS 阻尼支路初值轨迹需要有限递增时间及对应电压')
        state = float(initial_V)
        for dt, before, after in zip(np.diff(t), v, v[1:]):
            elapsed = dt / self.tau_s
            response = -math.expm1(-elapsed)
            ramp = (elapsed/2. - elapsed**2/6. + elapsed**3/24. if elapsed < 1e-4 else 1. - response/elapsed)
            state += (before - state)*response + (after - before)*ramp
        return state


@dataclass(frozen=True)
class OutputCapBank:
    """Finite-ESR parallel capacitor bank at a resistive output port."""

    branches: tuple[tuple[float, float], ...]  # C [F], ESR [ohm]
    load_ohm: float
    blocking_V: float = 0.

    def __post_init__(self):
        branches = np.asarray(self.branches, float)
        if (branches.ndim != 2 or branches.shape[1] != 2 or not len(branches) or
                not np.all(np.isfinite(branches)) or np.any(branches <= 0.) or
                not math.isfinite(self.load_ohm) or self.load_ohm <= 0. or
                not math.isfinite(self.blocking_V) or self.blocking_V < 0.):
            raise ChargeCycleError('动态输出电容组需要正电容、正 ESR、正负载电阻及非负防反压降')


@dataclass(frozen=True)
class ChargeSwitch:
    on_resistance_ohm: float
    # Voltage in V and direct differential channel-off capacitance in F.
    # Exclude the admittance of any explicit drain_damping branch.
    capacitance_curve: tuple[tuple[float, float], ...]
    primary_shunt_F: float = 0.
    body_drop_V: float = .7
    body_resistance_ohm: float = .1
    gate_drive_V: float | None = None
    # Optional gate-limited current from an independent Id(Vgs) curve.
    transfer_curve: tuple[tuple[float, float], ...] = ()
    drain_damping: DrainDampingRC | None = None


class ChargeCycleError(ValueError):
    """The declared electrical boundary is unsupported or failed verification."""


class QRChargeCircuit:
    """Full signed winding currents, drain, clamp and diode-junction voltages."""

    def __init__(self, L_H, winding_resistance_ohm, input_V, output_V, rectifiers,
                 switch: ChargeSwitch, clamp: ChargeClamp, *, output_banks=()):
        self.outputs = np.asarray(output_V, float)
        self.diodes = (clamp.diode, *tuple(rectifiers))
        self.count = len(self.diodes)
        self.matrix = np.asarray(L_H, float)
        self.r_winding = np.asarray(winding_resistance_ohm, float)
        self.vin = float(input_V)
        self.switch, self.clamp = switch, clamp
        self.diode_slice = slice(self.count + 2, 2*self.count + 2)
        self.damping = switch.drain_damping
        self.damping_index = self.diode_slice.stop
        self.output_banks = tuple(output_banks)
        self.curve = np.asarray(switch.capacitance_curve, float)
        self.transfer = np.asarray(switch.transfer_curve, float) if switch.transfer_curve else None
        if (self.count < 2 or self.outputs.shape != (self.count - 1,) or
                self.matrix.shape != (self.count, self.count) or self.r_winding.shape != (self.count,)):
            raise ChargeCycleError('电感矩阵、绕组电阻和整流电荷模型需要同一绕组数量')
        if self.output_banks and len(self.output_banks) != len(self.outputs):
            raise ChargeCycleError('动态电容组需与各输出一一对应')
        scalars = [input_V, switch.on_resistance_ohm, switch.primary_shunt_F, switch.body_drop_V,
                   switch.body_resistance_ohm, clamp.resistance_ohm, clamp.capacitance_F, clamp.capacitor_esr_ohm]
        if (not np.all(np.isfinite(np.r_[scalars, self.matrix.ravel(), self.r_winding, self.outputs])) or
                np.any(self.outputs <= 0.) or np.any(self.r_winding < 0.) or
                min(input_V, switch.on_resistance_ohm, switch.body_resistance_ohm,
                    clamp.resistance_ohm, clamp.capacitance_F, clamp.diode.series_ohm) <= 0. or
                min(switch.primary_shunt_F, switch.body_drop_V, clamp.capacitor_esr_ohm) < 0.):
            raise ChargeCycleError('QR 电荷周期需要正端口电压、钳位 R/C、钳位二极管 RS 和有效器件参数')
        if (self.curve.ndim != 2 or self.curve.shape[1] != 2 or not len(self.curve) or
                not np.all(np.isfinite(self.curve)) or self.curve[0, 0] != 0. or
                np.any(np.diff(self.curve[:, 0]) <= 0.) or np.any(self.curve[:, 1] <= 0.)):
            raise ChargeCycleError('MOS 输出电容曲线需要从 0 V 开始、电压递增、电容为正')
        if self.transfer is not None and (
                not switch.gate_drive_V or not math.isfinite(switch.gate_drive_V) or switch.gate_drive_V <= 0. or
                self.transfer.ndim != 2 or self.transfer.shape[1] != 2 or len(self.transfer) < 2 or
                not np.all(np.isfinite(self.transfer)) or self.transfer[0, 1] != 0. or
                not 0. <= self.transfer[0, 0] < switch.gate_drive_V or
                np.any(np.diff(self.transfer[:, 0]) <= 0.) or np.any(np.diff(self.transfer[:, 1]) < 0.)):
            raise ChargeCycleError('MOS 转移曲线需要正常驱动幅值、递增栅压和非减漏极电流')
        if not np.allclose(self.matrix, self.matrix.T, rtol=1e-11, atol=0.):
            raise ChargeCycleError('绕组电感矩阵需要对称')
        try:
            np.linalg.cholesky(self.matrix)
        except np.linalg.LinAlgError as error:
            raise ChargeCycleError('绕组电感矩阵需要正定，完全耦合的奇异情况待补') from error
        self.inverse = np.linalg.inv(self.matrix)
        self.r_diode = np.asarray([diode.series_ohm for diode in self.diodes])
        self.clamp_switch_diode = isinstance(clamp.diode, ClampSwitchDiode)
        if self.clamp_switch_diode:
            parts = np.array([clamp.diode.forward_V, clamp.diode.on_ohm, clamp.diode.off_ohm,
                              clamp.diode.junction_F])
            if np.any(parts <= 0.) or not np.all(np.isfinite(parts)) or clamp.diode.off_ohm < clamp.diode.on_ohm:
                raise ChargeCycleError('行为钳位二极管需要正压降、电阻和结电容')
        self.avalanche_enabled = np.array([bool(getattr(value, 'avalanche_supported', False))
                                           for value in self.diodes])
        # An unsupported knee is a hard boundary. A supported intrinsic
        # avalanche current belongs inside KCL and must not clamp the state.
        self.reverse_domain = np.array([getattr(diode, 'unsupported_breakdown_V', diode.breakdown_V) or np.inf
                                        for diode in self.diodes])
        state_index = self.damping_index + int(self.damping is not None)
        self._bank_parts = []
        for bank in self.output_banks:
            capacitance, esr = np.asarray(bank.branches, float).T
            interval = slice(state_index, state_index+len(capacitance))
            self._bank_parts.append((interval, capacitance, esr, 1./esr, 1./bank.load_ohm))
            state_index = interval.stop

    def seed(self, drain_V, clamp_V, winding_A=None, *, damping_cap_V=None):
        """Initial boundary at the beginning of the declared gate period.

        Use design valley and clamp estimates, or use a controlled known
        state for validation. Every accepted result must close that state.
        """
        currents = np.zeros(self.count) if winding_A is None else np.asarray(winding_A, float)
        if currents.shape != (self.count,):
            raise ChargeCycleError('初始绕组电流数量与绕组矩阵不同')
        # For the reverse-biased pre-turn-on state, estimate open-winding
        # terminal voltages by the primary effective coupling, with correct sign.
        flux_ratio = self.matrix[1:, 0] / self.matrix[0, 0]
        diode = np.r_[drain_V - self.vin - clamp_V,
                      (drain_V - self.vin) * flux_ratio - self.outputs]
        return self.boundary_state(currents, drain_V, clamp_V, diode, damping_cap_V=damping_cap_V)

    def boundary_state(self, winding_A, drain_V, clamp_V, junction_V, *, damping_cap_V=None, output_cap_V=None):
        state = np.r_[winding_A, drain_V, clamp_V, junction_V]
        if self.damping:
            # DC equilibrium in the absence of a more accurate prehistory.
            state = np.r_[state, drain_V if damping_cap_V is None else damping_cap_V]
        elif damping_cap_V is not None:
            raise ChargeCycleError('未配置 MOS 阻尼支路，不能指定其电容初值')
        if self.output_banks:
            if output_cap_V is None:
                output_cap_V = [np.full(len(bank.branches), voltage) for bank, voltage in zip(self.output_banks, self.outputs)]
            if len(output_cap_V) != len(self.output_banks) or any(len(cap) != len(bank.branches)
                    for cap, bank in zip(output_cap_V, self.output_banks)):
                raise ChargeCycleError('动态输出电容初值数量与各路支路数量不同')
            state = np.r_[state, np.concatenate(output_cap_V)]
        elif output_cap_V is not None:
            raise ChargeCycleError('未配置动态输出电容组，不能指定电容初值')
        return state

    def _drain_damping_current(self, drain, state):
        if not self.damping:
            return np.zeros_like(drain)
        return (drain - state[self.damping_index]) / self.damping.resistance_ohm

    def _output_port_flows(self, winding, state):
        """Per-rail KCL with capacitor ESR and a DC output blocking drop."""
        if not self.output_banks:
            return self.outputs, (), ()
        ports, loads, all_caps = [], [], []
        for current, bank, parts in zip(winding, self.output_banks, self._bank_parts):
            interval, _, _, conductance, load_g = parts
            cap_v = state[interval]
            conductance = conductance.reshape((len(conductance),) + (1,)*(np.ndim(cap_v)-1))
            numerator = current + np.sum(cap_v*conductance, axis=0)
            cap_g = np.sum(conductance, axis=0)
            cap_only = numerator / cap_g
            conductive = (bank.blocking_V == 0.) | (cap_only > bank.blocking_V)
            terminal = np.where(conductive, (numerator+load_g*bank.blocking_V)/(cap_g+load_g), cap_only)
            loads.append(np.where(conductive, (terminal-bank.blocking_V)*load_g, 0.))
            ports.append(terminal)
            all_caps.append((terminal-cap_v)*conductance)
        return np.asarray(ports), np.asarray(loads), tuple(all_caps)

    def _clamp_parallel(self, terminal_V):
        return self.clamp.diode.channel(terminal_V) if self.clamp_switch_diode else np.zeros_like(terminal_V)

    def _clamp_port_voltage(self, drain, clamp_cap, junction):
        """Analytic RCD junction KCL with physical capacitor series ESR."""
        esr = self.clamp.capacitor_esr_ohm
        if esr == 0.:
            return clamp_cap
        incoming = drain - self.vin
        junction_g = 1. / self.r_diode[0]
        diode = self.clamp.diode
        off_g = 1. / diode.off_ohm if self.clamp_switch_diode else 0.
        total = junction_g + off_g + 1. / self.clamp.resistance_ohm
        off = (clamp_cap + esr*((incoming-junction)*junction_g + incoming*off_g)) / (1. + esr*total)
        if not self.clamp_switch_diode:
            return off
        extra = 1./diode.on_ohm - off_g
        forward = np.maximum(incoming - off - diode.forward_V, 0.)
        return off + esr * extra * forward / (1. + esr*(total + extra))

    def _channel(self, drain, gate_fraction):
        if self.transfer is None:
            return gate_fraction * drain / self.switch.on_resistance_ohm
        v_gate = gate_fraction * self.switch.gate_drive_V
        threshold = self.transfer[0, 0]
        overdrive = np.maximum(v_gate - threshold, 0.) / (self.switch.gate_drive_V - threshold)
        limit = np.interp(v_gate, self.transfer[:, 0], self.transfer[:, 1])
        conductance = overdrive / self.switch.on_resistance_ohm
        return np.sign(drain) * np.minimum(np.abs(drain) * conductance, limit)

    def _flows(self, state, gate_fraction):
        current = state[:self.count]
        drain, clamp_cap = state[self.count:self.count + 2]
        junction = state[self.diode_slice]
        clamp = self._clamp_port_voltage(drain, clamp_cap, junction[0])
        vak = drain - self.vin - clamp
        intrinsic_clamp = (vak - junction[0]) / self.r_diode[0]
        total_clamp = intrinsic_clamp + self._clamp_parallel(vak)
        channel = self._channel(drain, gate_fraction)
        body = min(drain + self.switch.body_drop_V, 0.) / self.switch.body_resistance_ohm
        return current, drain, clamp, junction, intrinsic_clamp, total_clamp, channel, body

    def _rhs(self, state, gate_fraction):
        current, drain, clamp, junction, intrinsic_clamp, total_clamp, channel, body = self._flows(state, gate_fraction)
        conduction, diffusion, depletion = np.asarray([d.conduction_and_capacitances(v)
                                                        for d, v in zip(self.diodes, junction)]).T
        output_port, _, capacitor_currents = self._output_port_flows(current[1:], state)
        secondary_v = output_port + junction[1:] + self.r_diode[1:] * current[1:]
        winding_v = np.r_[self.vin - drain, -secondary_v] - self.r_winding * current
        coss = (np.interp(drain, self.curve[:, 0], self.curve[:, 1]) + self.switch.primary_shunt_F)
        terminal = np.r_[intrinsic_clamp, current[1:]]
        i_damping = self._drain_damping_current(drain, state)
        slope = np.r_[self.inverse @ winding_v,
                      (current[0] - total_clamp - channel - body - i_damping) / coss,
                      (total_clamp - clamp / self.clamp.resistance_ohm) / self.clamp.capacitance_F,
                      (terminal - conduction) / (diffusion + depletion)]
        if self.damping:
            slope = np.r_[slope, i_damping / self.damping.capacitance_F]
        if capacitor_currents:
            dv = [i / part[1] for i, part in zip(capacitor_currents, self._bank_parts)]
            slope = np.r_[slope, np.concatenate(dv)]
        return slope

    def integrate(self, gate, initial, *, rtol=3e-6, samples=False):
        """One commanded interval. No periodic or regulation claim."""
        from calculation_scheduler import check_calculation_cancelled
        points = np.asarray(gate, float)
        if (points.ndim != 2 or points.shape[1] != 2 or len(points) < 2 or
                not np.all(np.isfinite(points)) or points[0, 0] != 0. or
                np.any(np.diff(points[:, 0]) <= 0.) or np.any((points[:, 1] < 0.) | (points[:, 1] > 1.))):
            raise ChargeCycleError('门极指令需要从零时刻开始、时间递增、导通比例在 0–1')
        state = np.asarray(initial, float)
        v_scale = self.voltage_scale()
        if state.shape != (self.count + len(v_scale),) or not np.all(np.isfinite(state)):
            raise ChargeCycleError('初始电气状态缺项或含非有限值')
        pieces = []
        atol = np.r_[np.full(self.count, 2e-9), v_scale * 8e-9]
        for (start, before), (stop, after) in zip(points, points[1:]):
            check_calculation_cancelled()
            slope = (after - before) / (stop - start)

            def rates(now, state):
                return self._rhs(state, before + (now - start) * slope)

            def breakdown(_now, state):
                return float(np.min(state[self.diode_slice] + self.reverse_domain))

            breakdown.terminal = True
            breakdown.direction = -1
            if breakdown(start, state) <= 0.:
                self._breakdown_error(start, state)
            events = breakdown if np.any(np.isfinite(self.reverse_domain)) else None
            solution = solve_ivp(rates, (start, stop), state, method='BDF', rtol=rtol, atol=atol,
                                 dense_output=samples, events=events)
            if not solution.success and np.any(self.avalanche_enabled):
                # The abrupt change in junction dynamic conductance can make
                # a multistep update fail. Retry the same physical problem
                # and tolerances with a single-step implicit integrator.
                check_calculation_cancelled()
                solution = solve_ivp(rates, (start, stop), state, method='Radau', rtol=rtol, atol=atol,
                                     dense_output=samples, events=events)
            if solution.status == 1:
                self._breakdown_error(float(solution.t_events[0][0]), solution.y_events[0][0])
            if not solution.success:
                raise ChargeCycleError(f'QR 电荷周期积分在 {solution.t[-1]*1e6:.6g} µs 未完成：' + solution.message)
            for model, voltage in zip(self.diodes, solution.y[self.diode_slice]):
                model.check_solution(voltage)
            state = solution.y[:, -1]
            if samples:
                pieces.append(solution)
        return state, pieces

    def _breakdown_error(self, time, state):
        voltage = state[self.diode_slice]
        index = int(np.argmin(voltage + self.reverse_domain))
        label = 'D_SN1' if index == 0 else f'D_O{index}'
        raise ChargeCycleError(f'{label} 在 {time*1e6:.5g} µs 达到反向击穿范围（内结 {voltage[index]:.5g} V），电荷周期模型未覆盖')

    def voltage_scale(self):
        base = np.r_[self.vin, self.vin, self.vin, self.outputs]
        if self.damping:
            base = np.r_[base, self.vin]
        if self.output_banks:
            base = np.r_[base, np.repeat(self.outputs, [len(bank.branches) for bank in self.output_banks])]
        return base

    def _capacitor_energy(self, drain_V):
        # Exact integral of v*C(v) for the specified piecewise-linear curve.
        sign = 1. if drain_V >= 0. else -1.
        lo, hi = sorted([0., drain_V])
        u = np.r_[lo, self.curve[(self.curve[:, 0] > lo) & (self.curve[:, 0] < hi), 0], hi]
        c = np.interp(u, self.curve[:, 0], self.curve[:, 1]) + self.switch.primary_shunt_F
        return float(sign * np.sum(np.diff(u) * (2*u[:-1]*c[:-1] + u[:-1]*c[1:] +
                                                   u[1:]*c[:-1] + 2*u[1:]*c[1:]) / 6.))

    def characterize(self, gate, initial, pieces):
        """Integrate currents and dissipated power on the adaptive time grid."""
        roots, weights = np.polynomial.legendre.leggauss(4)
        time = np.concatenate([piece.t[:-1] for piece in pieces] + [pieces[-1].t[-1:]])
        state = np.concatenate([piece.y[:, :-1] for piece in pieces] + [pieces[-1].y[:, -1:]], axis=1)
        qtime, qweight, qstate = [], [], []
        for piece in pieces:
            half = np.diff(piece.t) / 2.
            center = (piece.t[1:] + piece.t[:-1]) / 2.
            points = (center[:, None] + half[:, None] * roots).ravel()
            qtime.append(points)
            qweight.append((half[:, None] * weights).ravel())
            qstate.append(piece.sol(points))
        qtime, qweight, qstate = np.concatenate(qtime), np.concatenate(qweight), np.concatenate(qstate, axis=1)
        gate = np.asarray(gate, float)
        period = gate[-1, 0]

        def signals(time, state):
            wind = state[:self.count]
            drain, clamp_cap = state[self.count:self.count+2]
            junction = state[self.diode_slice]
            clamp = self._clamp_port_voltage(drain, clamp_cap, junction[0])
            vak = drain - self.vin - clamp
            clamp_intrinsic = (vak - junction[0]) / self.r_diode[0]
            clamp_parallel = self._clamp_parallel(vak)
            channel = self._channel(drain, np.interp(time, gate[:, 0], gate[:, 1]))
            body = np.minimum(drain + self.switch.body_drop_V, 0.) / self.switch.body_resistance_ohm
            intrinsic = np.vstack([clamp_intrinsic, wind[1:]])
            terminal = np.vstack([clamp_intrinsic + clamp_parallel, wind[1:]])
            split = [d.current_split(v, i) for d, v, i in zip(self.diodes, junction, intrinsic)]
            conduction, storage, displacement = [np.stack(part) for part in zip(*split)]
            avalanche = np.stack([model.avalanche_current(v) if enabled else np.zeros_like(v)
                                  for model, enabled, v in zip(self.diodes, self.avalanche_enabled, junction)])
            terminal_voltage = np.vstack([vak, junction[1:] + self.r_diode[1:,None]*terminal[1:]])
            result = dict(wind=wind, drain=drain, clamp=clamp, junction=junction, channel=channel, body=body,
                        clamp_cap_V=clamp_cap, clamp_cap_A=terminal[0]-clamp/self.clamp.resistance_ohm,
                        clamp_parallel=clamp_parallel, clamp_vak=vak, terminal=terminal, intrinsic=intrinsic,
                        terminal_voltage=terminal_voltage, conduction=conduction, avalanche=avalanche,
                        storage=storage, depletion=displacement)
            if self.damping:
                result.update(drain_damping_A=self._drain_damping_current(drain, state),
                              drain_damping_cap_V=state[self.damping_index])
            if self.output_banks:
                output_port, load, capacitor = self._output_port_flows(wind[1:], state)
                result.update(output_port_V=output_port, output_load_A=load, output_capacitor_A=capacitor)
            return result

        q = signals(qtime, qstate)
        data = signals(time, state)
        for model, voltage in zip(self.diodes, data['junction']):
            model.check_solution(voltage)
        if self.curve.shape[0] > 1 and np.max(data['drain']) > self.curve[-1, 0]:
            raise ChargeCycleError('原边漏极峰值超出 MOS 微分输出电容曲线范围')

        def integral(values):
            return np.asarray(values) @ qweight

        storage_change = integral(q['storage'])
        depletion_change = integral(q['depletion'])
        measured_junction_change = zip(data['junction'][:, 0], data['junction'][:, -1])
        for i, (model, (first, last)) in enumerate(zip(self.diodes, measured_junction_change)):
            expected = np.array([model.stored_charge(last) - model.stored_charge(first),
                                 model.depletion_charge(last) - model.depletion_charge(first)])
            observed = np.array([storage_change[i], depletion_change[i]])
            throughput = float(integral(np.abs(q['terminal'][i])))
            if np.max(np.abs(expected - observed)) > max(5e-13, 8e-4 * throughput):
                raise ChargeCycleError('二极管存储/耗尽层电荷积分校验未通过')

        def energy_ledger(q):
            return dict(input_J=float(integral(self.vin * (q['wind'][0] - q['terminal'][0]))),
                        outputs_J=integral(self.outputs[:, None] * q['terminal'][1:]),
                        rectifier_conduction_J=integral(q['junction'] * (q['conduction']-q['avalanche'])),
                        diode_avalanche_J=integral(q['junction'] * q['avalanche']),
                        diode_resistors_J=integral(self.r_diode[:, None] * q['intrinsic'] ** 2),
                        clamp_switch_J=float(integral(q['clamp_vak'] * q['clamp_parallel'])),
                        winding_resistors_J=integral(self.r_winding[:, None] * q['wind'] ** 2),
                        channel_J=float(integral(q['drain'] * q['channel'])),
                        body_J=float(integral(q['drain'] * q['body'])),
                        clamp_resistor_J=float(integral(q['clamp'] ** 2 / self.clamp.resistance_ohm)),
                        clamp_esr_J=float(integral(q['clamp_cap_A'] ** 2 * self.clamp.capacitor_esr_ohm)))

        end = state[:, -1]
        ledger = energy_ledger(q)
        if self.output_banks:
            blocking = np.array([bank.blocking_V for bank in self.output_banks])[:, None]
            ledger['outputs_J'] = integral((q['output_port_V']-blocking) * q['output_load_A'])
            ledger['output_blocking_J'] = integral(blocking * q['output_load_A'])
            ledger['output_esr_J'] = np.array([float(np.sum(integral(part[2][:, None] * i**2)))
                for i, part in zip(q['output_capacitor_A'], self._bank_parts)])
        stored_linear = (end[:self.count] @ self.matrix @ end[:self.count] -
                         initial[:self.count] @ self.matrix @ initial[:self.count]) / 2.
        clamp_energy = self.clamp.capacitance_F * (end[self.count+1] ** 2 - initial[self.count+1] ** 2) / 2.
        drain_energy = self._capacitor_energy(end[self.count]) - self._capacitor_energy(initial[self.count])
        if self.damping:
            ledger['mos_damping_resistor_J'] = float(integral(q['drain_damping_A']**2 * self.damping.resistance_ohm))
            idx = self.damping_index
            drain_energy += self.damping.capacitance_F*(end[idx]**2 - initial[idx]**2) / 2.
        junction_energy = float(np.sum(integral(q['junction'] * (q['depletion'] + q['storage']))))
        output_energy = sum(float(cap @ (end[loc]**2-initial[loc]**2))/2. for loc, cap, *_ in self._bank_parts)
        ledger['stored_change_J'] = stored_linear + clamp_energy + drain_energy + junction_energy + output_energy
        balance = ledger['input_J'] - sum(float(np.sum(value)) for name, value in ledger.items() if name != 'input_J')
        ledger['balance_J'] = balance
        energy_scale = max(abs(ledger['input_J']), abs(ledger['stored_change_J']),
                           float(np.sum(np.abs(ledger['outputs_J']))), 1e-12)
        if abs(balance) > .002 * energy_scale:
            raise ChargeCycleError('QR 电荷周期能量余额超过 0.2%，不发布当前结果')
        result = dict(time_s=time, period_s=float(period), state_start=np.asarray(initial), state_end=end,
                      signals=data, winding_rms_A=np.sqrt(integral(q['wind']**2) / period),
                      winding_mean_A=integral(q['wind']) / period,
                      diode_terminal_charge_C=integral(q['terminal']),
                      diode_negative_charge_C=integral(np.minimum(q['terminal'], 0.)),
                      diode_avalanche_charge_C=integral(q['avalanche']),
                      diode_avalanche_peak_A=np.minimum(np.min(data['avalanche'], axis=1), 0.),
                      diode_avalanche_enabled=self.avalanche_enabled.copy(),
                      diode_junction_reverse_peak_V=np.maximum(-np.min(data['junction'],axis=1),0.),
                      diode_terminal_reverse_peak_V=np.maximum(-np.min(data['terminal_voltage'],axis=1),0.),
                      diode_storage_change_C=storage_change,
                      diode_depletion_change_C=depletion_change, energy=ledger,
                      scope='fixed-gate-stiff-dc-ports-electrical-window')
        if self.output_banks:
            result.update(output_load_mean_A=integral(q['output_load_A']) / period,
                          capacitor_port_mean_V=integral(q['output_port_V']) / period,
                          scope='fixed-gate-parallel-rc-output-ports-electrical-window')
        return result

    def periodic(self, gate, initial, *, max_cycles=40, closure=3e-4):
        """Iterate the frozen electrical cycle and verify its state closure."""
        if gate[0][1] != gate[-1][1] or max_cycles < 1 or not 0. < closure <= .01:
            raise ChargeCycleError('周期首尾门极指令需要一致，并明确有效的迭代次数和闭合容差')
        state = np.asarray(initial, float)
        scale = np.r_[np.full(self.count, 1.), self.voltage_scale()]
        for cycle in range(max_cycles):
            nxt, _ = self.integrate(gate, state)
            if np.max(np.abs(nxt - state) / scale) < closure:
                end, pieces = self.integrate(gate, state, rtol=6e-7, samples=True)
                residual = float(np.max(np.abs(end - state) / scale))
                if residual < closure:
                    result = self.characterize(gate, state, pieces)
                    result.update(periodic=True, periods_run=cycle+2, closure_residual=residual,
                                  scope=result['scope'].replace('-window','-cycle'))
                    if not self.output_banks:
                        return result
                    balance = self.output_charge_balance(result, [bank.load_ohm for bank in self.output_banks],
                                                         [bank.blocking_V for bank in self.output_banks])
                    if balance['passed']:
                        result['output_charge_balance'] = balance
                        return result
            state = nxt
        raise ChargeCycleError('门极定时下 QR 电荷周期未闭合，不使用强制定时结果作为稳态对比')

    def output_charge_balance(self, cycle, load_ohm, blocking_V):
        """Check DC port closure against the actual resistive loads.

        Electrical state closure of the winding and switching elements alone
        does not imply regulation or a self-consistent fixed output voltage.
        """
        resistance = np.asarray(load_ohm, float)
        drop = np.asarray(blocking_V, float)
        if (resistance.shape != self.outputs.shape or drop.shape != self.outputs.shape or
                not np.all(np.isfinite(np.r_[resistance, drop])) or np.any(resistance <= 0.) or
                np.any(drop < 0.) or np.any(drop >= self.outputs)):
            raise ChargeCycleError('逐路负载电阻及防反压降无效')
        if not cycle.get('periodic'):
            raise ChargeCycleError('电气状态需先闭合到完整周期')
        if self.output_banks:
            if (not np.array_equal(resistance, [bank.load_ohm for bank in self.output_banks]) or
                    not np.array_equal(drop, [bank.blocking_V for bank in self.output_banks])):
                raise ChargeCycleError('校核的负载条件与动态输出周期的电路不同')
            expected_A = np.asarray(cycle['output_load_mean_A'], float)
        else:
            expected_A = (self.outputs - drop) / resistance
        rectifier_A = np.asarray(cycle['diode_terminal_charge_C'])[1:] / cycle['period_s']
        residual_A = rectifier_A - expected_A
        limit_A = np.maximum(.01 * expected_A, 1e-6)
        passed = np.abs(residual_A) <= limit_A
        return dict(passed=bool(np.all(passed)), rails_passed=passed, rectifier_A=rectifier_A,
                    load_A=expected_A, charging_A=residual_A, limit_A=limit_A)
