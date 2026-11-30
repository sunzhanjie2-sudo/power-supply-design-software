"""QR flyback local stress estimates using differential capacitance.

Each commutation is a separate port reduction of the nominal periodic solution.
Results supplement the established static stress and coupled-waveform metrics.
"""
import math

import numpy as np


METHOD = 'qr-local-nonlinear-capacitance-v6'
SCOPE = (
    '额定周期的局部首波瓣估算。Q1 从反射平台开始评估 MOS 关断；'
    '整流管按阴极减阳极评估 MOS 开通后的阻断换流。'
    '独立端口不含多绕组高频同时换流、门极与公共源电感反馈、RCD 动态及探头；结果不是应力上界。'
)
DEVICES = ('Q1', *(f'D_O{i}' for i in range(1, 7)))
QR_GATE_COMMAND_RISE_S = 5e-9


def _number(value, field, *, lower=0.):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        result = math.nan
    if isinstance(value, bool) or not math.isfinite(result) or result < lower:
        raise ValueError(f'{field} 必须为不小于 {lower:g} 的有限数')
    return result


def _curve(points, field):
    if not isinstance(points, (tuple, list)) or len(points) < 2:
        raise ValueError(f'{field} 至少需要两个 [电压 V, 微分电容 F] 数据点')
    result = []
    for pair in points:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError(f'{field} 每点必须为 [电压 V, 微分电容 F]')
        voltage = _number(pair[0], field + ' 电压')
        capacitance = _number(pair[1], field + ' 电容')
        if capacitance <= 0 or (result and result[-1][0] >= voltage):
            raise ValueError(f'{field} 要求电容大于零、电压严格递增')
        result.append([voltage, capacitance])
    if result[0][0] != 0:
        raise ValueError(f'{field} 需明确填写 0 V 电容端点')
    return result


def _label(value, field):
    if not isinstance(value, str):
        raise ValueError(f'{field} 必须为文本')
    return value.strip()


