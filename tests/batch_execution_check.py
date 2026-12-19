"""Batch worker order, cancellation, and end-to-end equivalence."""
from contextlib import closing
import copy
import multiprocessing as mp
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
import batch_execution as batches
from calculation_scheduler import check_calculation_cancelled, CalculationCancelled
from input_voltage_range import _cancellation_scope


def _probe(fail, index):
    if index == fail:
        raise ArithmeticError('sample invalid')
    if index == 2:
        time.sleep(.1)
    return index, os.getpid()


def _long(_, index):
    if index > 2:
        for _ in range(1000):
            check_calculation_cancelled()
            time.sleep(.01)
    return index


def force_pool(function, common, jobs):
    return batches.ordered_units(function, common, jobs, min_seconds=0.)


class BatchChecks(unittest.TestCase):
    def test_order_process_isolation_and_worker_failure(self):
        with patch.object(batches, 'worker_limit', return_value=2):
            data = list(force_pool(_probe, None, range(10)))
            self.assertEqual([pair[0] for pair in data], list(range(10)))
            self.assertTrue(all(pid != os.getpid() for _, pid in data[2:]))
            with self.assertRaisesRegex(ArithmeticError, 'sample invalid'):
                list(force_pool(_probe, 4, range(8)))
            self.assertFalse(batches._pool_slot.locked())

    def test_cancel_stops_running_workers(self):
        previous = {p.pid for p in mp.active_children()}
        stop = False
        with patch.object(batches, 'worker_limit', return_value=2):
            with self.assertRaises(CalculationCancelled):
                with _cancellation_scope(lambda: stop):
                    with closing(force_pool(_long, None, range(12))) as results:
                        for index in results:
                            if index == 2:
                                stop = True
        self.assertTrue(stop)
        self.assertFalse(batches._pool_slot.locked())
        self.assertFalse({p.pid for p in mp.active_children()} - previous)

    def test_short_serial_and_daemon_guard(self):
        with patch.dict(os.environ, POWER_DESIGN_BATCH_WORKERS='1'):
            self.assertEqual(batches.worker_limit(), 1)
        with patch.object(batches.mp, 'current_process') as process:
            process.return_value.daemon = True
            self.assertEqual(batches.worker_limit(), 1)
        with patch.object(batches, 'ProcessPoolExecutor', side_effect=AssertionError('short job')):
            self.assertEqual(len(list(batches.ordered_units(_probe, None, range(8)))), 8)

    def test_real_resume_and_cross_match_serial_including_progress(self):
        from qr_cross_regulation_check import sample
        from cross_regulation import scan_cross_regulation
        from tolerance_analysis import analyze, resume_monte_carlo
        p = sample()
        original = copy.deepcopy(p)
        value = p['Rds_on']
        variables = [dict(path='Rds_on', low=.9*value, high=1.1*value, distribution='uniform')]
        result, plan = analyze(p, variables, staged=True, retain_plan=True, load_fracs=(1.,),
                               external_limits={'outputs':{'1':{'ripple_pp':.00001}}})
        def run():
            updates = []
            def progress(*event):
                updates.append(event)
            scan = scan_cross_regulation(p, progress=progress)
            resumed = resume_monte_carlo(p, result, plan, samples=6, seed=2026, progress=progress)
            return scan, resumed, updates
        with patch.object(batches, 'worker_limit', return_value=1):
            reference = run()
        original_ordered = batches.ordered_units
        with patch.object(batches, 'worker_limit', return_value=2), patch.object(
                batches, 'ordered_units', side_effect=lambda *a: original_ordered(*a, min_seconds=0.)):
            actual = run()
        self.assertEqual(actual, reference)
        self.assertEqual(actual[1]['samples'], 6)
        self.assertEqual(p, original)


if __name__ == '__main__':
    unittest.main(verbosity=2)
