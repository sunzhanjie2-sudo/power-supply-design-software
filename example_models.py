"""Prepared conduction models. Only the built-in example loaders opt in.

The grid is embedded once per binding. A fixed selection retains the grid
disabled. A curve selection takes a 25 °C section of the *same* device.
"""
import json
from copy import deepcopy
from functools import lru_cache

from app_resources import resource_path
from device_lut import SCHEMA, bind, validate

MODES = {'fixed': '固定参数', 'curve': '单工况曲线', 'multi': '多维特性'}


@lru_cache(maxsize=1)
def _tables():
    path = resource_path('resources/components/example_conduction_tables.json')
    raw = json.loads(path.read_text(encoding='utf-8'))
    tables = {name: validate(t) for name, t in raw.items()}
    if any(name != t['model'] for name, t in tables.items()):
        raise ValueError('示例特性库料号与表内型号不一致')
    return tables


@lru_cache(maxsize=1)
def _gate_curves():
    from mos_curves import validate_curve
    from mos_gate_charge import validate_charge
    path = resource_path('resources/components/example_gate_curves.json')
    return {name: dict(mos_miller_curve=validate_curve(data['mos_miller_curve']),
                       mos_charge_curve=validate_charge(data['mos_charge_curve']))
            for name, data in json.loads(path.read_text(encoding='utf-8')).items()}


def gate_settings(mode, transfer, charge):
    # The bridge model has no gate charge segmentation. Use only populated inputs.
    options = {}
    if mode != 'fixed':
        if transfer:
            options['Q1:transfer'] = 'curve'
        if charge:
            options['Q1:charge'] = 'curve'
    return dict(mode='fixed', overrides=options)


def _demonstration(p, ref, kind):
    """Unnamed PCS architecture units only. No real part is implied."""
    if kind == 'rds':
        base = p['Rds_on']
        axes = [[25., 75., 125.], [8., 10., 12.], [0., 1., 5., 20., 50.]]
        values = [base * (1 + .004*(t-25)) * (10/g)**.25 * (1 + .002*(i-1))
                  for t in axes[0] for g in axes[1] for i in axes[2]]
        note = f'按 25 °C、10 V、1 A 的 {base*1000:g} mΩ 构造。温度系数 +0.4%/K，电流系数 +0.2%/A，驱动因子 (10/|Vgs|)^0.25。'
    else:
        from diode_curves import active_diodes
        pos = next(item for item in active_diodes(p) if item['ref'] == ref)
        rail = p['outputs'][pos['rail']-1] if pos['rail'] else p
        base = rail[pos['vf_key']]
        axes = [[25., 75., 125.], [0., .01, .1, 1., 5., 20., 50.]]
        values = [max(0., base*scale-.001*(t-25)) if scale else 0.
                  for t in axes[0] for scale in (0., .55, .8, 1., 1.2, 1.55, 2.)]
        note = f'按 25 °C、1 A 的 {base:g} V 构造，电流分段，温度系数 −1 mV/K。'
    return dict(schema=SCHEMA, kind=kind, manufacturer='教学示例', model='未指定料号 · '+ref,
                version='合成 v1', source='合成示例', axes=axes, values=values,
                evidence='架构演示，未指定实物器件。'+note+'仅演示档位差异。')


def prepare(config, *, demonstration=False):
    """Leave saved projects, explicitly supplied bindings and LDOs alone."""
    if 'device_luts' in config or not config.get('topology'):
        return config
    from ldo import is_ldo
    if is_ldo(config):
        return config
    from design_engine.specification import load_spec
    from device_lut_models import targets
    p = load_spec(config)
    items = (p.get('component_management') or {}).get('items', {})
    bank = {}
    for ref, kinds in targets(p).items():
        kind = next((k for k in kinds if k in ('rds', 'vf')), None)
        if not kind:
            continue
        model = items.get(ref, {}).get('model', '').strip()
        if not model and demonstration:
            table = _demonstration(p, ref, kind)
        else:
            table = _tables().get(model)
            if table is None or table['kind'] != kind:
                # A user's replacement part must not inherit a previous part's data.
                continue
        bank[ref+':'+kind] = bind(table, 75., preset='multi')
    if not bank:
        return config
    result = dict(config, device_luts=bank)
    if 'Q1:rds' in bank and p['topology'] != 'LLC':
        curves = _gate_curves().get(bank['Q1:rds']['table']['model'], {})
        for key, data in curves.items():
            if not result.get(key):
                result[key] = deepcopy(data)
    result['device_curve_settings'] = gate_settings('multi', result.get('mos_miller_curve'),
                                                     result.get('mos_charge_curve'))
    return result


