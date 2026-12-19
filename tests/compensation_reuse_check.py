"""Retuning must match a fresh design on both rails, including nested metadata."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from variants_check import example, change
from calculation_scheduler import LatestCalculationWorker, CalculationCancelled
from design_engine.retuning import compensation_fields, changes_for_retune
from design_engine.service import _parameters
from design_engine.variants import evaluate_variants
from input_voltage_range import calculate_input_endpoints, calculate_input_operating_point
import numpy as np


def endpoints(p, prior=None):
    return calculate_input_endpoints(p, include_cross_regulation=False, _retune_from=prior)


class RetuneChecks(unittest.TestCase):
    def compare(self, a, b, path=''):
        self.assertIs(type(a), type(b), path)
        if isinstance(a, dict):
            self.assertEqual(a.keys(), b.keys(), path)
            for k in a:
                self.compare(a[k], b[k], f'{path}.{k}')
        elif isinstance(a, (tuple, list)):
            self.assertEqual(len(a), len(b), path)
            for i, (x, y) in enumerate(zip(a, b)):
                self.compare(x, y, f'{path}[{i}]')
        elif isinstance(a, np.ndarray):
            self.assertEqual(a.dtype, b.dtype, path)
            np.testing.assert_array_equal(a, b, err_msg=path)
        elif isinstance(a, (float, complex)) and np.isnan(a):
            self.assertTrue(np.isnan(b), path)
        else:
            self.assertEqual(a, b, path)

    def test_endpoints_match_full_solve_with_distinct_plant_and_loop_results(self):
        for name in ('40W_CCM_3OUT_FLYBACK', '90W_QR_L6565_252_442V_REFERENCE',
                     '24W_BUCK_VM_TPS40200', '33W_3OUT_ACF_MP6005_COMPACT',
                     '6_OUTPUT_FLYBACK_SSR', '3_OUTPUT_COUPLED_FLYBACK'):
            with self.subTest(example=name):
                p = _parameters(example(name))
                edited = dict(p)
                for key, scale in zip(compensation_fields(p), (.91, .96, 1.02, .88, 1.07)):
                    edited[key] *= scale
                base, expected = endpoints(p), endpoints(edited)
                with patch('loss_model.compute_design', side_effect=AssertionError) as power, \
                        patch('plants.build_loop_models', side_effect=AssertionError) as plant:
                    actual = endpoints(edited, base)
                self.assertTrue(actual['retuned'])
                power.assert_not_called()
                plant.assert_not_called()
                self.compare(actual['fixed_spec'], expected['fixed_spec'])
                self.compare(actual['hardware'], expected['hardware'])
                for prior, got, full in zip(base['cases'], actual['cases'], expected['cases']):
                    self.assertIsNone(got['error'])
                    self.assertIsNone(got['loop_error'])
                    self.compare(got['p'], full['p'])
                    self.compare(got['result'], full['result'])
                    self.assertIsNot(got['models'][0], prior['models'][0])
                    old_loop, new_loop = (c['result']['loop'] for c in (prior, got))
                    self.assertFalse(np.shares_memory(new_loop['gains'], old_loop['gains']))
                    self.assertFalse(np.array_equal(new_loop['gains'], old_loop['gains']))
                    self.assertEqual(prior['p']['KP'], p['KP'])
                    if 'aggregate_params' in prior['result']['op']:
                        self.assertEqual(prior['result']['op']['aggregate_params']['KP'], p['KP'])

    def test_last_desktop_result_is_private_and_voltage_specific(self):
        w = LatestCalculationWorker()
        self.addCleanup(w.close)
        p = dict(_parameters(example()), input_voltage_case='max')
        initial = calculate_input_operating_point(p)
        w.remember('design', p, initial)
        q = dict(p, KP=p['KP']*.9)
        expected = calculate_input_operating_point(q)
        with patch('loss_model.compute_design', side_effect=AssertionError):
            edited = w.calculate_design(q)
            self.compare(edited, expected)
            self.assertEqual(edited['p']['V_in'], p['V_in_max'])
            edited['res']['op']['aggregate_params']['KP'] = 0.
            self.compare(w.cached('design', p), initial)
            with self.assertRaises(CalculationCancelled):
                w.calculate_design(q, lambda: True)
        for other in (dict(q, input_voltage_case='min'), dict(q, Rds_on=.034)):
            with patch('design_engine.retuning.copy_power', side_effect=AssertionError):
                self.compare(w.calculate_design(other), calculate_input_operating_point(other))

    def test_reuse_exclusions(self):
        for name in ('96W_BUCK_COT_4PH', '300W_LLC_HALF_HHC', 'MP6005_PSR_FLYBACK'):
            self.assertFalse(compensation_fields(_parameters(example(name))))
        p = _parameters(example())
        q = dict(p, KP=p['KP']*.99)
        self.assertTrue(changes_for_retune(p, q))
        for args in ({'controller_type':'type3'}, {'fz2':8888}, {'KP':float('inf')},
                     {'KP':0}, {'KP':True}, {'feedback_mode':'PSR-MP6005'}):
            self.assertIsNone(changes_for_retune(p, dict(q, **args)))
        for key in ('outputs', 'input_capacitors', '_pinned', 'curve_data'):
            a = dict(p, **{key:[{'v':1.0}]})
            b = dict(q, **{key:[{'v':1.0000000000000002}]})
            self.assertIsNone(changes_for_retune(a, b))

    def test_mixed_batch_uses_only_base_and_distinguishes_duplicates(self):
        spec = example()
        k = _parameters(spec)['KP']*.87
        edits = [change('hardware', Rs_on=4.7), change('gain', KP=k),
                 change('again', KP=k), change('both', KP=k, Rs_on=4.7)]
        result = evaluate_variants(spec, edits)
        self.assertTrue(result['ok'])
        base, hardware, gain, again, both = result['results']
        for row in (base, hardware, both):
            self.assertNotIn('power_stage_from', row)
        self.assertNotIn('reused_from', gain)
        self.assertEqual(gain['power_stage_from'], 'base')
        self.assertEqual(again['reused_from'], 'gain')
        self.assertEqual(gain['cases'], evaluate_variants(dict(spec, KP=k), edits[:1])['results'][0]['cases'])

    def test_failed_or_cancelled_loops_are_never_replaced_by_previous_evidence(self):
        p = _parameters(example())
        q = dict(p, KP=p['KP']*.92)
        base = endpoints(p)
        with patch('loop_tuning.analyze_loop', side_effect=CalculationCancelled):
            with self.assertRaises(CalculationCancelled):
                endpoints(q, base)
        with patch('loop_tuning.analyze_loop', side_effect=ValueError('test loop failure')):
            broken = endpoints(q, base)
        for case in broken['cases']:
            self.assertIn('test loop failure', case['loop_error'])
            self.assertIsNone(case['result']['loop'])
        self.assertNotIn('retuned', endpoints(p, broken))


if __name__ == '__main__':
    unittest.main()