def normalize(raw=None):
    """Validate opt-in per-ref JSON. All numerical quantities are SI except °C."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - {'enabled', 'devices'}:
        raise ValueError('switching_stress 只接受 enabled 和 devices')
    enabled = raw.get('enabled', False)
    if not isinstance(enabled, bool):
        raise ValueError('switching_stress.enabled 必须为布尔值')
    devices = raw.get('devices', {})
    if not isinstance(devices, dict) or set(devices) - set(DEVICES):
        raise ValueError('应力数据位号须为 Q1 或 D_O1 至 D_O6')
    normalized = {}
    for ref, entry in devices.items():
        common = {'capacitance_curve', 'source', 'part_number', 'temperature_C', 'leakage_H'}
        recovery = {'qrr_C', 'trr_s', 'recovery_conditions', 'edge_rise_s', 'capacitance_source'}
        allowed = common if ref == 'Q1' else common | recovery
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise ValueError(f'{ref} 存在未知应力模型字段')
        item = {}
        if 'capacitance_curve' in entry:
            item['capacitance_curve'] = _curve(entry['capacitance_curve'], ref)
        if 'capacitance_source' in entry:
            mode = entry['capacitance_source']
            if mode not in ('curve', 'vendor_junction'):
                raise ValueError(f'{ref} 结电容来源须为 curve 或 vendor_junction')
            item['capacitance_source'] = mode
        for key in ('source', 'part_number', 'recovery_conditions'):
            if key in entry:
                item[key] = _label(entry[key], f'{ref} {key}')
        for key in ('leakage_H', 'qrr_C', 'trr_s', 'edge_rise_s', 'temperature_C'):
            if key in entry:
                item[key] = _number(entry[key], f'{ref} {key}',
                                    lower=-273.15 if key == 'temperature_C' else 0.)
        if item.get('qrr_C', 0.) > 0 and not item.get('trr_s', 0.):
            raise ValueError(f'{ref} 有效储存恢复电荷 Qrr 大于零时，须同时填写 trr')
        normalized[ref] = item
    return {'enabled': enabled, 'devices': normalized}


def _charge_energy(points, voltage):
    """Analytic Q(V) [C] and E(V) [J] for piecewise-linear differential C(V)."""
    total_q = total_e = 0.
    for (voltage_a, capacitance_a), (voltage_b, capacitance_b) in zip(points, points[1:]):
        width = min(voltage, voltage_b) - voltage_a
        if width <= 0:
            break
        slope = (capacitance_b - capacitance_a) / (voltage_b - voltage_a)
        segment_charge = capacitance_a * width + .5 * slope * width ** 2
        total_q += segment_charge
        total_e += voltage_a * segment_charge + .5 * capacitance_a * width ** 2 + slope * width ** 3 / 3.
    return total_q, total_e


def estimate_edge(inductance_H, resistance_ohm, capacitance_curve, parallel_capacitance_F,
                  current_A, plateau_V, *, initial_V=None, clamp_V=None, snubber_R_ohm=10.,
                  snubber_C_F=0., duration_s=None, rise_s=0., drive_delay_s=0.,
                  drive_shape='linear', drive_profile=None, include_trace=False):
    """Evaluate a first positive peak in a voltage-driven, nonlinear series L/R port.

    Series current is positive when it charges the device in the blocking direction.
    The parallel RC starts at the same port voltage. For Q1 the drive stays at
    the blocking plateau and the port starts at that voltage. For a rectifier
    the voltage drive changes from the initial reverse bias to the plateau.
    Linear rise_s is endpoint to endpoint. For first_order_10_90 it is the
    duration between the 10% and 90% drive levels. A Miller profile provides
    the complete 0–100% blocking progress, including the low-Vds tail.
    """
    from scipy.integrate import solve_ivp
    from calculation_scheduler import check_calculation_cancelled

    inductance = _number(inductance_H, '换流电感')
    resistance = _number(resistance_ohm, '换流电阻')
    parallel = _number(parallel_capacitance_F, '并联线性电容')
    current = _number(current_A, '换流初始电流')
    plateau = _number(plateau_V, '阻断平台')
    initial = plateau if initial_V is None else _number(initial_V, '初始端口电压')
    rise = _number(rise_s, '阻断电压上升时间')
    if drive_shape not in ('linear', 'first_order_10_90', 'vendor_miller_charge'):
        raise ValueError('阻断驱动形状无效')
    if drive_shape == 'vendor_miller_charge':
        profile_t = np.asarray((drive_profile or {}).get('time_s', []), dtype=float)
        profile_fraction = np.asarray((drive_profile or {}).get('fraction', []), dtype=float)
        if (profile_t.ndim != 1 or profile_t.shape != profile_fraction.shape or len(profile_t) < 2
                or not np.all(np.isfinite(profile_t)) or not np.all(np.isfinite(profile_fraction))
                or profile_t[0] != 0. or profile_fraction[0] != 0. or profile_fraction[-1] != 1.
                or np.any(np.diff(profile_t) <= 0.) or np.any(np.diff(profile_fraction) <= 0.)):
            raise ValueError('Miller 阻断驱动须为有限且严格递增的完整过渡')
        rise = float(profile_t[-1])
    drive_tau = rise / math.log(9.) if drive_shape == 'first_order_10_90' else 0.
    drive_start = _number(drive_delay_s, '阻断驱动起始延时')
    if drive_start and current:
        raise ValueError('阻断驱动起始延时仅适用于零初始换流电流')
    snubber_r = _number(snubber_R_ohm, '吸收电阻')
    snubber_c = _number(snubber_C_F, '吸收电容')
    clamp = None if clamp_V is None else _number(clamp_V, '理想钳位')
    if clamp is not None and clamp < max(initial, plateau):
        raise ValueError('理想钳位不得低于阻断平台或初始端压')
    if snubber_c > 0 and snubber_r <= 0:
        raise ValueError('RC 吸收电容大于零时须使用正电阻')

    points = _curve(capacitance_curve, '电压—电容曲线')
    voltage_axis, capacitance_axis = np.asarray(points, dtype=float).T
    maximum_voltage = float(voltage_axis[-1])
    result = dict(status='estimated', plateau_V=plateau, peak_V=None, spike_V=None,
                  peak_delay_s=None, frequency_Hz=None, clamped=False,
                  curve_max_V=maximum_voltage, charge_at_peak_C=None, energy_at_peak_J=None,
                  device_charge_at_peak_C=None, device_energy_at_peak_J=None)
    if maximum_voltage < max(initial, plateau):
        return dict(result, status='outside_curve')
    if inductance <= 0:
        return dict(result, status='missing_inductance')

    def capacitance(voltage):
        # The upper-domain event prevents publication of an extrapolated value.
        return float(np.interp(voltage, voltage_axis, capacitance_axis)) + parallel

    time_scale = math.sqrt(inductance * capacitance(plateau))
    period = 2. * math.pi * time_scale
    result['frequency_Hz'] = 1. / period
    def answer(peak, delay, clamped, status='estimated'):
        device_charge, device_energy = _charge_energy(points, peak)
        return dict(result, status=status, peak_V=peak, spike_V=max(0., peak - plateau),
                    peak_delay_s=delay, clamped=clamped,
                    charge_at_peak_C=device_charge + parallel * peak,
                    energy_at_peak_J=device_energy + .5 * parallel * peak ** 2,
                    device_charge_at_peak_C=device_charge, device_energy_at_peak_J=device_energy)

    if current == 0 and initial == plateau:
        return answer(plateau, 0., False, 'no_excitation')

    settling = drive_tau * math.log(1e6) if drive_tau else rise
    end = drive_start + settling + 6. * period
    if duration_s is not None:
        end = min(end, _number(duration_s, '观察时间'))
        if end <= drive_start:
            return dict(result, status='window_limited')

    def snubber_current(voltage, capacitor_voltage):
        return (voltage - capacitor_voltage) / snubber_r if snubber_c else 0.

    def blocking_drive(elapsed):
        if drive_tau:
            return initial - (plateau - initial) * math.expm1(-elapsed / drive_tau)
        if drive_shape == 'vendor_miller_charge':
            return initial + (plateau-initial)*float(np.interp(elapsed, profile_t, profile_fraction))
        if rise:
            return initial + (plateau - initial) * min(elapsed / rise, 1.)
        return plateau

    def rhs(time, state):
        check_calculation_cancelled()
        branch_i, voltage, capacitor_voltage = state
        shunt_i = snubber_current(voltage, capacitor_voltage)
        drive = blocking_drive(time-drive_start)
        return ((drive - voltage - resistance * branch_i) / inductance,
                (branch_i - shunt_i) / capacitance(voltage),
                shunt_i / snubber_c if snubber_c else 0.)

    def first_peak(_time, state):
        return state[0] - snubber_current(state[1], state[2])

    def curve_end(_time, state):
        return state[1] - maximum_voltage

    def clamp_hit(_time, state):
        return state[1] - clamp

    first_peak.terminal = not rise
    curve_end.terminal = clamp_hit.terminal = True
    first_peak.direction = -1.
    curve_end.direction = clamp_hit.direction = 1.
    active_clamp = clamp is not None and clamp <= maximum_voltage
    events = (clamp_hit, first_peak, curve_end) if active_clamp else (first_peak, curve_end)
    trace = None
    if active_clamp and clamp == initial and current > 0:
        peak, delay, clamped = clamp, 0., True
    else:
        solution = solve_ivp(rhs, (drive_start, end), (current, initial, initial), method='Radau',
                             rtol=1e-7, atol=(1e-10, 1e-8, 1e-8),
                             max_step=period / 32., events=events)
        if not solution.success:
            return dict(result, status='solver_failed')
        # A smooth drive may have zero slope at exactly t=0. A peak there is
        # not a measured peak if the port has not yet moved from its rest value.
        clamped = active_clamp and bool(len(solution.t_events[0]))
        curve_limit = bool(len(solution.t_events[-1]))
        peak_events = solution.t_events[1 if active_clamp else 0]
        peak_states = solution.y_events[1 if active_clamp else 0]
        candidates = ((float(state[1]), float(time)) for time, state in zip(peak_events, peak_states)
                      if time > drive_start and state[1] >= plateau)
        crest = next(candidates, None)
        end_voltage, end_time = float(solution.y[1, -1]), float(solution.t[-1])
        if curve_limit and not clamped and crest is None:
            return dict(result, status='outside_curve')
        if crest is not None:
            # The first established crest is the event of interest. Lossless
            # ringing repeats the same crest, up to numerical integration error.
            peak, delay = crest
            clamped = False
        elif clamped:
            peak, delay = clamp, end_time
        elif end_time >= drive_start + rise and abs(end_voltage - plateau) <= max(1e-6, plateau * 1e-5):
            peak, delay = plateau, end_time
        else:
            return dict(result, status='window_limited')
        if include_trace:
            # Keep a local window and the event-resolved peak. No simulated
            # times or voltages are used to shift, scale, or extend this trace.
            stop = max(delay, min(end_time, drive_start + rise + 2. * period))
            mask = solution.t <= stop
            sample_t, sample_v = solution.t[mask], solution.y[1, mask]
            if sample_t.size > 240:
                display_t = np.linspace(drive_start, stop, 240)
                sample_v = np.interp(display_t, solution.t, solution.y[1])
                sample_t = display_t
            point = np.searchsorted(sample_t, delay)
            if delay > 0. and (point == sample_t.size or sample_t[point] != delay):
                sample_t = np.insert(sample_t, point, delay)
                sample_v = np.insert(sample_v, point, peak)
            if drive_start > 0.:
                sample_t = np.insert(sample_t, 0, 0.)
                sample_v = np.insert(sample_v, 0, initial)
            trace = dict(time_s=sample_t.tolist(), voltage_V=sample_v.tolist(),
                         reference='design_gate_command_start' if drive_start else 'design_blocking_drive_start')
    output = answer(peak, delay, clamped)
    if trace is not None:
        output['trace'] = trace
    return output


def _winding_adjustment(op, index, ratio, count, entry, primary_series_H):
    model = op.get('qr_coupled_model') or op.get('coupled_model') or {}
    matrix = np.asarray(model.get('L', []), dtype=float)
    resistance = np.asarray(model.get('R', []), dtype=float)
    copper = float(resistance[index]) if resistance.shape == (count + 1,) else None
    if 'leakage_H' in entry:
        return entry['leakage_H'], copper, '该端口独立输入'
    if matrix.shape == (count + 1, count + 1):
        if model.get('ideal_fallback'):
            return 0., copper, '理想绕组'
        if index and not entry.get('qrr_C'):
            # QR demagnetization leaves the other outputs blocking. Only
            # the primary is voltage-driven by MOS turn-on. The primary PCB
            # series L is outside the magnetic model and enters its self term.
            leakage = matrix[index, index] - matrix[index, 0] ** 2 / (matrix[0, 0] + primary_series_H)
            return max(0., float(leakage)), copper, '互感矩阵，原边受驱动，其他副边按反偏开路'
        rest = [i for i in range(count + 1) if i != index]
        leakage = matrix[index, index] - matrix[index, rest] @ np.linalg.solve(
            matrix[np.ix_(rest, rest)], matrix[rest, index])
        return max(0., float(leakage)), copper, '互感矩阵，其他端口短路的驱动点漏感'
    primary = (op.get('clamp') or {}).get('L_leak')
    if primary is not None and (index == 0 or count == 1):
        return float(primary) / ratio ** 2, copper, '传统 K 漏感；单副边按匝比折算'
    return None, copper, '需提供端口实测漏感或有效互感矩阵'


def _estimate_port(parameters, points, current, initial, plateau, duration, *, include_trace=False):
    return estimate_edge(
        parameters['leakage_H'] + parameters['pcb_H'],
        parameters['pcb_ohm'] + (parameters['winding_dc_ohm'] or 0.) + parameters.get('device_series_ohm', 0.),
        points, parameters['parallel_capacitance_F'], current, plateau,
        initial_V=initial, clamp_V=parameters['clamp_V'], snubber_R_ohm=parameters['snubber_R_ohm'],
        snubber_C_F=parameters['snubber_C_F'], duration_s=duration, rise_s=parameters['edge_rise_s'],
        drive_delay_s=parameters.get('edge_drive_delay_s', 0.),
        drive_shape=parameters.get('edge_drive_shape', 'linear'),
        drive_profile=parameters.get('edge_drive_profile'),
        include_trace=include_trace)


def _bom_item(p, ref):
    items = (p.get('component_management') or {}).get('items') or {}
    fallback = items.get('D1') if ref == 'D_O1' and len(p.get('outputs') or [None]) == 1 else None
    return items.get(ref) or fallback or {}


def _vendor_junction_curve(p, ref, entry):
    """Read only a bound, frozen original diode card and generate its reverse Cj."""
    from hashlib import sha256
    from pathlib import Path
    from diode_charge import DiodeJunction
    from vendor_spice_models import diode_junction_parameters, normalize_models

    binding = ((p.get('parasitic_config') or {}).get('vendor_models') or {}).get(ref)
    if not binding:
        raise ValueError('该整流管未绑定原厂 SPICE 模型。')
    model = normalize_models({ref: binding})[ref]
    expected_hash = model.get('sha256')
    if not expected_hash:
        raise ValueError('原厂模型缺少已核对的 SHA-256，请重新导入并冻结模型文件。')
    bom = _bom_item(p, ref)
    part = str(bom.get('model') or '').strip()
    if not part or part.casefold() != model['part_number'].casefold():
        raise ValueError('原厂模型料号需与当前整流管 BOM 料号一致。')
    if entry.get('qrr_C'):
        raise ValueError('原厂零储存结电容估算与手填正 Qrr 不可同时启用。')
    data = Path(model['path']).expanduser().read_bytes()
    if sha256(data).hexdigest() != expected_hash:
        raise ValueError('原厂模型文件 SHA-256 已变。请重新导入并核对模型。')
    junction = DiodeJunction(**diode_junction_parameters(data, model['subcircuit'], model['pins']))
    if junction.transit_s:
        raise ValueError('原厂模型存在扩散储存电荷，当前局部零储存估算不适用。')
    rated = _observed_number(bom.get('voltage_V'))
    limits = [limit for limit in (rated, junction.breakdown_V) if limit is not None and limit > 0.]
    if not limits:
        raise ValueError('原厂结电容估算需要 BOM 反压额定值或模型击穿电压作为上限。')
    limit = min(limits)
    voltage = np.r_[0., np.geomspace(min(junction.potential_V / 100., limit / 100.), limit, 256)]
    points = np.column_stack((voltage, junction.depletion_capacitance(-voltage))).tolist()
    provenance = dict(source=model['source_url'], part_number=model['part_number'],
                      temperature_C=junction.temperature_C, device_series_ohm=junction.series_ohm,
                      vendor_junction=dict(library_sha256=expected_hash, subcircuit=model['subcircuit'],
                                           zero_bias_F=junction.junction_F,
                                           potential_V=junction.potential_V, grading=junction.grading,
                                           transit_s=junction.transit_s, reverse_limit_V=limit))
    return points, provenance


def _qr_prethreshold_drive(p, *, target_voltage=None, internal_gate_resistance=None,
                           vendor_gate_capacitance=None):
    """Charge the reviewed pre-Miller branch to a declared gate voltage."""
    if p.get('mos_charge_mode') != 'curve':
        return None
    charge_data = p.get('mos_charge_curve') or {}
    if not charge_data.get('reviewed'):
        return None
    vth, drive, rg = (_observed_number(p.get(k)) for k in ('Vth', 'Vgs', 'Rg'))
    target = vth if target_voltage is None else _observed_number(target_voltage)
    if internal_gate_resistance is not None:
        rg = internal_gate_resistance
    rdriver = _observed_number((p.get('spice_config') or {}).get('driver_resistance'))
    if (None in (vth, target, drive, rg, rdriver) or not 0. < vth <= target < drive or
            rg < 0. or rdriver <= 0.):
        return None
    from mos_gate_charge import branches, interpolate, validate_charge
    from scipy.optimize import brentq
    pre, _ = branches(validate_charge(charge_data))
    if not pre[0][0] <= target <= pre[-1][0]:
        return None
    charge = interpolate(pre, target)
    if charge <= 0.:
        return None
    gate_cap = charge / target if vendor_gate_capacitance is None else vendor_gate_capacitance
    rc_time = (rdriver + rg) * gate_cap
    command_rise = QR_GATE_COMMAND_RISE_S

    def ramp_gate(time):
        # From R*C*dVgs/dt + Vgs = Vdrive*t/Trise with Vgs(0)=0.
        return drive * (time + rc_time * math.expm1(-time / rc_time)) / command_rise

    gate_at_ramp_end = ramp_gate(command_rise)
    if target <= gate_at_ramp_end:
        delay = brentq(lambda t: ramp_gate(t) - target, 0., command_rise, xtol=1e-15)
    else:
        delay = command_rise + rc_time * math.log((drive - gate_at_ramp_end) / (drive - target))
    method = 'reviewed_gate_charge_rc' if vendor_gate_capacitance is None else 'vendor_gate_cgs_cgd_rc'
    return dict(method=method, delay_s=delay, command_rise_s=command_rise,
                threshold_V=vth, target_gate_V=target, gate_charge_at_target_C=gate_cap*target,
                gate_charge_at_threshold_C=interpolate(pre,vth), equivalent_gate_capacitance_F=gate_cap,
                drive_voltage_V=drive, driver_resistance_ohm=rdriver, internal_gate_resistance_ohm=rg)


def _vendor_mos_feedback(p):
    from hashlib import sha256
    from pathlib import Path
    from qr_miller_drive import read_feedback_capacitance
    from vendor_spice_models import normalize_models

    models = ((p.get('parasitic_config') or {}).get('vendor_models') or {})
    model = normalize_models({'Q1': models['Q1']})['Q1']
    digest = model.get('sha256')
    part = str(_bom_item(p, 'Q1').get('model') or '').strip()
    if not digest or not part or part.casefold() != model['part_number'].casefold():
        raise ValueError('原厂 MOS Miller 模型需要 SHA-256 与 BOM 料号吻合')
    data = Path(model['path']).expanduser().read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError('原厂 MOS Miller 模型 SHA-256 已变')
    points, rg, cgs = read_feedback_capacitance(data, model['subcircuit'], model['pins'])
    provenance = dict(library_sha256=digest, source_url=model['source_url'], subcircuit=model['subcircuit'],
                      part_number=model['part_number'], table_voltage_min_V=points[0][0],
                      table_voltage_max_V=points[-1][0], model_internal_gate_ohm=rg, model_Cgs_F=cgs)
    return points, provenance


def _row(p, op, index, child, common, entry, count, qr_gate, mos_feedback):
    primary = index == 0
    ref = DEVICES[index]
    event = 'mos_turnoff' if primary else 'diode_reverse'
    vin = float(op.get('V_in_bus', op['V_in']))
    clamp = op.get('clamp') or {}
    ratio = 1. if primary else float(child['N'])
    plateau = (float(clamp.get('V_plateau', vin + op['V_r'])) if primary else
               float(child.get('V_out_cap', child['V_out'])) + vin / ratio)
    leakage, copper, leakage_source = _winding_adjustment(op, index, ratio, count, entry,
                                                        common['lp_pcb'])
    rail = None if primary else common['rails'][index - 1]
    pcb_l = common['lp_pcb'] if primary else rail['l_pcb']
    pcb_r = common['rp_pcb'] if primary else rail['r_pcb']
    added_c = common['cw_primary'] if primary else rail['cw']
    snubber_r = common['snub_r_primary'] if primary else rail['snub_r']
    snubber_c = common['snub_c_primary'] if primary else rail['snub_c']
    rise, rise_source, drive_delay, drive_shape = 0., 'ideal_step', 0., 'linear'
    if not primary:
        if 'edge_rise_s' in entry:
            rise, rise_source = entry['edge_rise_s'], 'rectifier_input'
        elif not entry.get('qrr_C'):
            configured_tr = _observed_number(p.get('tr'))
            if configured_tr is not None and configured_tr > 0.:
                rise, rise_source = configured_tr, 'mos_turn_on_tr'
                if qr_gate:
                    drive_delay = qr_gate['delay_s']
                    drive_shape = 'first_order_10_90'
    has_clamp = primary and float(p.get('Kc', 0.)) > 1 and 'V_ceiling' in clamp
    clamp_voltage = float(clamp['V_ceiling']) if has_clamp else None
    duration = (1. - float(op['D']) if primary else float(op['D'])) * float(op['Ts'])
    parameters = dict(leakage_H=leakage, leakage_source=leakage_source, pcb_H=pcb_l,
                      pcb_ohm=pcb_r, winding_dc_ohm=copper, parallel_capacitance_F=added_c,
                      snubber_R_ohm=snubber_r, snubber_C_F=snubber_c,
                      clamp_V=clamp_voltage, edge_rise_s=rise, edge_rise_source=rise_source,
                      edge_drive_delay_s=drive_delay, edge_drive_shape=drive_shape,
                      source=entry.get('source', ''),
                      part_number=entry.get('part_number', ''), temperature_C=entry.get('temperature_C'))
    notes = []
    row = dict(ref=ref, event=event, plateau_V=plateau, peak_V=None, spike_V=None,
               frequency_Hz=None, clamped=False, status='estimated', parameters=parameters, notes=notes)
    bom_model = _bom_item(p, ref).get('model', '')
    entered_part = entry.get('part_number', '')
    vendor_capacitance = entry.get('capacitance_source') == 'vendor_junction'
    parameters['capacitance_source'] = 'vendor_junction' if vendor_capacitance else 'curve'
    if vendor_capacitance:
        try:
            points, provenance = _vendor_junction_curve(p, ref, entry)
        except OSError:
            notes.append('无法读取已绑定的原厂模型文件。')
            return dict(row, status='vendor_junction_unavailable')
        except ValueError as error:
            notes.append(str(error))
            return dict(row, status='vendor_junction_unavailable')
        parameters.update(provenance)
        notes.append('以 SHA-256 和 BOM 核对过的原厂结参数独立求解 Cj，结串联电阻计入换流阻尼。')
    elif entered_part and bom_model and entered_part.casefold() != str(bom_model).strip().casefold():
        notes.append(f'应力曲线料号 {entered_part} 与 BOM 料号 {bom_model} 不匹配。')
        return dict(row, status='part_mismatch')
    else:
        points = entry.get('capacitance_curve')
    if not points:
        notes.append('缺少器件微分电容曲线。')
        return dict(row, status='missing_curve')
    if leakage is None:
        notes.append(leakage_source)
        return dict(row, status='missing_inductance')
    if not parameters['source']:
        notes.append('器件微分电容数据未标注来源。')
    if bom_model and not parameters['part_number']:
        notes.append('应力曲线未标明料号，尚未核对与 BOM 同一器件。')
    if copper is None:
        notes.append('缺少绕组直流电阻证据，仅使用 PCB 串联电阻。')
    if clamp_voltage is not None and clamp_voltage < plateau:
        notes.append('采用的 RCD 钳位低于阻断平台，局部首峰估算未运行。')
        return dict(row, status='invalid_clamp')

    if primary:
        current = float(op.get('I_sw_off', op['I_sw_pk']))
        initial = plateau
        notes.append('初始电流为主开关关断电流；理想 RCD 钳位来自当前工作点。'
                     if has_clamp else '初始电流为主开关关断电流；未设理想 RCD 钳位。')
    else:
        qrr = 0. if vendor_capacitance else entry.get('qrr_C')
        trr = entry.get('trr_s')
        current = 2. * qrr / trr if qrr else 0.
        valley = max(vin - float(op['V_r']), 0.)
        initial = 0. if current else max(plateau - valley / ratio, 0.)
        parameters.update(qrr_C=qrr, trr_s=trr, recovery_conditions=entry.get('recovery_conditions', ''))
        parameters['turn_on_valley_V'] = valley
        if vendor_capacitance and qr_gate and 'edge_rise_s' not in entry and mos_feedback:
            from qr_miller_drive import blocking_drive

            gate_points, source = mos_feedback
            miller = _observed_number(p.get('Vgp_on'))
            valley_cgd = float(np.interp(valley, *np.asarray(gate_points).T))
            miller_entry = None if miller is None else _qr_prethreshold_drive(
                p, target_voltage=miller, internal_gate_resistance=source['model_internal_gate_ohm'],
                vendor_gate_capacitance=source['model_Cgs_F']+valley_cgd)
            if miller_entry:
                try:
                    profile = blocking_drive(gate_points, valley_V=valley, miller_V=miller,
                                             driver_V=qr_gate['drive_voltage_V'],
                                             series_ohm=qr_gate['driver_resistance_ohm']+source['model_internal_gate_ohm'])
                except ValueError as error:
                    notes.append(f'{error}，沿用原阻断驱动。')
                else:
                    rise = profile['rise_10_90_s']
                    rise_source = 'vendor_mos_cgd'
                    drive_delay = miller_entry['delay_s']
                    parameters.update(edge_rise_s=rise, edge_rise_source=rise_source,
                                      edge_drive_delay_s=drive_delay, edge_drive_shape='vendor_miller_charge',
                                      edge_drive_profile=profile, gate_prethreshold=dict(qr_gate),
                                      gate_miller_entry=miller_entry,
                                      vendor_mos_feedback=dict(source, configured_miller_V=miller,
                                                               gate_command_reference='start',
                                                               valley_Cgd_F=valley_cgd,
                                                               miller_charge_C=profile['miller_charge_C'],
                                                               gate_current_A=profile['gate_current_A']))
        if rise_source == 'mos_turn_on_tr':
            if drive_delay:
                parameters['gate_prethreshold'] = dict(qr_gate)
                notes.append('从驱动命令计时，以 MOS 栅电荷曲线及同一驱动电阻求得门极到阈值的充电延时。')
                notes.append('阻断源的一阶过渡采用主 MOS 的 90%→10% 漏源电压下降时间 tr。')
            else:
                notes.append('以工程中主 MOS 开通时间 tr 作为整流管阻断驱动的线性斜坡近似。')
        elif rise_source == 'vendor_mos_cgd':
            notes.append('从驱动命令开始计时，先按原厂输入电容充电至配置的 Miller 平台，再积分 Cgd 换流，保留低漏源电压尾段。')
        elif rise:
            notes.append('按整流管输入的上升时间建立阻断驱动斜坡。')
        else:
            notes.append('整流管阻断驱动采用理想阶跃。')
        if qrr is None:
            notes.append('按 QR 退磁后零电流完成换流，仅估算结电容充电。缺少储存反向恢复证据。')
        elif qrr > 0:
            notes.append('按 2·Qrr/trr 提供条件性恢复电流初值。Qrr 应为储存电荷，'
                         '结电容位移电荷已由 Cj 曲线计入。')
            if not entry.get('recovery_conditions'):
                notes.append('未记录 Qrr/trr 的正向电流、di/dt 和温度测试条件。')
        elif not vendor_capacitance:
            notes.append('用户明确选择零储存反向恢复电荷；仍计算结电容位移电流。')
        if not current:
            notes.append('整流管在 MOS 开通前已部分反偏，初始反压由无损 QR 谷底折算。')
    parameters.update(initial_current_A=current, initial_voltage_V=initial)
    result = _estimate_port(parameters, points, current, initial, plateau, duration,
                            include_trace=not primary and not current)
    row.update(result)
    if row['status'] == 'estimated' and not primary and parameters.get('qrr_C') is None:
        row['status'] = 'capacitive_only'
    if row['status'] == 'estimated' and not primary and entry.get('qrr_C', 0.) > 0:
        row['status'] = 'conditional_recovery'
    if row['status'] == 'estimated' and row['clamped']:
        row['status'] = 'ideal_clamp'
    if row['status'] == 'outside_curve':
        notes.append('平台或首波瓣超出器件曲线电压范围，未外推峰值。')
    if (row['peak_V'] is not None and snubber_c):
        notes.append('吸收支路电容按换流起点电压初始化。')
    return row


def evaluate(p, op, wf):
    """Return separate, JSON-safe stress rows for the current QR steady point."""
    from parasitics import resolved

    raw = (p.get('parasitic_config') or {}).get('switching_stress')
    config = normalize(raw)
    if p.get('topology') != 'QR-FLYBACK' or not config['enabled']:
        return None
    children = op.get('output_ops') or [op]
    count = len(children)
    common = resolved(p, count)
    qr_gate = _qr_prethreshold_drive(p)
    mos_feedback = None
    feedback_unavailable = None
    models = ((p.get('parasitic_config') or {}).get('vendor_models') or {})
    if (qr_gate and 'Q1' in models and any(entry.get('capacitance_source') == 'vendor_junction'
                                        for entry in config['devices'].values())):
        try:
            mos_feedback = _vendor_mos_feedback(p)
        except OSError:
            feedback_unavailable = '无法读取已绑定的原厂 MOS 模型。'
        except ValueError as error:
            feedback_unavailable = str(error)
    rows = [_row(p, op, index, child, common, config['devices'].get(DEVICES[index], {}), count, qr_gate, mos_feedback)
            for index, child in enumerate([op, *children])]
    if feedback_unavailable:
        for row in rows[1:]:
            if (row['parameters']['capacitance_source']=='vendor_junction' and
                    row['parameters']['edge_rise_source']!='rectifier_input'):
                row['parameters']['vendor_mos_feedback_unavailable'] = feedback_unavailable
                row['notes'].append('沿用原阻断驱动。'+feedback_unavailable)
    return dict(method=METHOD, scope=SCOPE, rows=rows)


def attach(p, op, wf):
    """Attach supplementary evidence without changing legacy scalar stresses."""
    result = evaluate(p, op, wf)
    if result is not None:
        op['switching_stress'] = result
    return result


def rectifier_prediction(op, rail=1):
    """Return the local reverse-stress calculation for a specific output."""
    return next((row for row in (op.get('switching_stress') or {}).get('rows', ())
                 if row['ref'] == f'D_O{rail}'), {})


def _observed_number(value):
    return (float(value) if isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) else None)


def _observed_window(value):
    if isinstance(value, (list, tuple)) and len(value) == 2:
        lo, hi = map(_observed_number, value)
        if lo is not None and hi is not None and 0 <= lo < hi:
            return [lo, hi]
    return None


def replay_diode_boundary(p, prediction, observed, *, use_design_plateau=False):
    """Replay the zero-stored-recovery port with independent RAW boundary voltages.

    Keep the out-of-sample design prediction intact. The caller may compare
    the diagnostic peak with the observed peak after this solve.
    """
    ref = prediction.get('ref')
    if prediction.get('event') != 'diode_reverse' or ref not in DEVICES[1:]:
        return None
    parameters = prediction.get('parameters') or {}
    if parameters.get('qrr_C') != 0. or parameters.get('leakage_H') is None:
        return None
    raw = (p.get('parasitic_config') or {}).get('switching_stress')
    config = normalize(raw)
    entry = config['devices'].get(ref, {})
    source = entry.get('capacitance_source', 'curve')
    if not config['enabled'] or source != parameters.get('capacitance_source', 'curve'):
        return None
    if source == 'vendor_junction':
        try:
            points, provenance = _vendor_junction_curve(p, ref, entry)
        except (OSError, ValueError):
            return None
        if provenance['vendor_junction'] != parameters.get('vendor_junction'):
            return None
    else:
        points = entry.get('capacitance_curve')
        if (not points or entry.get('qrr_C') != 0.
                or entry.get('part_number', '') != parameters.get('part_number', '')):
            return None
    observed = observed or {}
    initial = _observed_number(observed.get('initial_voltage_V'))
    plateau = _observed_number((prediction if use_design_plateau else observed).get('plateau_V'))
    edge = _observed_number(observed.get('event_s'))
    window = _observed_window(observed.get('window_s'))
    plateau_window = None if use_design_plateau else _observed_window(observed.get('plateau_window_s'))
    base = dict(method='qr-diode-initial-voltage-replay-v1' if use_design_plateau else 'qr-diode-raw-boundary-replay-v1',
                scope='simulation_conditioned_diagnostic', status='missing_boundary',
                peak_V=None, initial_voltage_V=initial, plateau_V=plateau,
                plateau_source='design' if use_design_plateau else 'simulation',
                window_s=window, plateau_window_s=plateau_window,
                note=('需要同次仿真的换流前反压、有效的观察区间和设计阻断平台。' if use_design_plateau else
                      '需要同次仿真的换流前反压、有效后续阻断平台及各自的观察区间。'))
    if (initial is None or plateau is None or not 0 <= initial <= plateau or plateau <= 0
            or edge is None or window is None or not window[0] <= edge < window[1]
            or (not use_design_plateau and (plateau_window is None or plateau_window[0] <= edge))):
        return base
    result = _estimate_port(parameters, points, 0., initial, plateau, window[1] - edge)
    return base | result | {
        'note': ('仅代入仿真换流前反压，沿用设计阻断平台、结电容、漏感及吸收网络。用于诊断开通相位的影响。'
                 if use_design_plateau else '起始反压和稳定阻断平台来自同一仿真事件。沿用设计的结电容、漏感及吸收网络，'
                 '用于识别换流边界差异。')}