def selection(bank):
    """Empty means a legacy project. A manual override is never called a preset."""
    choices = {b['preset'] if b['enabled'] else 'fixed' for b in bank.values() if 'preset' in b}
    if not choices:
        return ''
    if len(choices) > 1 or any(b['enabled'] and 'preset' not in b for b in bank.values()):
        return 'custom'
    return choices.pop()


def describe(bank, settings, transfer, charge, capacitors):
    from capacitor_impedance import CURVE_FIELD, active_curve
    mode = selection(bank)
    if not mode:
        return None
    caps = [cap for cap in capacitors if cap.get(CURVE_FIELD)]
    if (settings != gate_settings(mode, transfer, charge) or
            any(bool(active_curve(c)) != (mode != 'fixed') for c in caps)):
        mode = 'custom'
    entries = [b for b in bank.values() if 'preset' in b]
    temps = sorted({b['temperature_C'] for b in entries})
    temp = f'{temps[0]:g} °C' if len(temps)==1 else '各位号设定温度'
    detail = {'multi': f'按 {temp} 和电流查表，MOS 同时取驱动电压',
              'curve': '取 25 °C、当前驱动电压下的电流曲线',
              'fixed': '使用原 Rds、Vf 和固定 RLC，保留全部曲线',
              'custom': '已单独调整，选择档位可重新统一计算项'}[mode]
    note = f'导通损耗 · {len(entries)} 项。{detail}。'
    if mode in ('curve','multi') and transfer and charge:
        note += 'Q1 使用转移与栅电荷曲线。'
    if caps and mode in ('curve', 'multi'):
        note += f'{len(caps)} 颗电容使用阻抗曲线。'
    if mode != 'fixed':
        sources = {b['table']['source'] for b in entries if b['enabled']}
        names = {'原厂 SPICE':'原厂直流扫描', '规格书':'规格书估算', '合成示例':'无料号 · 合成演示'}
        note += '、'.join(names.get(s, s) for s in sorted(sources))
    return dict(mode=mode, note=note, choices=MODES)


def describe_spec(p):
    capacitors = [*(p.get('input_capacitors') or [])]
    for rail in p.get('outputs') or [p]:
        capacitors.extend(rail.get('output_capacitors') or [])
    return describe(p.get('device_luts', {}), p.get('device_curve_settings'),
                    p.get('mos_miller_curve'), p.get('mos_charge_curve'), capacitors)


def switch_bank(bank, mode):
    if mode not in MODES:
        raise ValueError('未知示例模型档位')
    if not selection(bank):
        raise ValueError('当前工程没有预置器件特性')
    # Replace bindings, never mutate tables or discard an imported alternative.
    return {key: (dict(b, enabled=mode != 'fixed', preset='multi' if mode == 'fixed' else mode)
                  if 'preset' in b else dict(b, enabled=False))
            for key, b in bank.items()}


def select(config, mode):
    """Return a standalone config for one calculation, also usable from Python."""
    from capacitor_impedance import CURVE_FIELD, MODE_FIELD
    result = deepcopy(config)
    result['device_luts'] = switch_bank(result.get('device_luts', {}), mode)
    result['device_curve_settings'] = gate_settings(mode, result.get('mos_miller_curve'),
                                                     result.get('mos_charge_curve'))
    for parent in (result, *(result.get('outputs') or [])):
        for key in ('input_capacitors', 'output_capacitors'):
            for cap in parent.get(key) or ():
                if cap.get(CURVE_FIELD):
                    cap[MODE_FIELD] = 'fixed' if mode == 'fixed' else 'curve'
    return result
