"""Regression checks for reference/native parity and fail-safe loading."""
import copy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
import numpy as np
import power_kernel as kernel


class Loading(unittest.TestCase):
    def test_qr_bank_projection_and_isolation(self):
        from qr_coupled_check import fixture
        from power_stage import compute_operating_point
        from transformer_turns import _seed_operating_point
        from isolated_outputs import output_specs
        p = fixture()
        p['outputs'][0]['output_capacitors'] = [
            dict(C=220e-6, ESR=.012, ESL=1e-9), dict(C=110e-6, ESR=.035, ESL=2e-9)]
        original = copy.deepcopy(p)
        rails = output_specs(p)
        seed, q = _seed_operating_point(p, rails, [30, 8])
        reference = compute_operating_point(q)
        for name in ('P_out', 'f_sw', 'D', 'Ts', 'V_in'):
            self.assertEqual(seed[name], reference[name])
        actual = compute_operating_point(p)
        self.assertEqual(actual['output_capacitors'], original['outputs'][0]['output_capacitors'])
        actual['output_capacitors'][0]['C'] = 1.
        self.assertEqual(p, original)
        self.assertEqual(actual['output_ops'][0]['output_capacitors'][0]['C'], 220e-6)
        rails[0]['output_capacitors'][0]['C'] = -1.
        with self.assertRaisesRegex(ValueError, '电容'):
            _seed_operating_point(p, rails, [30, 8])

    def test_unavailable_library(self):
        with patch.object(kernel, '__file__', str(ROOT/'missing-kernel'/'power_kernel.py')):
            with patch.dict(os.environ, POWER_DESIGN_KERNEL='auto'):
                lib, reason = kernel._load()
                self.assertIsNone(lib)
                self.assertTrue(reason)
            with patch.dict(os.environ, POWER_DESIGN_KERNEL='cpp'):
                with self.assertRaises(RuntimeError):
                    kernel._load()

    def test_wrong_abi_and_python_override(self):
        with patch.object(sys, 'frozen', True, create=True), patch.object(kernel.ct, 'CDLL') as load:
            load.return_value.power_kernel_abi.return_value = -1
            with patch.dict(os.environ, POWER_DESIGN_KERNEL='python'):
                self.assertIsNone(kernel._load()[0])
                load.assert_not_called()
            with patch.dict(os.environ, POWER_DESIGN_KERNEL='auto'):
                self.assertIn('ABI mismatch', kernel._load()[1])

    def test_invalid_layout_rejected(self):
        with self.assertRaises(ValueError):
            kernel._output(np.zeros((3, 4)).T, (4, 3))
        with self.assertRaises(ValueError):
            kernel._read([1., 2.], (3,))


