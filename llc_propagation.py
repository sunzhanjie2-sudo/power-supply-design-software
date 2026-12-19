"""Affine flows between LLC switching events, shared by shooting and plotting."""
from copy import copy
import math

import numpy as np

from calculation_scheduler import check_calculation_cancelled
import power_kernel

BRIDGES = ('on', 'high', 'low', 'slew')
LEVELS = 44


def guard_steps(tank):
    """Resolve bridge slew, tank oscillation and the fastest capacitor pole.

    Select the reference integrator up front on unusually stiff networks.
    No retry under a different numerical method after a failed solution.
    """
    if tank.rect_c or not 7 <= tank.size+3 <= 24:
        return None
    omega = 2*math.pi*tank.resonance
    rate = np.linalg.norm(tank.a, ord=np.inf)
    step = min(.025/omega, .5/tank.c['llc_fmax']/64, .25/max(1., rate))
    steps = np.full(4, step)
    if tank.ceq and tank.dead:
        steps[3] = min(step, .025/math.hypot(omega, 1/math.sqrt(tank.l*tank.ceq)))
    if (not np.isfinite(steps).all() or min(steps) <= 1.e-13 or
            .5/tank.c['llc_fmin']/step + tank.dead/steps[3] > 4096):
        return None
    return steps


def _flows(generators, steps, scale):
    """Tabulate exp(A h / 2**j) - I. Squaring increments avoids subtracting
    nearly equal matrices when refining a commutation time to sub-ps precision.
    """
    n = len(scale)
    a = np.array(generators) * np.repeat(steps, 3)[:, None, None]
    a = a * scale[None, None, :] / scale[None, :, None]
    small = a * 2.**(1-LEVELS)
    norm = np.linalg.norm(small, ord=np.inf, axis=(1, 2)).max()
    if not math.isfinite(norm) or norm > .25:
        raise ValueError('LLC 状态矩阵超出分段传播的数值范围')
    term = small
    inc = small.copy()
    for k in range(2, 14):
        term = term @ small / k
        inc += term
        if np.max(np.abs(term)) < 1e-17*norm:
            break
    table = np.empty((12, LEVELS, n, n))
    weights = scale[:, None]/scale[None, :]
    for j in reversed(range(LEVELS)):
        table[:, j] = inc*weights
        if j:
            inc = 2*inc + inc @ inc
    if not np.isfinite(table).all():
        raise ValueError('LLC 状态传播矩阵包含非有限量')
    return table


class Dense:
    """Evaluate only within this interval; never smooth a gate transition."""
    def __init__(self, row, flow):
        self.start, self.end = row[:2]
        self.x = row[4:]
        bridge = int(row[3])
        self.table = flow.table[3*bridge + int(row[2]) + 1]
        self.step = flow.steps[bridge]

    def __call__(self, t):
        scalar = np.ndim(t) == 0
        dt = np.ascontiguousarray(np.asarray(t, dtype=float) - self.start)
        if dt.ndim != 1 or len(dt) > 2**31-1:
            raise ValueError('LLC 时间坐标应为标量或一维数组')
        n = len(self.x)
        out = np.empty((len(dt), n-2))
        if power_kernel._LIB.llc_dense(n, self.step, self.table.ctypes.data,
                self.x.ctypes.data, len(dt), dt.ctypes.data, out.ctypes.data):
            raise ValueError('LLC 分段波形采样时刻越界')
        return out[0] if scalar else out.T


class HalfCycle:
    """Dimensionless matrix construction, physical SI coordinates at the ABI."""
    def __init__(self, tank, steps):
        self.n = n = tank.size+3
        if not 7 <= n <= 24 or tank.rect_c:
            raise ValueError('LLC 状态维数或结电容模式不适用')
        self.params = np.array([tank.amplitude, tank.dead, .5/tank.c['llc_fmax'],
                                tank.sense, tank.ramp, tank.ceq], dtype=float)
        self.steps = power_kernel._read(steps, (4,))
        # Extract homogeneous columns from the actual reference equations.
        # Removing the independent sources first avoids cancellation.
        linear = copy(tank)
        linear.amplitude = linear.vblock = linear.vf2 = 0.
        zero, basis = np.zeros(n-2), np.eye(n-2)
        generators = []
        self.gaps = np.empty((4, 2, n))
        for index, bridge in enumerate(BRIDGES):
            if bridge == 'slew' and not tank.ceq:
                bridge = 'high'  # Unreachable when Coss is zero.
            for rect in (-1, 0, 1):
                a = np.zeros((n, n))
                for i, x in enumerate(basis):
                    a[:-2, i] = linear.derivative(x, rect, bridge, 0.)
                a[:-2, -2] = linear.derivative(zero, rect, bridge, 1.)
                a[:-2, -1] = tank.derivative(zero, rect, bridge, 0.)
                generators.append(a)
            for i in range(n):
                model = tank if i == n-1 else linear
                x = basis[i] if i < n-2 else zero
                _, vp, out, _ = model.voltages(x, 0, bridge, float(i == n-2))
                clamp = model.n*(out + model.vblock + model.vf2)
                self.gaps[index, :, i] = vp-clamp, -vp-clamp
        self.table = _flows(generators, self.steps, np.r_[tank.scale, tank.amplitude, 1., 1.])

    def run(self, state, duration, load_step, save, threshold):
        from llc_model import Segment
        check_calculation_cancelled()
        x = np.empty(self.n)
        if np.shape(state) != (self.n-3,):
            raise ValueError('LLC 周期初始状态维数不匹配')
        if not math.isfinite(load_step) or (threshold is not None and not math.isfinite(threshold)):
            raise ValueError('LLC 负载扰动与触发阈值必须有限')
        x[:-3] = state
        x[-3:] = 0., load_step, 1.
        trace = np.empty((36, self.n+4)) if save else None
        info = np.empty(3)
        count = power_kernel._LIB.llc_half(self.n, self.steps.ctypes.data,
            self.table.ctypes.data, self.gaps.ctypes.data, self.params.ctypes.data,
            duration, threshold is not None, 0. if threshold is None else threshold,
            x.ctypes.data, power_kernel._address(trace), info.ctypes.data)
        check_calculation_cancelled()
        if count < 0:
            raise ValueError({-2: 'LLC 半周期内换流事件过密，请检查死区、寄生与工作区',
                              -3: 'LLC 换流搜索超出步数上限',
                              -4: 'LLC 状态出现非有限值'}.get(count, 'LLC 周期参数无效'))
        segments = []
        if save:
            for row in trace[:count]:
                if row[1] > row[0]+1.e-15:
                    segments.append(Segment(row[0], row[1], Dense(row, self),
                                            int(row[2]), BRIDGES[int(row[3])]))
        return x[:-3], info[0], segments, dict(residual_V=info[1], entry_current_A=state[0],
                                                threshold_V=info[2])
