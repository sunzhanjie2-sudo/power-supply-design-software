"""MP6005 PWM small-signal model at the sampled auxiliary winding.

The winding circuit resolves each rectifier/clamp commutation. The capacitor
voltages behind ESR are frozen within one switching period; their low-frequency
dynamics retain every physical series-RC branch. Quantities are in SI.
"""
import math
from functools import lru_cache

import numpy as np
from scipy.optimize import least_squares

from calculation_scheduler import check_calculation_cancelled
from coupled_flyback import _Circuit, _segment_integrals


# The verification deck tracks the auxiliary voltage for 3.5% of a PWM
# period before holding its final value. This is a modelling assumption.
APERTURE_FRACTION = .035


def _sampling_window(segments, duty, period, blank, fraction):
    """Find a whole tracking interval after turn-off and clamp commutation."""
    width = APERTURE_FRACTION * period
    blank_end = duty * period + blank
    windows = []
    for seg in segments:
        if seg.on or not seg.active or 0 in seg.active:
            continue
        start, end = max(blank_end, seg.t), seg.t + seg.dt
        if end <= start:
            continue
        # A secondary can cease conducting while another still carries load.
        if windows and start <= windows[-1][1] + period * 1e-12:
            windows[-1] = (windows[-1][0], end)
        else:
            windows.append((start, end))
    for start, end in reversed(windows):
        if end - start <= width:
            continue
        if fraction:
            sample = fraction * period
        else:
            sample = start + .9 * (end - start)
            if sample - width < start:
                sample = (start + width + end) / 2
        if sample - width >= start and sample < end:
            return sample, start, end
    raise ValueError('PSR 整个辅助采样窗须位于关断消隐后、副边仍导通且钳位换流已结束的区间；请核对实际保持时刻。')


def _cycle(circuit, start, voltage, duty, mutual, sample_fraction, blank):
    """One cycle at prescribed duty. Use the open auxiliary EMF, dot at return."""
    check_calculation_cancelled()
    end, segments = circuit.cycle(start, voltage, duty)
    on = [seg for seg in segments if seg.on and 0 in seg.active]
    demag = [seg for seg in segments if not seg.on and any(j > 0 for j in seg.active)]
    if not on or not demag:
        raise ValueError('PSR 周期没有有效的峰值电流或副边导通段')
    last = on[-1]
    ip = last.flow.values(last.initial, last.voltage, last.dt)[0][last.active.index(0)]
    last_valid = demag[-1].t + demag[-1].dt
    ts, first, last_time = _sampling_window(segments, duty, circuit.period, blank, sample_fraction)
    seg = next((s for s in demag if s.t <= ts < s.t+s.dt), None)
    if seg is None or 0 in seg.active:
        raise ValueError('PSR 采样落在钳位换流或副边截止区')
    idx = list(seg.active)
    current = seg.flow.values(seg.initial, seg.voltage, ts-seg.t)[0]
    resistance = circuit.dcr[idx] + circuit.rd[np.asarray(idx)-1]
    slope = np.linalg.solve(circuit.L[np.ix_(idx, idx)], seg.voltage - resistance*current)
    aux = -mutual[idx] @ slope
    charge = _segment_integrals(segments, circuit.count, squares=False)[0][1:]
    return end, charge/circuit.period, float(ip), float(aux), ts, seg.active, (first, last_time, last_valid)


