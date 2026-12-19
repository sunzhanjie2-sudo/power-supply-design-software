"""Engineering regression limits for the three 300 W benchmark snapshots only.

Keep the original field-by-field comparator independent. This check also
requires matching operating modes, crossover counts and engineering decisions.
"""
import argparse
import gzip
import json
from pathlib import Path

import numpy as np


def verify(reference, candidate):
    maxima = {}
    checked = 0

    def same(a, b, path):
        if a != b:
            raise ValueError(f'{path}: {a} -> {b}')

    def delta(a, b, label, limit):
        x, y = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        same(x.shape, y.shape, label)
        difference = float(np.max(np.abs(x-y)))
        if not np.isfinite(difference) or difference > limit:
            raise ValueError(f'{name} {label}: {difference} > {limit}')
        maxima[label] = max(difference, maxima.get(label, 0.))

    for name in ('HALF_HHC', 'FULL_VCO', 'HALF_SPLIT'):
        def load(folder):
            with gzip.open(folder / (name+'.json.gz'), 'rt', encoding='utf8') as file:
                return json.load(file)
        old, old_pi = load(reference)
        new, new_pi = load(candidate)
        same(len(old), 2, name)
        np.testing.assert_allclose(new_pi, old_pi, rtol=1e-4, atol=1e-9, equal_nan=False)
        for a, b in zip(old, new, strict=True):
            for case in (a, b):
                if case['error'] or case['loop_error'] or not case['checks']:
                    raise ValueError(f'{name} {case["id"]} missing calculation')
            for key in ('id', 'V_in'):
                same(a[key], b[key], key)
            def decisions(case):
                return [(c['id'], c['state'], c['pass_']) for c in case['checks']]
            same(decisions(a), decisions(b), name)
            r, s = a['result'], b['result']
            x, y = r['op']['llc'], s['op']['llc']
            for key in ('control_mode', 'bridge', 'mode', 'protection_hit', 'regulation_ok',
                        'loop_valid', 'setpoint_reached', 'hhc_timing_ok', 'zvs_ok', 'gate_state'):
                same(x[key], y[key], key)
            for key, limit in (('frequency_Hz', .01), ('time_s', 1e-9), ('i_res_A', 1e-5),
                               ('i_rect_A', 1e-5), ('v_out_V', 1e-4), ('output_ripple_V', 1e-4),
                               ('switch_peak_V', .001), ('rectifier_reverse_peak_V', .001)):
                delta(x[key], y[key], key, limit)
            delta(r['P_total'], s['P_total'], 'loss_W', .001)
            delta(r['eta'], s['eta'], 'eta_fraction', 1e-5)
            u, v = r['loop'], s['loop']
            same(u['closed_loop_stable'], v['closed_loop_stable'], 'stable')
            same(u['min_pm'] > 45, v['min_pm'] > 45, 'PM > 45')
            same(len(u['all_crosses']), len(v['all_crosses']), 'crossover count')
            same(len(u['f']), 6000, 'frequency count')
            np.testing.assert_allclose(u['f'], v['f'], rtol=2e-8, atol=2e-10, equal_nan=False)
            delta(u['fc'], v['fc'], 'crossover_Hz', .01)
            delta(u['min_pm'], v['min_pm'], 'phase_margin_deg', .001)
            delta(u['phases'], v['phases'], 'phase_curve_deg', .01)
            for key in ('rise_voltage_V', 'fall_voltage_V'):
                delta(u['load_step'][key], v['load_step'][key], key, .001)
            checked += 1
    print('matching endpoint decisions:', checked)
    print(json.dumps(maxima, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('candidate', type=Path)
    args = parser.parse_args()
    verify(args.reference, args.candidate)
