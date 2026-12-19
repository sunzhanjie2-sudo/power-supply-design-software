"""Same-backend golden endpoints plus physical bounds across implementations."""
import json
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine_baseline_cases import case_spec, metrics
from design_engine import MODEL_VERSION
from design_engine.contracts import content_hash
from design_engine.service import calculate
from power_stage import TOPOLOGIES
from loop_acceptance import phase_margin_for_acceptance
from power_kernel import BACKEND


class AllTopologies(unittest.TestCase):
    def test_frozen_dual_endpoints(self):
        baseline = json.loads((ROOT/'tests/fixtures/engine_baseline_20261219.json').read_bytes())
        self.assertEqual(MODEL_VERSION, baseline['model'])
        seen = set()
        self.assertEqual(len(baseline['cases']), 18)
        for name, row in baseline['cases'].items():
            spec = (dict(case_spec('spec_buck.json'), topology='BUCK-BOOST', V_in_min=9., V_in_max=15.)
                    if name == 'buckboost' else case_spec(name))
            self.assertEqual(content_hash(spec), row['spec_id'], name)
            bundle = calculate(spec, analysis='endpoints', include_cross_regulation=False,
                               include_loop=True).runtime_bundle()
            self.assertTrue(bundle['fixed_hardware'])
            self.assertEqual([c['id'] for c in bundle['cases']], ['Vinmin','Vinmax'])
            for i, case in enumerate(bundle['cases']):
                with self.subTest(example=name, endpoint=case['id']):
                    self.assertFalse(case['error'] or case['loop_error'])
                    x = case['result']
                    op, loop = x['op'], x['loop']
                    self.assertEqual(op['topology'], row['topology'])
                    seen.add(op['topology'])
                    data = metrics(dict(res=x, op=op, wf=x['wf']))
                    data.update(vin=case['voltage'], fc=loop['fc'], pm=phase_margin_for_acceptance(loop),
                                stable=loop.get('closed_loop_stable'), crosses=len(loop.get('all_crosses', ())))
                    expected = row.get('python_points', row['points']) if BACKEND=='python' else row['points']
                    self.assertEqual(set(data), set(expected[i]))
                    for key, ref in expected[i].items():
                        if type(ref) is float:
                            self.assertTrue(math.isclose(data[key], ref, rel_tol=2e-9, abs_tol=1e-11),
                                            (key, data[key], ref))
                        else:
                            self.assertEqual(data[key], ref, key)
                        if 'python_points' in row:
                            # Check BOTH native and reference paths against each
                            # other in addition to the tight backend regression.
                            other = row['python_points' if BACKEND=='cpp' else 'points'][i][key]
                            if type(ref) is float:
                                self.assertTrue(math.isclose(data[key], other, rel_tol=1e-4, abs_tol=1e-11),
                                                (key, data[key], other))
                            else:
                                self.assertEqual(data[key], other, key)
        self.assertEqual(seen, set(TOPOLOGIES))

    def test_period_derivative_matches_scipy(self):
        from coupled_flyback import _period_solve
        from scipy.optimize import least_squares
        import numpy as np
        x = np.array([0., .999999, .5])
        lower, upper = np.zeros(3), np.ones(3)
        def residual(y):
            return np.r_[y*y-.3, y.sum()-1.]
        reference = least_squares(residual, x, bounds=(lower,upper), max_nfev=15,
                                  xtol=2e-10, ftol=2e-10, gtol=2e-10, diff_step=2e-5)
        actual = _period_solve(residual, x, lower, upper, limit=15)
        for key in ('x', 'fun', 'jac'):
            np.testing.assert_array_equal(actual[key], reference[key])


if __name__ == '__main__':
    unittest.main()
