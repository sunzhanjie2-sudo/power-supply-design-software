"""Native interval parity and cache boundaries for the LLC periodic solver."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import control as ct
import numpy as np

import llc_model as llc
import loop_tuning
import power_kernel
from llc_model_check import SPEC
from input_voltage_range import _cancellation_scope
from calculation_scheduler import CalculationCancelled


class LLCKernelChecks(unittest.TestCase):
    def setUp(self):
        for cache in (llc._plant_cache, llc._period_cache, loop_tuning._sweep_cache):
            cache.clear()
            self.addCleanup(cache.clear)

    @unittest.skipUnless(power_kernel.ENABLED, 'requires compiled backend')
    def test_derivatives_include_switch_deadtime_and_rectifier_charge(self):
        rng = np.random.default_rng(32)
        for n in (1, 2, 4, 7):
            caps = [dict(C=(i+1)*47e-6, ESR=.02+.001*i, ESL=1e-9) for i in range(n)]
            for charge in (True, False):
                tank = llc.Tank(dict(SPEC, output_capacitors=caps), include_rectifier_charge=charge)
                self.assertEqual(len(tank.a), n)
                size = tank.size+1
                for rect in (-1, 0, 1):
                    for bridge in ('on', 'low', 'high', 'slew'):
                        rhs = power_kernel.llc_interval(tank, rect, bridge, .012)
                        for x in (rng.normal(size=size), rng.normal(size=(size, size))[:, 1]):
                            np.testing.assert_array_equal(rhs(0., x), tank.derivative(x, rect, bridge, .012))
                        with self.assertRaises(ValueError):
                            rhs(0., x[:-1])

    def test_period_reuses_state_only_and_rechecks_protection(self):
        first = llc.solve(SPEC)
        state = first['state_initial'].copy()
        first['state_initial'][:] = np.nan
        with patch.object(llc.Tank, 'fixed_point', side_effect=AssertionError('unexpected solve')):
            second = llc.solve(dict(SPEC, llc_ocp=.1, Qg=60e-9), points=640)
            np.testing.assert_array_equal(second['state_initial'], state)
            self.assertTrue(second['protection_hit'])
            self.assertFalse(second['loop_valid'])
            self.assertGreater(len(second['time_s']), len(first['time_s']))
            self.assertGreater(second['loss_W']['gate_drive'], 0.)
        for change in (dict(P_out=299.), dict(Rc=.03), dict(llc_dead_time=160e-9),
                       dict(control_mode=llc.HYBRID_MODE), dict(V_in=401.)):
            self.assertNotEqual(llc.Tank(SPEC).model_key(), llc.Tank(dict(SPEC, **change)).model_key())

    def test_auto_compensation_reuses_only_a_matching_plant(self):
        op = llc.solve(SPEC)
        full, _ = llc._linearized_plant(SPEC, op)
        expected = llc.controller_gains(SPEC, op, full[0, 0])
        full.A[:] = np.nan
        with patch.object(llc.Tank, 'half_map', side_effect=AssertionError('plant recomputed')):
            self.assertEqual(expected, llc.controller_gains(SPEC, op))
            with self.assertRaisesRegex(AssertionError, 'plant recomputed'):
                llc._linearized_plant(SPEC, dict(op, output_current_A=op['output_current_A']*2))
            with self.assertRaises(ValueError):
                llc._linearized_plant(SPEC, dict(op, loop_valid=False))

    def test_no_reuse_after_failure_or_cancellation(self):
        with patch.object(llc.Tank, 'fixed_point', side_effect=ValueError('failed')):
            with self.assertRaises(ValueError):
                llc.solve(SPEC)
        calls = iter([False, False, False, True])
        with self.assertRaises(CalculationCancelled), _cancellation_scope(lambda: next(calls, True)):
            llc.solve(SPEC)
        self.assertFalse(llc._period_cache._items)
        llc.solve(SPEC)
        calls = iter([False, True])
        with self.assertRaises(CalculationCancelled), _cancellation_scope(lambda: next(calls, True)):
            llc.solve(SPEC)

    def test_frequency_cache_checks_model_and_grid_and_owns_results(self):
        model = ct.ss([[-1.]], [[1.]], [[1.]], [[0.]])
        grid = np.arange(300)*1j
        values = loop_tuning._frequency_values
        values(model, grid)[:] = np.nan
        with patch.object(np.linalg, 'solve', side_effect=AssertionError('recomputed')):
            np.testing.assert_allclose(values(model, grid).ravel(), 1/(grid+1))
            with self.assertRaisesRegex(AssertionError, 'recomputed'):
                values(model, grid+1j)
            model.A[0, 0] = -2.
            with self.assertRaisesRegex(AssertionError, 'recomputed'):
                values(model, grid)
        np.testing.assert_allclose(values(model, grid).ravel(), 1/(grid+2))


if __name__ == '__main__':
    unittest.main()
