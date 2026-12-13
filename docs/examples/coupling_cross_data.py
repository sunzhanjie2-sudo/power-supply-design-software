"""Reading views of the four-winding, three-output worked example."""
from pathlib import Path
import json

DATA = Path(__file__).with_name('coupling_cross_lesson.json')


def read_example():
    return json.loads(DATA.read_bytes())


def print_variants(book):
    """Show the two end stops and the same baseline in the printed three-row table."""
    return [v for v in book['variants'] if v['k12'] in (.992, book['baseline_k'], .998)]


def load_group(variant, vin, power2):
    return sorted((c for c in variant['cases'] if c['V_in']==vin and c['powers'][1]==power2),
                  key=lambda c: (c['powers'][0], c['powers'][2]))


def light_load_group(variant):
    return load_group(variant, 20, .05)


def group_span(cases, reference):
    values = [c['voltages'][1] for c in cases]
    return 100 * (max(values) - min(values)) / reference
