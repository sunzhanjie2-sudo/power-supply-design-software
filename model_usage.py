"""Read the published loss and ripple results, independently of evidence grades."""
from collections import Counter, defaultdict

from device_lut_models import cap_positions, part_group
from diode_curves import active_diodes
from example_models import MODES, describe_spec

RANKS = {'fixed': '第 1 档', 'curve': '第 2 档', 'multi': '第 3 档'}


def _counts(labels):
    return '，'.join(f'{count} 颗用{name}' for name, count in Counter(labels).items())


def _gate(p, gate):
    curve = '输出曲线族' if (p.get('mos_miller_curve') or {}).get('kind') == 'output_family' else '转移曲线'
    platform = {'curve': curve, 'current': '跨导估算', 'fixed': '固定平台'}.get(gate.get('mode'))
    if not platform:
        return ''
    charge = '栅电荷曲线' if gate.get('charge_mode') == 'curve' else '固定栅电荷'
    text = platform + ' + ' + charge
    if gate.get('extrapolations') or gate.get('charge_extrapolations'):
        text += '（有外推）'
    return text


def _temperature(record):
    return f"{record['temperature_C']:g} °C"


def _method(record):
    return '单工况曲线' if record.get('mode') == 'curve' else '多维表'


def _table_detail(record):
    source = {'原厂 SPICE': '原厂直流扫描', '规格书': '规格书估算',
              '合成示例': '合成演示'}.get(record['source'], record['source'])
    return (f"{record['property']}用{_method(record)} · {_temperature(record)} · {source}\n"
            f"{record['condition']} · {record['value_label']} {record['value']:.4g} {record['unit']}")


def _cap_results(p, result):
    for ref, side, rail, index in cap_positions(p):
        source = result if rail is None else result['outputs'][rail]
        rows = (source.get('capacitors') or {}).get(side, {}).get('caps', ())
        if index < len(rows):
            yield ref, rows[index]


def read_usage(p, result):
    """Return a compact summary and per-part details for one solved input endpoint.

    The presence of a table or a saved curve in the input is insufficient.
    Only the entries in the calculation log are described as lookups.
    """
    tables = defaultdict(dict)
    for entry in result.get('device_lut_usage', ()):
        tables[entry['ref']][entry['kind']] = entry
    details = {}
    lines = []
    llc = p['topology'] == 'LLC'
    semi = result['semi']
    gate = semi['switch'].get('gate') or {}
    gate_text = _gate(p, gate)
    diode_results = {r['ref']: r for r in result.get('diode_models', ())}
    cap_methods = []
    diode_methods = []
    mos_methods = []

    def part(ref, mode, info):
        details[ref] = dict(mode=mode, info=info)

    for ref, branch in (('Q1', 'switch'), ('Q2', 'auxiliary')):
        if branch not in semi or not semi[branch]:
            continue
        if llc and ref != 'Q1':
            continue
        rds = tables[ref].get('rds')
        method = _method(rds) if rds else '固定值'
        use_gate = ref == 'Q1' and bool(gate_text)
        curves = use_gate and (gate.get('mode') == 'curve' or gate.get('charge_mode') == 'curve')
        mode = method + '＋曲线' if curves and rds else '固定＋曲线' if curves else method
        label = '开关桥' if llc else ref
        voltage = f" · |Vgs| {abs(p['Vgs']):g} V" if rds and ref == 'Q1' else ''
        mos_methods.append(f'{label} {method} · {_temperature(rds)}{voltage}' if rds else f'{label} 固定导通电阻')
        notes = [] if rds else ['导通损耗用固定导通电阻。']
        if use_gate:
            notes.append(f'米勒平台与栅电荷用{gate_text}。')
        if llc:
            notes.append('整桥共用 Q1 的器件参数。')
        part(ref, mode, notes)

    lines.append(('导通电阻', '，'.join(mos_methods)))
    if llc:
        lines.append(('开关过程', 'LLC 桥式开关模型'))
    elif gate_text:
        lines.append(('Q1 驱动', gate_text))

    for d in active_diodes(p):
        ref = d['ref']
        vf = tables[ref].get('vf')
        data = diode_results.get(ref, {})
        notes = []
        if vf:
            mode = _method(vf)
            method = mode + ' · ' + _temperature(vf)
        else:
            mode = '伏安曲线' if data.get('model') == 'vf_if_curve' else '固定压降'
            method = mode
            notes.append('导通损耗用' + method + '。')
        if llc and ref == 'D1':
            notes.append('整流桥共用 D1 的器件参数。')
        diode_methods.extend([method] * len(part_group(p, ref)))
        part(ref, mode, notes)
    if diode_methods:
        lines.append(('二极管 Vf', _counts(diode_methods)))

    for ref, cap in _cap_results(p, result):
        curve = cap['impedance_model'] == 'curve'
        mode = '阻抗曲线' if curve else '固定 RLC'
        if tables[ref]:
            mode = '、'.join(x['value_label'] for x in tables[ref].values()) + ' 查表'
        cap_methods.append(mode)
        if curve:
            notes = [f"分流与发热用阻抗曲线 · 等效 ESR {cap['equivalent_esr_ohm']*1e3:.4g} mΩ"]
        else:
            notes = [f"{mode} · C {cap['C']*1e6:.5g} µF · ESR {cap['ESR']*1e3:.5g} mΩ"
                     f" · ESL {cap['ESL']*1e9:.5g} nH"]
        part(ref, mode, notes)
    if cap_methods:
        lines.append(('输入输出电容', _counts(cap_methods)))

    extras = []
    for ref, records in tables.items():
        if not records:
            continue
        row = details.setdefault(ref, dict(mode='多维表', info=[]))
        for kind, entry in records.items():
            if kind not in ('rds', 'vf', 'esr', 'cap'):
                label = f"{ref} {entry['property']}"
                extras.append(label+'（仅参考）' if kind in ('crss','ciss') else label)
                if '多维表' not in row['mode']:
                    row['mode'] += '＋多维表'
        row['info'][:0] = [_table_detail(item) for item in records.values()]
    if extras:
        lines.append(('其他查表项', '、'.join(extras)))
    if any(u['source'] == '合成示例' for u in result.get('device_lut_usage', ())):
        lines.append(('数据来源', '含合成演示数据，选型前请换成实际器件。'))

    for ref, row in list(details.items()):
        row['info'] = '\n'.join(row['info'])
        for member in part_group(p, ref):
            details[member] = row
    state = describe_spec(p)
    mode = state['mode'] if state else 'custom'
    if not any(tables.values()):
        variable = any('曲线' in item['mode'] for item in details.values()) or gate.get('mode') == 'current'
        mode = 'custom' if variable else 'fixed'
    label = MODES.get(mode, '逐项配置')
    rank = '（'+RANKS[mode]+'）' if mode in RANKS else ''
    heading = f"本次计算采用{label}{rank} · 输入 {result['op']['V_in']:g} V"
    return dict(heading=heading, label=label, lines=lines, parts=details, count=sum(map(len, tables.values())))