@unittest.skipUnless(kernel.ENABLED, 'Build tools/build_power_kernel.py to compare both paths')
class Native(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from design_engine.specification import load_spec
        from power_stage import compute_operating_point
        from acf_periodic import solve_point
        from winding_coupling import resolve_winding_model
        example = ROOT/'examples/33W_3OUT_ACF_MP6005_COMPACT.json'
        p = dict(load_spec(json.loads(example.read_text(encoding='utf-8-sig'))), V_in=20)
        op = compute_operating_point(p)
        g = op['acf_model']['transformer_hardware']
        m = resolve_winding_model(p, op['outputs'], geometry=g)
        cls.circuit, point = solve_point(p, op['outputs'], g, m)
        cls.inputs = (point['initial'], point['voltages'], point['duty'])

    def test_cycle_trace_and_jacobians(self):
        saved = self.inputs[0].copy()
        for derivatives, trace in ((False, False), (True, True)):
            with self.subTest(derivatives=derivatives, trace=trace):
                with patch.object(kernel, 'ENABLED', False):
                    expected = self.circuit.cycle(*self.inputs, derivatives=derivatives, trace=trace)
                with patch.object(kernel, 'forward_phase', wraps=kernel.forward_phase) as native:
                    actual = self.circuit.cycle(*self.inputs, derivatives=derivatives, trace=trace)
                    self.assertGreater(native.call_count, 0)
                self.assertEqual(expected.keys(), actual.keys())
                for key in expected:
                    np.testing.assert_allclose(actual[key], expected[key], rtol=2e-8, atol=2e-10,
                                               err_msg=key)
                np.testing.assert_array_equal(self.inputs[0], saved)

    def test_cancel_and_failure_are_not_retried(self):
        with patch('calculation_scheduler.check_calculation_cancelled',
                   side_effect=InterruptedError('cancel')):
            with self.assertRaises(InterruptedError):
                self.circuit.cycle(*self.inputs)
        with patch.object(kernel._LIB, 'forward_advance', return_value=-2) as solve:
            with self.assertRaisesRegex(ValueError, '未收敛'):
                self.circuit.cycle(*self.inputs)
            solve.assert_called_once()

    def test_load_step_blocks_cover_aggregate_and_independent_loads(self):
        from loop_load_step import _step_samples
        rng = np.random.default_rng(814)
        for n, inputs, outputs in ((1,1,1), (4,1,3), (8,3,1), (16,6,6), (64,2,2)):
            a = -np.diag(np.geomspace(10., 1e6, n))
            a += np.triu(rng.normal(size=(n,n)), 1)
            b, c = rng.normal(size=(n,inputs)), rng.normal(size=(outputs,n))
            d = rng.normal(size=(outputs,inputs))
            source = [x.copy() for x in (a,b,c,d)]
            with self.subTest(n=n, inputs=inputs, outputs=outputs):
                with patch.object(kernel, 'ENABLED', False):
                    expected = _step_samples(a,b,c,d,100e3)
                with patch.object(kernel._LIB, 'load_step_block', wraps=kernel._LIB.load_step_block) as fun:
                    actual = _step_samples(a,b,c,d,100e3)
                    self.assertEqual(256*fun.call_count, len(actual[0])-1)
                np.testing.assert_array_equal(actual[0], expected[0])
                np.testing.assert_allclose(actual[1], expected[1], rtol=1e-11, atol=1e-13)
                np.testing.assert_array_equal(actual[2], expected[2])
                for old, current in zip(source, (a,b,c,d)):
                    np.testing.assert_array_equal(old, current)
        self.assertIsNone(kernel.load_step_block(np.eye(65), np.ones((1,65)),
                                                np.ones((1,1)), np.ones((65,1))))
        with self.assertRaises(ValueError):
            kernel.load_step_block(np.eye(2), np.ones((1,3)), np.ones((1,1)), np.ones((2,1)))

    def test_step_extrema_match_paired_evidence_and_leave_inputs_intact(self):
        from tolerance_metrics import _step_extrema
        rng = np.random.default_rng(192)
        for m,n in ((1,1), (1,3), (2,2), (3,1), (6,6)):
            with self.subTest(inputs=m, outputs=n):
                data = (rng.normal(size=(514,n,m))[::2], rng.normal(size=(n,m)),
                        rng.uniform(3.,60.,n), rng.uniform(.1,.5,m), rng.uniform(.5,2.,m))
                before = [x.copy() for x in data]
                evidence = [{} for _ in range(n)]
                with patch.object(kernel._LIB, 'step_extrema', wraps=kernel._LIB.step_extrema) as fun:
                    expected = _step_extrema(*data, evidence=evidence)
                    self.assertEqual(fun.call_count, 0)
                    actual = _step_extrema(*data)
                    self.assertEqual(fun.call_count, 1)
                np.testing.assert_allclose(actual, expected, rtol=1e-13, atol=1e-13)
                with patch.object(kernel, 'ENABLED', False):
                    self.assertEqual(expected, _step_extrema(*data))
                for a,b in zip(data, before):
                    np.testing.assert_array_equal(a, b)
        self.assertIsNone(kernel.step_extrema(np.ones((4097,n,m)), *data[1:]))
        with self.assertRaises(ValueError):
            kernel.step_extrema(data[0], np.eye(1), *data[2:])

    def test_extrema_do_not_span_unrelated_excitations_or_hide_missing_data(self):
        from tolerance_metrics import _step_extrema
        # Opposing DC gains cancel for a simultaneous step. The two
        # individual sweeps occupy separate bands at this operating point.
        dc = np.array([[1.,-1.],[1.,1.]])
        response = np.stack([dc*0., dc])
        data = response, dc, np.array([12.,5.]), np.zeros(2), np.ones(2)
        extrema = _step_extrema(*data)
        np.testing.assert_allclose(extrema[0], [11.1,12.9,.8])
        # A single 10% load starts at 5.1 V. Simultaneous loads span
        # 5.2 to 6.8 V, so the largest paired step is 1.6 V.
        np.testing.assert_allclose(extrema[1], [5.1,6.8,1.6])
        response[0,1,1] = np.nan
        self.assertEqual(_step_extrema(*data), [extrema[0], None])

    def test_charge_matches_original_modal_integral(self):
        from coupled_flyback import _Circuit
        rng = np.random.default_rng(881)
        for n in range(2,8):
            a = rng.normal(size=(n,n))
            inductance = (np.eye(n)+a.T@a)*1e-6
            for dt in (1e-14, 1e-9, 1e-5):
                c = _Circuit(inductance, np.linspace(0.,.1,n), 48., np.zeros(n-1),
                             np.zeros(n-1), 0., 0., 30., 1e-4)
                active = tuple(range(n))
                _, r, u, flow = c._parameters(active, True, np.ones(n-1))
                c._inverse(active)
                initial = rng.uniform(.1, .5, size=n)
                propagate = flow.prepare_current(initial, u)
                kernel.bracket(c, flow, active, True, np.linspace(0.,dt,13), propagate, r, u)
                result = propagate.endpoint(dt)
                snapshot = np.array(result)
                propagate.endpoint(2*dt)
                np.testing.assert_array_equal(snapshot, result)
                for expected, actual in zip(flow.values(initial, u, dt), result):
                    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-28)

    def test_conducting_sets_exact_for_one_to_six_outputs(self):
        from coupled_flyback import _Circuit
        rng = np.random.default_rng(1703)
        for n in range(2, 8):
            turns = rng.uniform(.1, 1., n)
            matrix = (np.outer(turns, turns) + np.diag(turns**2*.005))*1e-4
            c = _Circuit(matrix, np.full(n, .1), 48., np.full(n-1, .6),
                         np.full(n-1, .04), .3, .1, 30., 2e-5)
            for k in range(50):
                c.clamp = rng.uniform(10., 70.)
                currents = rng.choice([0., 1e-9, 1.01e-9, .5], n)
                seed = set(np.flatnonzero(rng.integers(0, 2, n)))
                vo = rng.uniform(1., 50., n-1)
                args = currents, seed, bool(k % 2), vo
                with patch.object(kernel, 'ENABLED', False):
                    expected = c._settle(*args)
                self.assertEqual(c._settle(*args), expected)
            self.assertTrue(np.any(c._states.table[:, 0]))
        # Ambiguous transitions must still use the original decision.
        with patch.object(kernel._LIB, 'flyback_settle', return_value=128):
            self.assertEqual(c._settle(*args), expected)

    def test_narrow_pulse_before_first_grid_point(self):
        from coupled_flyback import _Circuit
        matrix = np.array([[100., 48.], [48., 25.]]) * 1e-6
        circuit = _Circuit(matrix, [1., .1], 48., [.6], [10.], .2, .1, 30., 20e-6)
        args = (np.array([1., 0.]), False, 24e-6, np.array([14.26]), 0.)
        with patch.object(kernel, 'ENABLED', False):
            end, original = circuit._phase(*args)
        with patch.object(kernel._LIB, 'flyback_bracket', wraps=kernel._LIB.flyback_bracket) as native, \
             patch.object(kernel._LIB, 'flyback_constraints', wraps=kernel._LIB.flyback_constraints) as recheck:
            result, segments = circuit._phase(*args)
            self.assertGreater(native.call_count, 0)
            self.assertGreaterEqual(recheck.call_count, 2)
        self.assertGreater(segments[0].dt, 0.)
        self.assertLess(segments[0].dt, args[2]/12)
        self.assertEqual([s.active for s in original], [s.active for s in segments])
        np.testing.assert_array_equal([s.dt for s in segments], [s.dt for s in original])
        np.testing.assert_array_equal(result, end)

    def test_fixed_flyback_trial_current(self):
        from coupled_flyback import _Circuit
        matrix = np.array([[100., 48.], [48., 25.]]) * 1e-6
        circuit = _Circuit(matrix, [1., .1], 48., [.6], [10.], .2, .1, 30., 20e-6)
        args = (np.array([1., .05]), False, 24e-6, np.array([14.26]), 0.)
        with patch.object(kernel, 'ENABLED', False):
            end, reference = circuit._phase(*args)
        with patch.object(kernel._LIB, 'flyback_trial_current', wraps=kernel._LIB.flyback_trial_current) as native:
            result, actual = circuit._phase(*args)
            self.assertGreater(native.call_count, 0)
        self.assertEqual([s.active for s in actual], [s.active for s in reference])
        np.testing.assert_array_equal([s.dt for s in actual], [s.dt for s in reference])
        np.testing.assert_array_equal(result, end)

    def test_qr_trial_currents_and_events(self):
        from qr_coupled_check import fixture
        from power_stage import compute_operating_point
        from qr_coupled import _solution
        for n in (2, 3):
            with self.subTest(outputs=n):
                p = fixture(n)
                _solution.cache_clear()
                with patch.object(kernel, 'ENABLED', False):
                    expected = compute_operating_point(p)
                _solution.cache_clear()
                with patch.object(kernel._LIB, 'flyback_trial_current', wraps=kernel._LIB.flyback_trial_current) as native:
                    actual = compute_operating_point(p)
                    self.assertGreater(native.call_count, 0)
                for key in ('Ts', 'T_on', 'T_demag', 'T_ring', 'I_pk', 'V_feedback'):
                    self.assertEqual(actual[key], expected[key])
                for key in ('t', 'i_winding'):
                    np.testing.assert_array_equal(actual['coupled_solution'][key],
                                                  expected['coupled_solution'][key])


if __name__ == '__main__':
    unittest.main(verbosity=2)
