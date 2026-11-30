"""Power-supply names used by design report titles and default filenames."""
import math
import re


def design_report_title(spec, name=None):
    """Use the configured unit name, or derive one from its rated output."""
    label = ' '.join(str(name or '').split())
    if label:
        return label if label.endswith('设计报告') else label + '设计报告'

    topology = spec.get('topology')
    kind = {
        'QR-FLYBACK': '准谐振反激',
        'FLYBACK': '反激',
        'ACF-FORWARD': '有源钳位正激',
        'BUCK': 'Buck',
        'BOOST': 'Boost',
        'BUCK-BOOST': 'Buck-Boost',
        'LLC': '半桥LLC' if spec.get('llc_bridge') == 'half' else '全桥LLC',
    }.get(topology, '开关电源')
    # The project rating is the naming fallback. Auxiliary rail consumption
    # belongs in the power budget, without changing the project's rated name.
    power = spec.get('P_out')
    prefix = f'{power:g}W' if isinstance(power, (float, int)) and math.isfinite(power) and power > 0 else ''
    return prefix + kind + '设计报告'


def report_file_stem(title):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', title).strip(' .')
    if stem.endswith('设计报告') and len(stem) > 150:
        return stem[:146].rstrip(' .') + '设计报告'
    return stem[:150].rstrip(' .') or '开关电源设计报告'
