"""Reciprocal QR MOS charge primitive from verified original SPICE cards.

Only the validated ST voltage-fed MOS network is recognized. The caller must
supply the electrical boundary and establish period, load and control closure.
"""
from bisect import bisect_right
from dataclasses import dataclass, field
from hashlib import sha256
import math
import re

from qr_charge_cycle import DrainDampingRC
from qr_miller_drive import _literal, read_feedback_capacitance
from vendor_spice_models import _spice_cards, normalize_models, prepare_models


@dataclass(frozen=True)
class DifferentialCapacitance:
    points: tuple[tuple[float, float], ...]
    _voltage: tuple = field(init=False, repr=False)
    _capacitance: tuple = field(init=False, repr=False)
    _slopes: tuple = field(init=False, repr=False)

    def __post_init__(self):
        if len(self.points) < 2:
            raise ValueError('差分电容表需要至少两个点')
        voltage, capacitance = zip(*self.points)
        if (any(not math.isfinite(v) or v < 0. for v in voltage)
                or any(not math.isfinite(c) or c <= 0. for c in capacitance)
                or any(right <= left for left, right in zip(voltage, voltage[1:]))):
            raise ValueError('差分电容表需要非负递增电压和正电容')
        slopes = tuple((cb-ca)/(vb-va) for va,vb,ca,cb in
                       zip(voltage, voltage[1:], capacitance, capacitance[1:]))
        object.__setattr__(self, '_voltage', voltage)
        object.__setattr__(self, '_capacitance', capacitance)
        object.__setattr__(self, '_slopes', slopes)

    def __call__(self, voltage):
        index = bisect_right(self._voltage, voltage)-1
        if index < 0:
            return self._capacitance[0]
        if index >= len(self._slopes):
            return self._capacitance[-1]
        return self._capacitance[index]+self._slopes[index]*(voltage-self._voltage[index])


@dataclass(frozen=True)
class PackageBranch:
    inductance_H: float
    parallel_ohm: float


@dataclass(frozen=True)
class VendorQRMos:
    """Positive intrinsic Vds/Vgs and drain-to-source channel current."""

    cgd: DifferentialCapacitance
    cds: DifferentialCapacitance
    cgs_F: float
    internal_gate_ohm: float
    threshold_V: float
    gate_voltage_limit_V: float
    gm_saturation: float
    gm_linear: float
    channel_length_per_V: float
    jfet_ohm: float
    source_ohm: float
    drift_base_ohm: float
    drift_current_coefficient: float
    drift_exponent: float
    drain_damping: DrainDampingRC
    package_drain: PackageBranch
    package_gate: PackageBranch
    package_source: PackageBranch
    library_sha256: str
    subcircuit: str

    def channel_current(self, vds_V, vgs_V):
        """Solve the voltage-fed triode/saturation law with the drift drop.

        The JFET branch uses its independently specified low-drop slope.
        Source resistance represents the explicit internal channel path.
        """
        if vgs_V <= self.threshold_V or vds_V == 0.:
            return 0.
        terminal = abs(vds_V)
        overdrive = min(vgs_V, self.gate_voltage_limit_V)-self.threshold_V
        saturation = .5*self.gm_saturation*overdrive**2
        transition = overdrive*self.gm_saturation/self.gm_linear
        channel_coefficient = self.gm_linear/self.gm_saturation
        r_base = self.jfet_ohm+self.source_ohm+self.drift_base_ohm
        high = min(saturation*(1.+self.channel_length_per_V*terminal), terminal/r_base)
        low = 0.
        current = min(high, terminal/(r_base+self.drift_current_coefficient+1./(self.gm_linear*overdrive)))
        for _ in range(8):
            drift = self.drift_current_coefficient*current**self.drift_exponent
            junction = max(terminal-(r_base+drift)*current, 0.)
            modulation = 1.+self.channel_length_per_V*junction
            if junction < transition:
                quadratic = .5*self.gm_linear*junction*(2.*overdrive-channel_coefficient*junction)
                expected = modulation*quadratic
                conductance = (self.channel_length_per_V*quadratic+
                               modulation*self.gm_linear*(overdrive-channel_coefficient*junction))
            else:
                expected = modulation*saturation
                conductance = self.channel_length_per_V*saturation
            residual = current-expected
            if abs(residual) < 2e-9*max(1., current):
                break
            if residual > 0.:
                high = current
            else:
                low = current
            gradient = 1.+conductance*(r_base+(1.+self.drift_exponent)*drift)
            step = current-residual/gradient
            current = step if low < step < high else .5*(low+high)
        return math.copysign(current, vds_V)

    def voltage_rates(self, vds_V, drain_charge_A, gate_charge_A):
        """Solve the reciprocal capacitance matrix after non-capacitive currents."""
        cgd = self.cgd(vds_V)
        drain = self.cds(vds_V)+cgd
        gate = self.cgs_F+cgd
        determinant = drain*gate-cgd*cgd
        return ((gate*drain_charge_A+cgd*gate_charge_A)/determinant,
                (drain*gate_charge_A+cgd*drain_charge_A)/determinant)


