"""Extract the explicit feedback capacitance from supported QR MOS model cards."""

import math
import re

import numpy as np

from vendor_spice_models import _SPICE_NUMBER, _UNIT_SCALE, _inspect, _spice_cards


_PAIR = re.compile(r'\(\s*([^\s,()]+)\s*,\s*([^\s,()]+)\s*\)')


def _literal(token):
    match = _SPICE_NUMBER.fullmatch(token)
    if not match or match[2].lower() not in _UNIT_SCALE:
        raise ValueError('Miller 表仅支持常量 SPICE 数值')
    value = float(match[1]) * _UNIT_SCALE[match[2].lower()]
    if not math.isfinite(value):
        raise ValueError('Miller 表含非有限数值')
    return value


def read_feedback_capacitance(data, subcircuit, pins):
    """Read one ST-style Ecap/Gcdg feedback branch, with verified polarity.

    The recognized network measures d(Vg-Vd)/dt using a 1 pF reference
    capacitor and injects it from drain to gate through a positive Vds-indexed
    gain. Arbitrary expression, nested, scaled or ambiguous models stay
    SPICE-only. It also checks the gate resistor connected to the package pin.
    """
    declared = _inspect(data)
    name = next((key for key in declared if key.casefold() == subcircuit.casefold()), None)
    if name is None or declared[name] != (3, 'vendor_subcircuit') or tuple(pins) != ('D', 'G', 'S'):
        raise ValueError('Miller 表需要匹配的 D/G/S 三端 MOS 子电路')
    cards = _spice_cards(data)
    start = next(i for i, card in enumerate(cards) if card.casefold().split()[:2] == ['.subckt', name.casefold()])
    header = cards[start].lower().split()
    end = next(i for i in range(start+1, len(cards)) if cards[i].lower().split()[0] == '.ends')
    body = cards[start+1:end]
    if len(header) != 5 or any(card.lower().startswith(('.subckt ', 'x')) for card in body):
        raise ValueError('Miller 表子电路结构不受支持')
    drain, gate, source = map(re.escape, header[2:])

    def single(pattern):
        matches = [match for card in body if (match := re.fullmatch(pattern, card, re.IGNORECASE))]
        if len(matches) != 1:
            raise ValueError('原厂 MOS 缺少唯一且可验证的 Cgd 反馈网络')
        return matches[0]

    single(rf'ld\s+{drain}\s+d1k\s+\S+')
    single(rf'lg\s+{gate}\s+g2\s+\S+')
    single(rf'ls\s+{source}\s+ss\s+\S+')
    single(r'rg1\s+g2\s+g\s+\{rg\}')
    rg = _literal(single(r'\.param\s+rg\s*=\s*(\S+)')[1])
    cgs = _literal(single(rf'cgs\s+g\s+{source}\s+(\S+)')[1])
    reference = _literal(single(r'cref\s+40\s+0\s+(\S+)')[1])
    single(r'e2\s+40\s+50\s+value\s*\{v\(g\s*,\s*d1k\)\}')
    single(r'v2\s+50\s+0\s+0')
    if not math.isclose(reference, 1e-12, rel_tol=1e-9) or rg < 0. or cgs <= 0.:
        raise ValueError('原厂 MOS Cgd 反馈缩放或栅极电阻不受支持')
    single(r'gcdg\s+d1k\s+g\s+value\s*\{v\(alfa\)\s*\*\s*i\(v2\)\s*\*\s*1e12\}')
    table = single(r'ecap\s+alfa\s+0\s+table\s*=\s*\{v\(d1k\s*,\s*ss\)\}\s*(.+)')[1]
    if _PAIR.sub('', table).strip():
        raise ValueError('原厂 MOS Cgd 表含未识别的数据')
    points = [(_literal(voltage), _literal(capacitance)) for voltage, capacitance in _PAIR.findall(table)]
    if (len(points) < 2 or any(v < 0. or c <= 0. for v, c in points)
            or any(a[0] >= b[0] for a, b in zip(points, points[1:]))):
        raise ValueError('原厂 MOS Cgd 表须为递增电压与正的差分电容')
    return points, rg, cgs


def blocking_drive(points, *, valley_V, driver_V, miller_V, series_ohm):
    """Return normalized blocking progress from independently integrated Qgd.

    Boundary values use the SPICE TABLE end hold below its first node. The
    valley must be covered at the upper end. Intermediate time points preserve
    shifts in the slope of Cgd, including the high-capacitance low-Vds tail.
    """
    if not 0. < valley_V <= points[-1][0] or not 0. <= miller_V < driver_V or series_ohm <= 0.:
        raise ValueError('QR 谷底电压或 Miller 栅极充电条件超出模型范围')
    voltage_nodes, cgd = np.asarray(points, dtype=float).T
    points_in_range = voltage_nodes[(voltage_nodes > 0.) & (voltage_nodes < valley_V)]
    voltage = np.unique(np.r_[0., points_in_range, np.linspace(0., valley_V, 257)])[::-1]
    capacitance = np.interp(voltage, voltage_nodes, cgd)
    charge = np.r_[0., np.cumsum(.5*(capacitance[:-1]+capacitance[1:]) * -np.diff(voltage))]
    current = (driver_V-miller_V)/series_ohm
    times = charge/current
    fraction = 1.-voltage/valley_V
    rise_time = float(np.interp(.9, fraction, times)-np.interp(.1, fraction, times))
    return dict(time_s=times.tolist(), fraction=fraction.tolist(), gate_current_A=current,
                miller_charge_C=float(charge[-1]), rise_10_90_s=rise_time)