@lru_cache(maxsize=12)
def _sampled_kernel(turns, copper, lp, coupling, vin, vf, blocking, loads, feed,
                    ron, rs, clamp, period, sense, ramp, na_ratio, aux_target,
                    sample_fraction, blank, targets, initial, duty0):
    """Solve winding periodicity, each rail's charge, and the actual FB setpoint."""
    turns, copper, vf, blocking, loads, feed, targets, initial = map(
        np.asarray, (turns, copper, vf, blocking, loads, feed, targets, initial))
    weights = np.r_[1., turns]
    matrix = lp*(coupling*np.outer(weights, weights)+(1-coupling)*np.diag(weights**2))
    mutual = lp*na_ratio*coupling*weights
    circuit = _Circuit(matrix, copper, vin, vf, feed, ron, rs, clamp, period)
    n = len(turns)
    vbase = targets+blocking
    load_current = targets/loads
    iscale = np.maximum(np.maximum(initial, load_current*2), .01)

    def operating(z):
        current = z[:n]*iscale
        terminal = z[n:2*n]*vbase
        iload = (terminal-blocking)/loads
        internal = terminal-feed*iload
        cycle = _cycle(circuit, current, internal, z[-1], mutual, sample_fraction, blank)
        return cycle, internal, iload

    def residual(z):
        (end, avg, _, aux, _, _, _), _, iload = operating(z)
        return np.r_[(end[1:]-z[:n]*iscale)/iscale,
                     (avg-iload)/np.maximum(load_current,.001), aux/aux_target-1]

    z0 = np.r_[initial/iscale, np.ones(n), duty0]
    lower = np.r_[np.zeros(n), np.maximum(.02,blocking/vbase), .005]
    upper = np.r_[np.full(n,40.), np.full(n,6.), .70]
    z0 = np.clip(z0, lower+1e-8, upper-1e-8)
    # A physically inactive rail may have zero charge derivative at the seed.
    # Lower secondary voltages to restart conduction before giving up.
    failure = ''
    for factor in (1., .97, .85):
        seed = z0.copy()
        seed[n:2*n] = np.maximum(lower[n:2*n]+1e-7, seed[n:2*n]*factor)
        try:
            fit = least_squares(residual, seed, bounds=(lower,upper), max_nfev=100,
                                xtol=1e-10, ftol=1e-10, gtol=3e-11)
        except ValueError as exc:
            failure = str(exc)
            continue
        if fit.success and max(abs(fit.fun)) < 2e-5:
            break
    else:
        raise ValueError(failure or 'PSR 绕组周期、电荷或辅助采样直流平衡未收敛')
    z = fit.x
    cycle, voltage, _ = operating(z)
    if abs(cycle[0][0]) > 1e-5*max(cycle[2],.01):
        raise ValueError('PSR 原边钳位电流在周期结束时尚未复位')
    duty = z[-1]
    if duty >= .70-1e-6 or rs*cycle[2] >= .160:
        raise ValueError('PSR 工作点触及 70% 占空比或典型 160 mV 峰值限流，线性 PWM 裕度无效')
    if rs*cycle[2] < .036:
        raise ValueError('PSR 实际绕组周期的采样峰值低于典型 36 mV，需按轻载调制复核')
    start = z[:n]*iscale
    state = np.r_[start, voltage, duty]
    scales = np.r_[iscale, vbase, 1.]

    def signals(x):
        end, avg, peak, aux, _, active, _ = _cycle(
            circuit, x[:n], x[n:2*n], x[-1], mutual, sample_fraction, blank)
        if active != cycle[5]:
            raise ValueError('PSR 采样接近二极管换流边界，局部导数不唯一')
        return np.r_[end[1:], avg, sense*(peak+ramp*x[-1]*period), aux]

    base = signals(state)
    def derivatives(step):
        columns = []
        for i, scale in enumerate(scales):
            dx = np.zeros_like(state)
            dx[i] = step*scale
            plus = signals(state+dx)
            if i < n and state[i] < dx[i]:
                columns.append((plus-base)/dx[i])
            else:
                columns.append((plus-signals(state-dx))/(2*dx[i]))
        return np.column_stack(columns)

    # A coarse perturbation can drive a small, positive end current to
    # zero. Recheck locally, with two consecutive agreements after a retry.
    # Changes of the sampled conducting set still fail in signals().
    coarse = derivatives(2e-5)
    previous_ok = False
    for refinement in range(6):
        step = 1e-5 / 2**refinement
        jac = derivatives(step)
        drift = float(np.max(np.linalg.norm((jac-coarse)*scales,axis=1)/
                             np.maximum(np.linalg.norm(jac*scales,axis=1),1e-7)))
        if not np.isfinite(drift) or not np.all(np.isfinite(jac)):
            raise ValueError('PSR 周期导数计算出现非有限值，需开关仿真复核')
        if drift <= .03 and (not refinement or previous_ok):
            break
        previous_ok = drift <= .03
        coarse = jac
    else:
        raise ValueError('PSR 周期导数在两档微扰下不一致，需开关仿真复核')
    check_calculation_cancelled()
    return jac, float(duty), float(cycle[4]/period), drift, tuple(z[n:2*n]*vbase), cycle[6], step


