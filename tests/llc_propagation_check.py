"""Independent numerical checks for the native piecewise LLC map."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()

import numpy as np
from scipy.integrate import solve_ivp
from scipy.linalg import expm
from scipy.optimize import brentq

import llc_model as model
from llc_model_check import SPEC
import power_kernel


def refined_ivp(*args, **kwargs):
    # SciPy's default absolute event tolerance is in seconds; near steep
    # switching edges it dominates the independent dense-output comparison.
    def locate(event, sol, t_old, t):
        return brentq(lambda s: event(s, sol(s)), t_old, t, xtol=1e-21, rtol=1e-15)
    with patch('scipy.integrate._ivp.ivp.solve_event_equation', locate):
        return solve_ivp(*args, **dict(kwargs, rtol=1e-12, atol=5e-14))


@unittest.skipUnless(power_kernel.ENABLED, 'build the C++ backend first')
class NativePropagation(unittest.TestCase):
    def test_default_uses_native_integrator_and_separate_cache(self):
        normal = model.Tank(SPEC)
        self.assertIsNotNone(normal._steps)
        with patch.object(model, '_NATIVE_PROPAGATION', False):
            reference = model.Tank(SPEC)
        self.assertIsNone(reference._steps)
        self.assertNotEqual(normal.model_key(), reference.model_key())

    def test_guard_times_and_dense_output(self):
        # Identical starting state, load disturbance and trigger. Compare
        # every event before comparing the interior of its physical interval.
        for change in ({}, dict(P_out=30.), dict(llc_dead_time=0.),
                       dict(Coss=0.), dict(llc_bridge='full', N=8., P_out=150.),
                       dict(output_capacitors=[dict(C=v, ESR=r, ESL=0.) for v, r in
                                                [(47e-6,.02),(220e-6,.005),(100e-6,.01)]])):
            p = dict(SPEC, **change)
            with self.subTest(change=change):
                op = model.solve(p)
                tank = model.Tank(p)
                self.assertIsNotNone(tank._steps)
                for hybrid in (False, True):
                    limit = .5/(tank.c['llc_fmin'] if hybrid else op['frequency_Hz'])
                    kwargs = dict(save=True, load_step=.003,
                                  threshold=op['hhc_threshold_V'] if hybrid else None)
                    x = op['state_initial']
                    with patch.object(model, 'solve_ivp', side_effect=AssertionError('unexpected SciPy')):
                        native = tank.half_map(x, limit, **kwargs)
                    with patch.object(power_kernel, 'ENABLED', False), patch.object(model, 'solve_ivp', refined_ivp):
                        reference = model.Tank(p).half_map(x, limit, **kwargs)
                    self.assertAlmostEqual(native[1], reference[1], delta=2e-14)
                    np.testing.assert_allclose(native[0], reference[0], rtol=2e-8, atol=2e-10)
                    for a, b in zip(native[2], reference[2], strict=True):
                        self.assertEqual((a.bridge, a.rectifier), (b.bridge, b.rectifier))
                        self.assertAlmostEqual(a.end, b.end, delta=2e-14)
                        times = np.linspace(max(a.start, b.start), min(a.end, b.end), 31)
                        np.testing.assert_allclose(a.dense(times), b.dense(times), rtol=2e-8, atol=2e-10)
                        np.testing.assert_allclose(a.dense(times[10]), b.dense(times[10]), rtol=2e-8, atol=2e-10)

    def test_affine_propagation_matches_independent_exponential(self):
        from llc_propagation import _flows
        rng = np.random.default_rng(52)
        a = rng.normal(size=(12, 9, 9))
        a[:, -2:, :] = 0.
        a[:, 2, 2] = -1000.
        h = np.array([.05,.1,.002,.15])
        table = _flows(a, h, np.geomspace(.1, 100., 9))
        for mode in range(12):
            for j in (0, 5, 15, 35):
                np.testing.assert_allclose(table[mode,j]+np.eye(9),
                    expm(a[mode]*h[mode//3]/2**j), rtol=1e-11, atol=1e-13)

    def test_special_networks_choose_reference_before_integration(self):
        many = [dict(C=100e-6, ESR=.02, ESL=0.)]*19
        self.assertIsNone(model.Tank(dict(SPEC, output_capacitors=many))._steps)
        self.assertIsNone(model.Tank(SPEC, include_rectifier_charge=True)._steps)
        self.assertIsNone(model.Tank(dict(SPEC, Coss=1e-24))._steps)

    def test_failure_does_not_trigger_reference_retry(self):
        t = model.Tank(SPEC)
        with patch.object(model, 'solve_ivp', side_effect=AssertionError('retry')), self.assertRaises(ValueError):
            t.half_map(t.guess(1e5), float('nan'))


if __name__ == '__main__':
    unittest.main()
