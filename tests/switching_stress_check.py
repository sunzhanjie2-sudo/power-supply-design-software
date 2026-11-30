"""Check the opt-in QR stress model without a simulator or a production fixture."""
import json
from hashlib import sha256
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from switching_stress import _qr_prethreshold_drive, attach, estimate_edge, normalize, replay_diode_boundary
from qr_miller_drive import blocking_drive, read_feedback_capacitance


_MOS_FIXTURE = b'''\
.subckt MOCK_MOS 1 2 3
Ld 1 d1k .5n
LG 2 g2 1n
Ls 3 ss 1n
Rg1 g2 g {rg}
.param rg=2
Cgs g 3 900p
Cref 40 0 1p
E2 40 50 value {V(g,d1k)}
V2 50 0 0
Gcdg d1k g value {V(alfa)*I(V2)*1e12}
Ecap alfa 0 TABLE = {V(d1k,ss)}
+(0.1,500p) (30,200p) (40,10p) (320,10p)
.ends MOCK_MOS
'''


class SwitchingStressChecks(unittest.TestCase):
    def test_supported_mos_feedback_and_nonlinear_charge_preserve_tail(self):
        points, rg, cgs = read_feedback_capacitance(_MOS_FIXTURE, 'mock_mos', 'DGS')
        self.assertEqual(rg, 2.)
        self.assertAlmostEqual(cgs, 900e-12)
        profile = blocking_drive(points, valley_V=200., driver_V=10., miller_V=6., series_ohm=5.)
        self.assertEqual(profile['gate_current_A'], .8)
        self.assertLess(profile['rise_10_90_s'], .5*profile['time_s'][-1])
        self.assertAlmostEqual(profile['time_s'][-1], profile['miller_charge_C']/.8, places=14)
        curve = [[0.,100e-12],[600.,100e-12]]
        estimate = estimate_edge(1e-6,0.,curve,0.,0.,200.,initial_V=100.,
                                 drive_profile=profile,drive_shape='vendor_miller_charge',
                                 drive_delay_s=6e-9,include_trace=True)
        self.assertEqual(estimate['trace']['reference'], 'design_gate_command_start')
        self.assertGreater(estimate['peak_V'], 200.)
        with self.assertRaises(ValueError):
            read_feedback_capacitance(_MOS_FIXTURE.replace(b'Gcdg d1k g',b'Gcdg g d1k'), 'MOCK_MOS', 'DGS')
        with self.assertRaises(ValueError):
            read_feedback_capacitance(_MOS_FIXTURE, 'MOCK_MOS', 'GDS')
        with self.assertRaises(ValueError):
            blocking_drive(points, valley_V=400., driver_V=10., miller_V=6., series_ohm=5.)

    def test_constant_capacitance_mos_and_rectifier_limit(self):
        curve = [[0., 100e-12], [600., 100e-12]]
        mos = estimate_edge(1e-6, 0., curve, 0., 1., 100.)
        self.assertAlmostEqual(mos['peak_V'], 200., places=4)
        self.assertAlmostEqual(mos['peak_delay_s'], .5 * math.pi * 10e-9, places=14)
        self.assertAlmostEqual(mos['frequency_Hz'], 1. / (2. * math.pi * 10e-9))
        rectifier = estimate_edge(1e-6, 0., curve, 0., 0., 200., initial_V=125.)
        self.assertAlmostEqual(rectifier['peak_V'], 275., places=4)
        ramped = estimate_edge(1e-6, 0., curve, 0., 0., 200., initial_V=125., rise_s=100e-9)
        self.assertLess(ramped['peak_V'], rectifier['peak_V'])

    def test_ramp_trace_preserves_design_time_peak_and_lobes(self):
        curve = [[0., 100e-12], [600., 100e-12]]
        rise = 20e-9
        ramped = estimate_edge(1e-6, 0., curve, 0., 0., 200., initial_V=125.,
                               rise_s=rise, include_trace=True)
        # Linear LC: the first crest follows the midpoint of the ramp by half a period.
        self.assertAlmostEqual(ramped['peak_delay_s'], rise / 2 + math.pi * 1e-8, places=14)
        self.assertAlmostEqual(ramped['peak_V'], 200. + 75. * math.sin(1.), places=4)
        trace = ramped['trace']
        self.assertEqual(trace['reference'], 'design_blocking_drive_start')
        self.assertEqual(trace['time_s'][0], 0.)
        self.assertEqual(trace['voltage_V'][0], 125.)
        top = trace['time_s'].index(ramped['peak_delay_s'])
        self.assertAlmostEqual(trace['voltage_V'][top], ramped['peak_V'], places=7)
        self.assertLess(min(trace['voltage_V'][top + 1:]), 200.)
        self.assertGreater(trace['time_s'][-1], ramped['peak_delay_s'])

    def test_reviewed_mos_gate_charge_predicts_blocking_drive_start(self):
        params = dict(mos_charge_mode='curve', Vth=4., Vgs=10., Rg=3.5,
                      spice_config=dict(driver_resistance=3.))
        params['mos_charge_curve'] = {
            'schema': 'power-design.mos-gate-charge.v1',
            'points': [[0., 0.], [4e-9, 4.], [6e-9, 6.], [9e-9, 6.], [12e-9, 10.]],
            'Qgs_ref_C': 6e-9, 'Qplateau_end_C': 9e-9, 'reviewed': True,
        }
        gate = _qr_prethreshold_drive(params)
        self.assertEqual(gate['gate_charge_at_threshold_C'], 4e-9)
        self.assertEqual(gate['equivalent_gate_capacitance_F'], 1e-9)
        tau, duration = 6.5e-9, 5e-9
        v5 = 10. * (1. - tau / duration * (1. - math.exp(-duration / tau)))
        self.assertAlmostEqual(gate['delay_s'], duration + tau * math.log((10.-v5) / 6.), places=15)

        curve = [[0., 100e-12], [600., 100e-12]]
        delayed = estimate_edge(1e-6, 0., curve, 0., 0., 200., initial_V=125.,
                                rise_s=20e-9, include_trace=True, drive_delay_s=gate['delay_s'])
        trace = delayed['trace']
        self.assertEqual(trace['reference'], 'design_gate_command_start')
        self.assertEqual(trace['time_s'][:2], [0., gate['delay_s']])
        self.assertEqual(trace['voltage_V'][:2], [125., 125.])
        self.assertAlmostEqual(delayed['peak_delay_s'], gate['delay_s'] + 10e-9 + math.pi * 1e-8, places=14)
        self.assertAlmostEqual(delayed['peak_V'], 200. + 75. * math.sin(1.), places=4)
        self.assertIsNone(_qr_prethreshold_drive(dict(params, Vth=6.5)))
        self.assertIsNone(_qr_prethreshold_drive(dict(params, spice_config={})))

    def test_first_order_drive_uses_10_to_90_time(self):
        from scipy.optimize import brentq
        # With identical drive and LC time constants, the normalized undamped
        # response is 1 - [exp(-u) + cos(u) + sin(u)] / 2, u = t / tau.
        tau = 10e-9
        curve = [[0., 100e-12], [600., 100e-12]]
        expected_u = brentq(lambda u: math.exp(-u) + math.sin(u) - math.cos(u),
                           math.pi, 1.5 * math.pi)
        predicted = estimate_edge(1e-6, 0., curve, 0., 0., 200., initial_V=125.,
                                  rise_s=tau * math.log(9.), drive_shape='first_order_10_90')
        expected_v = 125. + 75. * (1. - (math.exp(-expected_u) + math.cos(expected_u)
                                          + math.sin(expected_u)) / 2.)
        self.assertAlmostEqual(predicted['peak_delay_s'], expected_u * tau, places=14)
        self.assertAlmostEqual(predicted['peak_V'], expected_v, places=4)

    def test_nonlinear_mos_solves_conservation_about_the_plateau(self):
        # At 100 V, C=200 pF and the slope above 100 V is -0.5 pF per V.
        # At a 200 V peak the incremental stored energy above the driven
        # plateau is 1/2*C(100)*100^2 + slope*100^3/3.
        curve = [[0., 250e-12], [250., 125e-12], [400., 100e-12]]
        inductance = 1e-6
        initial_energy = .5 * 200e-12 * 100. ** 2 - .5e-12 * 100. ** 3 / 3.
        initial_current = math.sqrt(2. * initial_energy / inductance)
        result = estimate_edge(inductance, 0., curve, 0., initial_current, 100.)
        self.assertAlmostEqual(result['peak_V'], 200., places=4)
        expected_charge = 250e-12 * 200. - .5 * .5e-12 * 200. ** 2
        expected_energy = .5 * 250e-12 * 200. ** 2 - .5e-12 * 200. ** 3 / 3.
        self.assertAlmostEqual(result['charge_at_peak_C'], expected_charge, places=13)
        self.assertAlmostEqual(result['energy_at_peak_J'], expected_energy, places=11)

    def test_clamp_and_short_curve_are_distinct(self):
        curve = [[0., 100e-12], [175., 100e-12]]
        missed = estimate_edge(1e-6, 0., curve, 0., 1., 100.)
        self.assertEqual(missed['status'], 'outside_curve')
        self.assertIsNone(missed['peak_V'])
        clamped = estimate_edge(1e-6, 0., curve, 0., 1., 100., clamp_V=160.)
        self.assertEqual(clamped['peak_V'], 160.)
        self.assertTrue(clamped['clamped'])
        waiting = estimate_edge(1e-6, 0., curve, 0., 1., 100., duration_s=1e-9)
        self.assertEqual(waiting['status'], 'window_limited')

    def test_qr_edge_data_binding_and_partial_coverage(self):
        curve = [[0., 150e-12], [800., 60e-12]]
        p = dict(topology='QR-FLYBACK', Coss=100e-12, Kc=1.5,
                 parasitic_config=dict(lp_pcb=20e-9, rails={'OUT1': {'l_pcb': 5e-9}},
                   switching_stress=dict(enabled=True, devices={
                       'Q1': dict(capacitance_curve=curve, source='synthetic', leakage_H=2e-6),
                       'D_O1': dict(capacitance_curve=curve, leakage_H=250e-9),
                   })))
        op = dict(V_in=400., V_in_bus=399., V_r=120., V_out=60., V_out_cap=60.5, N=2.,
                  V_sw_max=600., V_d_max=259.5, I_sw_pk=2., D=.3, Ts=15e-6,
                  clamp={'V_ceiling': 600., 'V_plateau': 519.})
        evidence = attach(p, op, {})
        self.assertEqual(op['V_sw_max'], 600.)
        self.assertEqual(op['V_d_max'], 259.5)
        q1, diode = evidence['rows']
        self.assertEqual(q1['status'], 'ideal_clamp')
        self.assertEqual(q1['parameters']['pcb_H'], 20e-9)
        self.assertEqual(diode['event'], 'diode_reverse')
        self.assertEqual(diode['plateau_V'], 260.)
        self.assertEqual(diode['parameters']['initial_voltage_V'], 120.5)
        self.assertEqual(diode['status'], 'capacitive_only')
        self.assertGreater(diode['peak_V'], diode['plateau_V'])
        self.assertIn('switching_stress', op)
        json.dumps(evidence, allow_nan=False)
        p['component_management'] = {'items': {'Q1': {'model': 'BOM-Q1'}}}
        p['parasitic_config']['switching_stress']['devices']['Q1']['part_number'] = 'different-Q1'
        mismatched = attach(p, op, {})['rows'][0]
        self.assertEqual(mismatched['status'], 'part_mismatch')
        self.assertIsNone(mismatched['peak_V'])

    def test_capacitive_rectifier_uses_primary_driven_leakage_and_mos_edge(self):
        curve = [[0., 150e-12], [800., 60e-12]]
        diode_spec = dict(capacitance_curve=curve, qrr_C=0.)
        p = dict(topology='QR-FLYBACK', Coss=100e-12, tr=20e-9,
                 parasitic_config=dict(lp_pcb=0.2e-6, rails={'OUT1': {'l_pcb': 5e-9}},
                    switching_stress=dict(enabled=True, devices={'D_O1': diode_spec})))
        matrix = [[100., 46., 18.], [46., 25., 9.5], [18., 9.5, 4.]]
        op = dict(V_in=400., V_in_bus=399., V_r=120., I_sw_pk=2., D=.3, Ts=15e-6,
                  qr_coupled_model=dict(L=[[x * 1e-6 for x in row] for row in matrix],
                                        R=[0.1, 0.01, 0.02]),
                  output_ops=[dict(V_out=60., N=2.), dict(V_out=12., N=8.)])
        row = attach(p, op, {})['rows'][1]
        expected_leak = (25. - 46. ** 2 / 100.2) * 1e-6
        self.assertAlmostEqual(row['parameters']['leakage_H'], expected_leak, places=14)
        self.assertEqual(row['parameters']['pcb_H'], 5e-9)
        self.assertEqual(row['parameters']['edge_rise_s'], 20e-9)
        self.assertEqual(row['parameters']['edge_rise_source'], 'mos_turn_on_tr')
        self.assertEqual(row['parameters']['edge_drive_shape'], 'linear')
        self.assertIn('trace', row)
        diode_spec['edge_rise_s'] = 0.
        step = attach(p, op, {})['rows'][1]
        self.assertEqual(step['parameters']['edge_rise_s'], 0.)
        self.assertEqual(step['parameters']['edge_rise_source'], 'rectifier_input')
        self.assertEqual(step['parameters']['edge_drive_shape'], 'linear')
        self.assertGreater(step['peak_V'], row['peak_V'])
        diode_spec['leakage_H'] = 1e-6
        overridden = attach(p, op, {})['rows'][1]
        self.assertEqual(overridden['parameters']['leakage_H'], 1e-6)
        self.assertEqual(overridden['parameters']['pcb_H'], 5e-9)

    def test_diode_boundary_replay_uses_only_observed_boundary(self):
        curve = [[0., 100e-12], [500., 100e-12]]
        p = dict(parasitic_config={'switching_stress': {'enabled': True, 'devices': {
            'D_O1': {'capacitance_curve': curve, 'qrr_C': 0.}}}})
        params = dict(leakage_H=1e-6, pcb_H=0., pcb_ohm=0., winding_dc_ohm=None,
                      parallel_capacitance_F=0., clamp_V=None, snubber_R_ohm=10.,
                      snubber_C_F=0., edge_rise_s=0., qrr_C=0.)
        prediction = dict(ref='D_O1', event='diode_reverse', peak_V=260., parameters=params)
        observed = dict(event_s=1e-6, window_s=[1e-6, 1.5e-6], plateau_window_s=[1.4e-6, 1.5e-6],
                        initial_voltage_V=125., plateau_V=200., peak_V=220.)
        replay = replay_diode_boundary(p, prediction, observed)
        self.assertAlmostEqual(replay['peak_V'], 275., places=4)
        self.assertEqual(replay['scope'], 'simulation_conditioned_diagnostic')
        self.assertEqual(replay, replay_diode_boundary(p, prediction, dict(observed, peak_V=400.)))
        self.assertEqual(prediction['peak_V'], 260.)
        self.assertEqual(replay_diode_boundary(p, prediction, dict(observed, plateau_window_s=None))['status'],
                         'missing_boundary')
        fixed = replay_diode_boundary(p, dict(prediction, plateau_V=210.),
            dict(observed, plateau_V=None, plateau_window_s=None), use_design_plateau=True)
        self.assertAlmostEqual(fixed['peak_V'], 295., places=4)
        self.assertEqual(fixed['plateau_source'], 'design')
        self.assertIsNone(fixed['plateau_window_s'])
        params['qrr_C'] = None
        self.assertIsNone(replay_diode_boundary(p, prediction, observed))

    def test_vendor_junction_opt_in_requires_bom_frozen_bytes_and_zero_storage(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fixture.lib'
            lib = b'.MODEL DTEST D(IS=1e-12 RS=20m CJO=100p VJ=1 M=.4 BV=300 TT=0)\n'
            path.write_bytes(lib)
            binding = dict(path=str(path), subcircuit='DTEST', pins=['A','K'], manufacturer='Test',
                           part_number='test-sic', source_url='https://example.invalid/spec',
                           sha256=sha256(lib).hexdigest())
            entry = dict(capacitance_curve=[[0., 150e-12], [800., 60e-12]], leakage_H=1e-6)
            p = dict(topology='QR-FLYBACK', Coss=100e-12, tr=20e-9,
                     component_management={'items': {'D1': {'model': 'TEST-SIC', 'voltage_V': 400.}}},
                     parasitic_config=dict(switching_stress=dict(enabled=True, devices={'D_O1': entry}),
                                           vendor_models={'D_O1': binding}))
            op = dict(V_in=200., V_r=80., V_out=40., N=2., I_sw_pk=2., D=.3, Ts=15e-6)
            old = attach(p, op, {})['rows'][1]
            self.assertEqual(old['status'], 'capacitive_only')
            self.assertEqual(old['parameters']['capacitance_source'], 'curve')

            entry['capacitance_source'] = 'vendor_junction'
            chosen = attach(p, op, {})['rows'][1]
            self.assertEqual(chosen['status'], 'estimated')
            self.assertEqual(chosen['parameters']['part_number'], 'test-sic')
            self.assertEqual(chosen['parameters']['device_series_ohm'], .020)
            self.assertEqual(chosen['parameters']['vendor_junction']['library_sha256'], binding['sha256'])
            self.assertEqual(chosen['parameters']['vendor_junction']['reverse_limit_V'], 300.)
            self.assertNotEqual(chosen['peak_V'], old['peak_V'])
            self.assertEqual(chosen['curve_max_V'], 300.)
            obs = dict(event_s=1e-6, window_s=[1e-6, 1.5e-6], initial_voltage_V=100.)
            self.assertIsNotNone(replay_diode_boundary(p, chosen, obs, use_design_plateau=True)['peak_V'])

            stored = lib.replace(b'TT=0', b'TT=5n')
            path.write_bytes(stored)
            altered = attach(p, op, {})['rows'][1]
            self.assertEqual(altered['status'], 'vendor_junction_unavailable')
            self.assertIn('SHA-256', altered['notes'][0])
            self.assertIsNone(altered['peak_V'])
            self.assertIsNone(replay_diode_boundary(p, chosen, obs, use_design_plateau=True))

            binding['sha256'] = sha256(stored).hexdigest()
            with_recovery = attach(p, op, {})['rows'][1]
            self.assertEqual(with_recovery['status'], 'vendor_junction_unavailable')
            self.assertIn('储存', with_recovery['notes'][0])
            p['component_management']['items']['D1']['model'] = 'other'
            mismatched = attach(p, op, {})['rows'][1]
            self.assertEqual(mismatched['status'], 'vendor_junction_unavailable')
            self.assertIn('BOM', mismatched['notes'][0])

    def test_recovery_requires_explicit_units_and_preserves_zero(self):
        cfg = {'enabled': True, 'devices': {'D_O1': {'qrr_C': 0.}}}
        self.assertEqual(normalize(cfg), cfg)
        with self.assertRaisesRegex(ValueError, 'trr'):
            normalize({'devices': {'D_O1': {'qrr_C': 20e-9}}})
        with self.assertRaisesRegex(ValueError, '0 V'):
            normalize({'devices': {'Q1': {'capacitance_curve': [[1., 1e-10], [10., 1e-11]]}}})
        with self.assertRaisesRegex(ValueError, '严格递增'):
            normalize({'devices': {'Q1': {'capacitance_curve': [[0., 1e-10], [0., 1e-11]]}}})


if __name__ == '__main__':
    unittest.main()