def _required(cards, expression):
    matches = [match for card in cards if (match := re.fullmatch(expression, card, re.IGNORECASE))]
    if len(matches) != 1:
        raise ValueError('原厂 MOS 缺少对应 QR 周期模型所需的唯一器件方程')
    return matches[0]


def _parameters(cards):
    names = {'vth0', 'kpsat0', 'kplin0', 'rs', 'rx', 'rpa', 'a', 'b', 'c', 'drs'}
    values = {}
    for card in cards:
        if card.casefold().startswith('.param '):
            for key, literal in re.findall(r'(\w+)\s*=\s*(\S+)', card[6:]):
                key = key.casefold()
                if key in names:
                    if key in values:
                        raise ValueError('原厂 MOS 沟道参数存在重复声明')
                    values[key] = _literal(literal)
    if values.keys() != names or min(values.values()) <= 0.:
        raise ValueError('原厂 MOS 沟道参数缺项或越界')
    return values


def _network(cards):
    # Validate the electrical forms before substituting parameters in Python.
    checked = (
        'g_rs ss s value={r_s(v(tj))*v(ss,s)*rs}',
        '.func r_s(t) {drs*((t+273)/300)^(unt)}',
        '.func vth1(x) {vth0-vthx*(x-27)}',
        '.func kpsat(x) {kpsat0*((x+273)/300)^(ksat)}',
        '.func kplin(x) {kplin0*((x+273)/300)^(klin)}',
        '.func un(t) {b*((t+273)/300)^(unt)}',
        'g_rmos d1x dd value={((un(v(tj))*(v(d1y,d)))/(c+rpa*((i(v_sense)^a))**rx))}',
        'rd d1y d1x {rd}',
        'j1 d1k 3x dzz jfet',
        'e22 402 502 value {v(ss,d1k)}',
        'v22 502 0 0',
        'e_eds d_dedep edep value {-v(aa,0)*2e3}',
    )
    canonical = [''.join(card.casefold().split()) for card in cards]
    if any(canonical.count(''.join(x.split())) != 1 for x in checked):
        raise ValueError('原厂 MOS 文件的电容、电阻或沟道支路与已验证结构不同')
    channel = ('gmosdsvalue{((if((limit((v(g,s)),-{limit},{limit}))<vth1(v(tj)),0,'
        'if(abs(v(d,s))<((limit((v(g,s)),-{limit},{limit}))-vth1(v(tj)))*kpsat(v(tj))/kplin(v(tj)),'
        '(1+v(l)*abs(v(d,s)))*sgn(v(d,s))*(kplin(v(tj))/2*abs(v(d,s))*'
        '(2*((limit((v(g,s)),-{limit},{limit}))-vth1(v(tj)))-kplin(v(tj))/kpsat(v(tj))*abs(v(d,s)))),'
        '(1+v(l)*abs(v(d,s)))*sgn(v(d,s))*(kpsat(v(tj))/2*'
        '((limit((v(g,s)),-{limit},{limit}))-vth1(v(tj)))^2)*1))))}')
    rows = [card for card in canonical if card.startswith('gmosdsvalue')]
    limits = [re.search(r'limit\(\(v\(g,s\)\),-(\S+?),\1\)', row) for row in rows]
    if (len(rows) != 1 or limits[0] is None or
            rows[0] != channel.replace('{limit}', limits[0][1])):
        raise ValueError('原厂 MOS 沟道方程超出已验证的线性区与饱和区模型')
    return _literal(limits[0][1])


