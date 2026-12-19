"""One resolution per operating point, private results across jobs and cache hits."""
import copy
import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()

import numpy as np
import transformer_turns
from capacitor_banks import normalize
from core_shape_catalog import list_core_shapes, winding_dimensions
from coupled_flyback import solve_coupled_flyback
from coupled_test_fixtures import configuration
from design_engine.snapshot_copy import snapshot_copy
from design_engine.specification import load_spec
from design_engine.service import calculate
from isolated_outputs import output_specs
from loss_model import compute_design
from power_stage import compute_operating_point


def example(name):
    return json.loads((ROOT/'examples'/(name+'.json')).read_bytes())


class ParameterReuseChecks(unittest.TestCase):
    def test_resolve_multi_winding_spec_once_per_design(self):
        for name in ('40W_CCM_3OUT_FLYBACK', '90W_QR_L6565_252_442V_REFERENCE',
                     '33W_3OUT_ACF_MP6005_COMPACT', 'MP6005_PSR_FLYBACK'):
            with self.subTest(example=name):
                p = load_spec(example(name))
                with patch.object(transformer_turns, 'resolve_output_turns',
                                  wraps=transformer_turns.resolve_output_turns) as resolve:
                    result = compute_design(p)
                self.assertEqual(resolve.call_count, 1)
                op = result['op']
                main = int(p['feedback_output']) - 1
                self.assertEqual(op['output_capacitors'], p['outputs'][main].get('output_capacitors'))
                self.assertEqual(op['output_turns']['Ns'], [row['Ns'] for row in op['outputs']])

    def test_psr_second_feedback_matches_independent_controller_resolution(self):
        from mp6005 import design_psr
        p = load_spec(example('MP6005_PSR_FLYBACK'))
        p['feedback_output'] = 2
        result = compute_design(p)
        transformer = result['mag']['transformer']
        reference = design_psr(p, result['op'], transformer)
        self.assertEqual(result['psr'], reference)
        self.assertEqual(reference['Ns'], p['outputs'][1]['Ns'])
        self.assertEqual(transformer['winding_lengths']['windings']['AUX']['turns'], reference['Na'])

    def test_automatic_turns_still_run_both_predesigns(self):
        p = configuration(6)
        with patch.object(transformer_turns, '_seed_operating_point',
                          wraps=transformer_turns._seed_operating_point) as seed:
            op = compute_operating_point(p)
        self.assertEqual(seed.call_count, 2)
        self.assertTrue(all(row['Ns'] == 0 for row in p['outputs']))
        self.assertEqual(op['outputs'], output_specs(p))
        self.assertTrue(all(row['Ns'] > 0 for row in op['outputs']))

    def test_direct_solver_uses_current_load_and_validates_new_input(self):
        p = configuration()
        nominal = compute_operating_point(dict(p, coupling_config=dict(enabled=False)))
        p['outputs'][1]['P_out'] = .65
        solved = solve_coupled_flyback(p, nominal)
        self.assertEqual(solved['outputs'][1]['P_out'], .65)
        self.assertEqual(nominal['outputs'][1]['P_out'], .5)
        p['outputs'][1]['P_out'] = -1.
        with self.assertRaisesRegex(ValueError, 'OUT2.P_out'):
            solve_coupled_flyback(p, nominal)

    def test_invalid_branch_not_coerced_during_bank_projection(self):
        with self.assertRaisesRegex(ValueError, 'OUT1'):
            normalize(dict(input_capacitors=[dict(C=1e-6)], outputs=[[]]))

    def test_copy_preserves_aliases_and_cycles_inside_one_snapshot_only(self):
        array = np.arange(5.)
        values = [{'curve': array, 'gain': -0.}]
        model = SimpleNamespace(values=values, array=array)
        original = dict(values=values, model=model, other=array)
        values.append(original)
        result = snapshot_copy(original)
        self.assertIs(result['values'][1], result)
        self.assertIs(result['model'].values, result['values'])
        self.assertIs(result['model'].array, result['other'])
        self.assertIs(result['values'][0]['curve'], result['other'])
        self.assertTrue(np.signbit(result['values'][0]['gain']))
        result['other'][0] = 77.
        self.assertEqual(array[0], 0.)
        self.assertIsNot(result['model'], model)

    def test_legacy_aggregate_and_custom_geometry_do_not_leak(self):
        p = configuration()
        p['outputs'][0]['custom_core_L'] = {'draft': [2, 3]}
        original = copy.deepcopy(p)
        op = compute_operating_point(p)
        op['aggregate_params']['coupling_config']['k'][0][1] = 0.
        op['outputs'][0]['custom_core_L']['draft'][0] = 0
        op['coupled_solution']['i_winding'][0, 0] = -999.
        self.assertEqual(p, original)
        again = compute_operating_point(p)
        self.assertEqual(again['outputs'][0]['custom_core_L']['draft'], [2, 3])
        self.assertNotEqual(again['coupled_solution']['i_winding'][0, 0], -999.)

    def test_two_endpoints_and_later_reads_remain_independent(self):
        raw = example('40W_CCM_3OUT_FLYBACK')
        original = copy.deepcopy(raw)
        run = calculate(raw, analysis='endpoints', include_cross_regulation=False)
        first = run.runtime_bundle()
        low, high = first['cases']
        self.assertNotEqual(low['V_in'], high['V_in'])
        for key in ('L', 'R', 'ratios'):
            self.assertEqual(low['result']['op']['coupled_model'][key],
                             high['result']['op']['coupled_model'][key])
        low['p']['_fixed_transformer']['windings'][0]['Ns'] = -1
        low['result']['op']['outputs'][0]['output_capacitors'][0]['C'] = -1
        low['result']['op']['coupled_solution']['i_winding'][0, 0] = -999.
        for case in (high, *run.runtime_bundle()['cases']):
            self.assertGreater(case['p']['_fixed_transformer']['windings'][0]['Ns'], 0)
            self.assertGreater(case['result']['op']['outputs'][0]['output_capacitors'][0]['C'], 0.)
            self.assertNotEqual(case['result']['op']['coupled_solution']['i_winding'][0, 0], -999.)
        self.assertEqual(raw, original)

    def test_concurrent_jobs_do_not_inherit_other_jobs_hardware_or_banks(self):
        params = []
        for i in range(4):
            p = configuration()
            p['outputs'][1].update(P_out=.5+i*.1, output_capacitors=[dict(C=(200+i)*1e-6)])
            p['V_in'] += i
            params.append(p)
        original = copy.deepcopy(params)

        def run(p):
            op = compute_operating_point(p)
            result = (op['D'], op['outputs'][1]['P_out'], op['output_ops'][1]['output_capacitors'][0]['C'],
                      op['coupled_solution']['i_winding'].tobytes())
            op['outputs'][1]['output_capacitors'][0]['C'] = 0.
            op['coupled_solution']['i_winding'].fill(-1.)
            return result

        serial = [run(p) for p in params]
        self.assertEqual(len(set(serial)), len(params))
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(run, params*3)), serial*3)
        self.assertEqual(params, original)

    def test_winding_inputs_match_full_catalog_and_are_private(self):
        for full in list_core_shapes():
            name = full['model']
            shape = winding_dimensions(' ' + name.lower() + ' ')
            self.assertEqual(shape, dict(template=full.get('template'), dimensions_mm=full['dimensions_mm']))
            shape['dimensions_mm']['new'] = 1.
            self.assertNotIn('new', winding_dimensions(name)['dimensions_mm'])
        self.assertEqual(winding_dimensions('unknown-model'), {})


if __name__ == '__main__':
    unittest.main()
