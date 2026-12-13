"""Apply reviewed component substitutions to the built-in isolated examples."""

from copy import deepcopy
from functools import lru_cache
import json
import math

from app_resources import resource_path


LOW_VOLTAGE_EXAMPLES = frozenset({
    '33W_3OUT_ACF_MP6005_COMPACT.json',
    '40W_CCM_3OUT_FLYBACK.json',
    '40W_CCM_FLYBACK.json',
})
QR_REFERENCE_EXAMPLE = '90W_QR_L6565_252_442V_REFERENCE.json'
_INPUT_FIELDS = (('Cin1', 'Rcin1', 'ESLin1'), ('Cin2', 'Rcin2', 'ESLin2'))


@lru_cache(maxsize=2)
def _catalog(kind):
    path = resource_path(f'resources/components/example_{kind}_parts.json')
    return json.loads(path.read_text(encoding='utf-8'))['parts']


def _replace_input_bank(config, old_models, new_models):
    bank = config.get('input_capacitors') or ()
    items = config['component_management']['items']
    for i, (old, new) in enumerate(zip(old_models, new_models)):
        ref = f'C_IN{i + 1}'
        item = items.get(ref, {})
        if i >= len(bank) or item.get('model') != old:
            continue
        part = _catalog('passive')[new]
        cap = part['calculation']
        nominal = bank[i].get('C')
        if nominal is None or not math.isclose(nominal, cap['C'], rel_tol=1e-8):
            continue
        bank[i].update(cap)
        config.update(zip(_INPUT_FIELDS[i], (cap['C'], cap['ESR'], cap['ESL'])))
        item.update({key: part[key] for key in ('manufacturer', 'model', 'package', 'conditions',
                                                'voltage_V', 'ripple_A', 'capacitor_type')})
        item['note'] = part['note'] + ' ' + part['sources'][0]['url']
        config.get('__real_parts', {}).get('selections', {}).get(ref, {}).update(key=new)


def personal_qr_with_margin(config):
    """Return an updated QR example in memory when its previous parts are present."""
    items = (config.get('component_management') or {}).get('items', {})
    if config.get('topology') != 'QR-FLYBACK' or not items:
        return config
    updated = deepcopy(config)
    q1 = updated['component_management']['items'].get('Q1', {})
    if q1.get('model') == 'STP80N340K6':
        part = _catalog('semiconductor')['STP15N95K5']
        params = part['calculator_parameters']
        updated.update(params, mos_manual_events={})
        q1.update({key: part[key] for key in ('manufacturer', 'model', 'package', 'voltage_V')})
        source = part['parameters']
        q1['conditions'] = (f"{part['source_document']}。Rds(on) 最大值条件为 {source['Rds_condition']}。"
                            f"栅电荷典型值条件为 {source['gate_charge_condition']}。")
        q1['note'] = part['note'] + ' ' + part['source_url']
        updated.setdefault('spice_config', {})['qr_cds_pf'] = params['Coss'] * 1e12
        updated['spice_config']['qr_coss_energy_pf'] = 38.  # ST DS9942, Table 5, 0–760 V
        if isinstance(updated.get('parasitic_config'), dict):
            updated['parasitic_config']['coss'] = params['Coss']
        updated.get('__real_parts', {}).get('selections', {}).get('Q1', {}).update(key=part['model'])
    _replace_input_bank(updated, ('B32774D4106K000',) * 2, ('B32774P6106K000',) * 2)
    qr_design_limits(updated)
    return updated


def qr_design_limits(config):
    """Add the nominal design brief to the two 60 V QR teaching circuits."""
    items = config['component_management']['items']
    if items.get('Q1', {}).get('model') != 'STP15N95K5':
        return
    config.setdefault('external_limits', {'outputs': {'1': dict(
        voltage_min=57., voltage_max=63., transient_pp=6.)}})
    if items.get('D_IN', {}).get('model') == 'STTH3R06S':
        items['D_IN'].setdefault('reverse_test_V', 450.)
    if items.get('D_B1', {}).get('model') == 'SS3H10-E3/57T':
        items['D_B1'].setdefault('reverse_test_V', 66.)
    if items.get('C_SN1', {}).get('model') == 'B32652A1332J000' and not items['C_SN1'].get('ripple_A'):
        part = _catalog('passive')['B32652A1332J000']
        items['C_SN1']['ripple_A'] = part['ripple_A']
        items['C_SN1']['conditions'] = part['conditions'] + '。本例仅作候选件初筛，派生电容值和实际频温另核。'
    for ref in ('Q1', 'D_IN', 'D_O1', 'D_O2', 'D_B1', 'D_SN1'):
        if ref in items:
            apply_current_budget(items[ref])


def apply_current_budget(item):
    """Per-part application budgets, not absolute maximum or surge ratings."""
    mos = {'STP15N95K5': 3., 'BSC500N20NS3GATMA1': 5., 'IRF9640PbF': 2.,
           'IPP65R190CFD7': 4., 'DMP6023LE-13': 3., 'CSD17577Q3A': 12., 'CSD17576Q5B': 25.}
    diode = {'STTH3R06S': 1.5, 'STTH8L06D': 4., 'SS3H10-E3/57T': 2.4,
             'ES3D-M3/57T': 2., 'US3M': 1., 'STPS5H100B-TR': 3., 'STPST10H100': 6.}
    model = item.get('model')
    if model in mos:
        key, label, budget = 'current_rms_A', '单颗 RMS', mos[model]
    elif model in diode:
        key, label, budget = 'current_avg_A', '单颗正向平均', diode[model]
    else:
        return
    if item.get(key) is None:
        item[key] = budget
        item['conditions'] = (f'示例设计预算 · {label} {budget:g} A，需按实板散热和结温复核。'
                              + item.get('conditions', ''))


def isolated_low_voltage_with_margin(config):
    """Replace the curated 330 µF/100 µF input pair with its 63 V equivalents."""
    updated = deepcopy(config)
    _replace_input_bank(updated, ('EEUFR1H331L', 'EEUFR1H101'),
                        ('EEUFR1J331', 'EEH-AZS1J101B'))
    return updated