def vendor_mos_parameters(data, subcircuit, pins, *, temperature_C=27.):
    """Extract a checked, 27 °C vendor MOS primitive from the original bytes."""
    if temperature_C != 27.:
        raise ValueError('原厂 QR MOS 周期模型仅在标称 27°C 验证')
    cgd, rg, cgs = read_feedback_capacitance(data, subcircuit, pins)
    cards = _spice_cards(data)
    start = next(i for i, card in enumerate(cards) if card.casefold().split()[:2] ==
                 ['.subckt', subcircuit.casefold()])
    end = next(i for i in range(start+1,len(cards)) if cards[i].casefold().startswith('.ends'))
    drain, gate, source = map(re.escape, cards[start].casefold().split()[2:])
    body = cards[start+1:end]
    channel_limit = _network(body)
    p = _parameters(body)
    scale = _literal(_required(body,r'gcdg2\s+d1k\s+s\s+value\s*\{(\S+)\*v\(alfa2\)\*i\(v22\)\*1e12\}')[1])
    reference = _literal(_required(body,r'cref2\s+402\s+0\s+(\S+)')[1])
    table = _required(body,r'ecap2\s+alfa2\s+0\s+table\s*=\s*\{v\(d1k,ss\)\}\s*(.+)')[1]
    points = re.compile(r'\(\s*(\S+?)\s*,\s*(\S+?)\s*\)')
    if not math.isclose(reference, 1e-12, rel_tol=1e-9) or points.sub('',table).strip():
        raise ValueError('原厂 MOS Cds 等效参考或表格结构与已验证模型不同')
    cds = tuple((_literal(v),scale*_literal(c)) for v,c in points.findall(table))
    jt = _required(body,r'\.model\s+jfet\s+njf\(beta=(\S+)\s+lambda=(\S+)\s+vto=(\S+)\s+is=(\S+)\)')
    beta, _, threshold, _ = map(_literal,jt.groups())
    jfet_parallel = _literal(_required(body,r'rjfet\s+d1k\s+dzz\s+(\S+)')[1])
    modulation = _literal(_required(body,r'v_lambda\s+l\s+0\s+(\S+)')[1])
    if channel_limit <= p['vth0'] or beta <= 0. or threshold >= 0. or jfet_parallel <= 0. or modulation < 0.:
        raise ValueError('原厂 MOS 沟道或 JFET 参数越界')
    damping = DrainDampingRC(_literal(_required(body,r'r_edep\s+d1k\s+d_dedep\s+(\S+)')[1]),
                            _literal(_required(body,r'c_cds\s+edep\s+ss\s+(\S+)')[1]))

    def branch(letter, pin, internal):
        inductance = _literal(_required(body,rf'l{letter}\s+{pin}\s+{internal}\s+(\S+)')[1])
        resistance = _literal(_required(body,rf'rl{letter}\s+{pin}\s+{internal}\s+(\S+)')[1])
        if min(inductance,resistance) <= 0.:
            raise ValueError('原厂 MOS 封装电感和并联阻尼需要正值')
        return PackageBranch(inductance,resistance)

    return VendorQRMos(DifferentialCapacitance(tuple(cgd)),DifferentialCapacitance(cds),cgs,rg,
                       p['vth0'],channel_limit,p['kpsat0'],p['kplin0'],modulation,
                       1./(2.*beta*abs(threshold)+1./jfet_parallel),1./(p['rs']*p['drs']),
                       p['c']/p['b'],p['rpa']/p['b'],p['a']*p['rx'],damping,
                       branch('d',drain,'d1k'),branch('g',gate,'g2'),branch('s',source,'ss'),
                       sha256(data).hexdigest(),subcircuit)


def bound_vendor_mos(parameters):
    """Use exactly the BOM-matched and hashed Q1 SPICE library in this project."""
    binding = ((parameters.get('parasitic_config') or {}).get('vendor_models') or {}).get('Q1')
    if not binding:
        raise ValueError('QR Q1 尚未绑定原厂 MOS 模型')
    models = normalize_models({'Q1':binding})
    component = (((parameters.get('component_management') or {}).get('items') or {}).get('Q1') or {})
    if not component.get('model') or not models['Q1'].get('sha256'):
        raise ValueError('QR 原厂 MOS 周期模型需同时具有器件 BOM 料号与 SHA-256')
    records, files = prepare_models(models,1,component_items={'Q1':component})
    device = records['Q1']
    return vendor_mos_parameters(files[device['file']],device['subcircuit'],device['pins'])
