"""Equivalence of compact fixed-frequency cycles and the full switching trace."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()

import numpy as np
from calculation_scheduler import CalculationCancelled
from coupled_flyback import _Circuit, _periodic_solution, _segment_integrals, CoupledConvergenceError
from coupled_test_fixtures import configuration
from multi_output_loop import CoupledPeriodMap, build_coupled_loop
from power_stage import compute_operating_point
from winding_coupling import default_coupling_config
import power_kernel as kernel


def fixture(n):
    params = configuration(n if n<=3 else 6)
    params['outputs'] = params['outputs'][:n]
    params['coupling_config'] = dict(default_coupling_config(n), enabled=True)
    return params


def check_cycle(test, circuit, start, voltage, duty):
    end, trace = circuit.cycle(start, voltage, duty)
    charge = _segment_integrals(trace, circuit.count, squares=False)[0]
    last = [seg for seg in trace if seg.on and 0 in seg.active][-1]
    peak = last.flow.values(last.initial, last.voltage, last.dt)[0][0]
    result = kernel.flyback_summary(circuit, start, voltage, duty)
    test.assertIsNotNone(result)
    np.testing.assert_array_equal(result[0], end)
    np.testing.assert_array_equal(result[1], charge)
    test.assertEqual(result[2], peak)
    return trace, result


@unittest.skipUnless(kernel.flyback_phase_available(), 'requires native phase solver')
class PeriodChecks(unittest.TestCase):
    def test_all_winding_counts_and_both_difference_steps(self):
        for n in range(1,7):
            with self.subTest(outputs=n):
                p = fixture(n)
                op = compute_operating_point(p)
                model = CoupledPeriodMap(p,op)
                initial = model.state*model.scale
                check_cycle(self, model.circuit, initial[:n], initial[n:], model.duty)
                for step in (2e-5,1e-5):
                    with patch.object(kernel, '_period_math', return_value=None):
                        expected = model.linearize(step)
                    with patch.object(kernel._LIB,'flyback_phase',wraps=kernel._LIB.flyback_phase) as advance:
                        actual = model.linearize(step)
                    self.assertGreater(advance.call_count,2*n)
                    for a,b in zip(expected,actual,strict=True):
                        np.testing.assert_array_equal(a,b)
                np.testing.assert_array_equal(initial,model.state*model.scale)

    def test_short_pulse_extinguishes_inside_first_grid_cell(self):
        # Start with a demagnetized core. Ramp the primary to 1 A, then
        # compare the area of the secondary pulse with the event trace.
        matrix = np.array([[100.,48.],[48.,25.]])*1e-6
        ton = -100e-6/1.3*np.log1p(-1.3/48.)
        for off in (24e-6,48e-6):
            c = _Circuit(matrix,[1.,.1],48.,[.6],[10.],.2,.1,30.,ton+off)
            trace, result = check_cycle(self,c,np.zeros(1),np.array([14.26]),ton/(ton+off))
            first = next(seg for seg in trace if not seg.on)
            self.assertEqual(first.active,(0,1))
            self.assertLess(first.dt,off/12)
            self.assertGreater(result[1][1],0.)
            np.testing.assert_array_equal(result[0],np.zeros(2))

    def test_only_ambiguous_lcp_uses_reference_decision(self):
        p = fixture(3)
        model = CoupledPeriodMap(p,compute_operating_point(p))
        args = (model.state,model.duty)
        with patch.object(kernel,'_period_math',return_value=None):
            expected = model.evaluate(*args)
        with patch.object(kernel._LIB,'flyback_phase',return_value=-2):
            actual = model.evaluate(*args)
        for x,y in zip(actual,expected,strict=True):
            np.testing.assert_array_equal(x,y)
        for status in (-3,-4,-5):
            with patch.object(kernel._LIB,'flyback_phase',return_value=status) as advance:
                with self.assertRaises(CoupledConvergenceError):
                    model.evaluate(*args)
                advance.assert_called_once()

    def test_charge_is_private_and_identical_windings_remain_symmetric(self):
        def solve(_):
            k = .995
            ratios = np.array([1.,.5,.5])
            matrix = (np.outer(ratios,ratios)*k+np.diag(ratios**2)*(1-k))*100e-6
            c = _Circuit(matrix,[.2,.1,.1],48.,[.6,.6],[0.,0.],.2,.1,30.,20e-6)
            start, voltage = np.array([.1,.1]), np.array([10.,10.])
            result = c.cycle_summary(start,voltage,.15)
            copy = result[1].copy()
            result[1][:] = 0.
            after = c.cycle_summary(start,voltage,.15)
            np.testing.assert_array_equal(copy,after[1])
            np.testing.assert_array_equal(start,[.1,.1])
            np.testing.assert_array_equal(voltage,[10.,10.])
            self.assertAlmostEqual(copy[1],copy[2],delta=1e-15)
            self.assertGreater(copy[1],0.)
            return copy
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows = list(pool.map(solve,range(6)))
        for row in rows[1:]:
            np.testing.assert_array_equal(row,rows[0])

    def test_failure_or_cancellation_never_publishes_period(self):
        p = fixture(3)
        _periodic_solution.cache_clear()
        self.addCleanup(_periodic_solution.cache_clear)
        with patch.object(kernel._LIB,'flyback_phase',return_value=-5):
            with self.assertRaises(CoupledConvergenceError):
                compute_operating_point(p)
        self.assertEqual(_periodic_solution.cache_info().currsize,0)
        with patch('calculation_scheduler.check_calculation_cancelled',side_effect=CalculationCancelled):
            with self.assertRaises(CalculationCancelled):
                compute_operating_point(p)
        self.assertEqual(_periodic_solution.cache_info().currsize,0)
        op = compute_operating_point(p)
        with patch('multi_output_loop.check_calculation_cancelled',
                   side_effect=[None,None,CalculationCancelled()]):
            with self.assertRaises(CalculationCancelled):
                build_coupled_loop(p,op)
        self.assertIsNotNone(build_coupled_loop(p,op)[1].full_system)


if __name__ == '__main__':
    unittest.main(verbosity=2)