def build_sampled_loop(p, op, psr):
    import control as ct
    from types import SimpleNamespace
    from output_capacitors import build_output_filters
    from plants import Compensator2P2Z
    from voltage_nodes import input_drop, output_drop
    from winding_coupling import resolve_winding_geometry

    # The geometry resolver builds a winding-only record for single-output
    # projects. Its turns resolver must never receive the entire project as a rail.
    geo = resolve_winding_geometry(p, op, op.get('outputs') or None)
    rails = op.get('outputs') or [dict(p, id=1)]
    n = len(rails)
    turns = tuple(w['Ns']/geo['Np'] for w in geo['windings'])
    copper = (geo['R_dc_p'], *(w['R_dc'] for w in geo['windings']))
    target = np.array([r['V_out'] for r in rails])
    power = np.array([r['P_out'] for r in rails])
    if np.any(power <= 0):
        raise ValueError('PSR 周期环路需要各路有效负载或预负载')
    loads = target**2/power
    vf = tuple(r['Vf_diode'] for r in rails)
    block = np.array([output_drop(r) for r in rails])
    filters = build_output_filters(rails, loads, target+block)
    ncap = len(filters.A)
    idx = int(p.get('feedback_output',1))-1 if op.get('outputs') else 0
    clamp = float(p['Kc'])*(target[idx]+block[idx]+vf[idx])/turns[idx]
    children = op.get('output_ops') or [op]
    initial = tuple(max(0., child['I_L_min'])/ratio for child,ratio in zip(children,turns))
    period = float(op['Ts'])
    fraction = float(p.get('psr_sample_fraction',0.))
    if not math.isfinite(fraction) or not 0 <= fraction < 1:
        raise ValueError('PSR 采样位置须为 0（自动）或介于 0 和 1 之间的周期比例')
    check_calculation_cancelled()
    jac,duty,sample,drift,vc,window,step = _sampled_kernel(
        turns,copper,float(p['L']),math.sqrt(p['K']),p['V_in']-input_drop(p),
        vf,tuple(block),tuple(loads),tuple(np.diag(filters.D)),p['Rds_on'],p['Rs'],clamp,
        period,11.*p['Rs'],p.get('ma_slope',0.),psr['Na']/geo['Np'],
        2./psr['beta']+psr['Ireg']*psr['RfbH'],fraction,psr['sample_blank'],
        tuple(target),initial,float(op['D']))
    # Inverse Tustin for the sampled winding state only. The average rail
    # injection and the sampled EMF are distinct outputs of the same period.
    a, b = jac[:n,:n], jac[:n,n:]
    eye = np.eye(n)
    peak = jac[2*n]
    if peak[-1] <= 0 or np.linalg.cond(eye+a) > 1e10:
        raise ValueError('PSR 峰值比较器斜率或周期映射无法建立低频等效')
    inner_radius = float(max(abs(np.linalg.eigvals(a-np.outer(b[:,-1],peak[:n])/peak[-1]))))
    if inner_radius >= 1:
        raise ValueError(f'PSR 峰值电流内环周期谱半径 {inner_radius:.3g} ≥ 1，请复核斜坡补偿')
    inv = np.linalg.solve(eye+a,eye)
    ax = 2/period*(a-eye)@inv
    bx = 2/period*inv@b
    rows = 2*jac[n:,:n]@inv
    feedthrough = jac[n:,n:]-jac[n:,:n]@inv@b
    # Input columns are internal RC voltage and duty. Eliminate duty using
    # the actual peak comparator, then close the physical output RC branches.
    if feedthrough[n,-1] <= 0:
        raise ValueError('PSR 峰值电流比较器斜率非正')
    dx = -np.r_[rows[n],feedthrough[n,:n]@filters.C]/feedthrough[n,-1]
    du = 1/feedthrough[n,-1]
    coil = np.column_stack((ax,bx[:,:n]@filters.C))+np.outer(bx[:,-1],dx)
    injection = np.column_stack((rows[:n],feedthrough[:n,:n]@filters.C))+np.outer(feedthrough[:n,-1],dx)
    cap = np.column_stack((np.zeros((ncap,n)),filters.A))+filters.B@injection
    control = np.r_[bx[:,-1],filters.B@feedthrough[:n,-1]]*du
    sensed = np.r_[rows[-1],feedthrough[-1,:n]@filters.C]+feedthrough[-1,-1]*dx
    dynamics = np.vstack((coil,cap))
    gvc = ct.ss(dynamics,control[:,None],psr['beta']*sensed[None,:],
                [[psr['beta']*feedthrough[-1,-1]*du]])
    # First moment of the hold; the winding period map already contains the
    # within-period sample sensitivity, including direct feedthrough from PWM.
    gvc = gvc * ct.tf([-period/4,1.],[period/4,1.])
    gc = Compensator2P2Z(psr['KP'],psr['fz'],psr['fp']).get_transfer_function()
    first, last, demag_end = window
    review_reason = ''
    if op.get('mode') == 'DCM' or demag_end < period * (1 - 1e-8):
        review_reason = '断续导通的裕度用于补偿初选。请从同工况稳态波形确认逐周期有效采样，并用 FRA 复核。'
    note = (f'PSR 固定 PWM。FB 取自辅助绕组，功率输出共用一个反馈环。'
            f'有效退磁区间 {first/period:.1%}～{last/period:.1%}，'
            f'采样窗 {sample-APERTURE_FRACTION:.1%}～{sample:.1%}（占整个周期）。'
            '各绕组按换流求解，每颗输出电容分别计入 C 和 ESR。'
            '采样时刻为工程假设，漏感按标称 K 换算，钳位电压、二极管压降和 Rreg 补偿电流按工作点固定。'
            '忽略 ESL 和高频振铃，半周期保持延迟用于低频环路。'+review_reason)
    gvc._load_response_unavailable = 'PSR 返回辅助绕组采样值，物理端口负载阶跃需独立求解。'
    port_state = np.column_stack((np.zeros((n,n)),filters.C))+filters.D@injection
    gvc._psr_ports = ct.ss(dynamics,control[:,None],port_state,
                           (filters.D@feedthrough[:n,-1,None])*du)
    meta = dict(kind='mp6005-sampled-winding',experimental=True,feedback_output=idx+1,assumptions=note,
                outputs=[dict(id=j+1,name=r.get('name',f'OUT{j+1}'),voltage=float(vc[j]-block[j]))
                         for j,r in enumerate(rails)],
                esr_included=True,capacitor_banks=filters.banks,capacitor_states=ncap,state_count=len(dynamics),
                sample_fraction=sample,duty=duty,
                sampling_window=dict(mode='manual' if fraction else 'auto',start_s=(sample-APERTURE_FRACTION)*period,
                                     hold_s=sample*period,valid_from_s=first,valid_until_s=last,
                                     demag_end_s=demag_end,period_s=period),
                margin_review_reason=review_reason,
                inner_spectral_radius=inner_radius,reference_voltage=2.,
                derivative_error=drift,derivative_step=step,capacitor_voltages=list(vc))
    gvc._loop_metadata = meta
    return (gvc,gc,gvc*gc),SimpleNamespace(model_note=note,loop_metadata=meta)
