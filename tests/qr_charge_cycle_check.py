"""Verify signed winding state, energy and diode charge in a QR fixture."""

from dataclasses import replace
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diode_charge import DiodeJunction
from qr_charge_cycle import (ChargeClamp, ChargeCycleError, ChargeSwitch, ClampSwitchDiode,
                             DrainDampingRC, OutputCapBank, QRChargeCircuit)


def fixture(breakdown=120.):
    inductance = np.array([80., 20., 4.])*1e-6
    coupling = np.array([[1., .984, .979], [.984, 1., .98], [.979, .98, 1.]])
    matrix = np.sqrt(np.outer(inductance, inductance))*coupling
    main = DiodeJunction(1e-10, 1.3, .06, 0., 200e-12, .4, breakdown_V=150.)
    auxiliary = DiodeJunction(6e-7, 2.41, .07, 35e-9, 73e-12, .333, breakdown_V=breakdown)
    sw = ChargeSwitch(.5, ((0., 300e-12),))
    clamp = ChargeClamp(ClampSwitchDiode(.7, .01, 1e9, 32e-12, .1), 4000., 5e-9)
    circuit = QRChargeCircuit(matrix, [.12, .08, .1], 24., [12., 3.1], (main, auxiliary), sw, clamp)
    gate = [(0., 0.), (70e-9, 1.), (3e-6, 1.), (3.06e-6, 0.), (10e-6, 0.)]
    return circuit, gate, circuit.seed(.45, 32.)


class QRChargeCycleTests(unittest.TestCase):
    def test_drain_rc_retains_memory_and_accounts_for_dissipation(self):
        rc = DrainDampingRC(100., 100e-12)
        duration = rc.tau_s
        self.assertAlmostEqual(rc.capacitor_from_pwl([0., duration], [5., 5.], 0.),
                               5.*(1.-np.exp(-1.)), places=12)
        self.assertAlmostEqual(rc.capacitor_from_pwl([0., duration], [0., 5.], 0.),
                               5.*np.exp(-1.), places=12)
        self.assertAlmostEqual(rc.equivalent_capacitance(1./(2.*np.pi*duration)), 50e-12, places=25)
        old, gate, _ = fixture()
        switch = replace(old.switch, drain_damping=rc)
        circ = QRChargeCircuit(old.matrix, old.r_winding, old.vin, old.outputs, old.diodes[1:], switch, old.clamp)
        seed = circ.seed(.45, 32.)
        _, pieces = circ.integrate(gate, seed, rtol=6e-7, samples=True)
        record = circ.characterize(gate, seed, pieces)
        signal = record['signals']
        np.testing.assert_array_equal(signal['drain_damping_A'],
            (signal['drain'] - signal['drain_damping_cap_V']) / rc.resistance_ohm)
        self.assertGreater(record['energy']['mos_damping_resistor_J'], 0.)
        self.assertLess(abs(record['energy']['balance_J']), abs(record['energy']['input_J'])*.002)

    def test_fixture_conserves_energy_and_periodic_diode_charge(self):
        circuit, gate, seed = fixture()
        record = circuit.periodic(gate, seed)
        self.assertTrue(record['periodic'])
        self.assertLess(record['closure_residual'], 3e-4)
        self.assertLess(abs(record['energy']['balance_J']), record['energy']['input_J']*.002)
        self.assertLess(abs(record['energy']['stored_change_J']), record['energy']['input_J']*.01)
        signal = record['signals']
        self.assertLess(np.min(signal['terminal'][2]), -.02)
        self.assertGreater(np.max(signal['terminal'][2]), 1.)
        self.assertLess(np.min(signal['storage'][2]), -.01)
        self.assertEqual(np.max(np.abs(signal['storage'][1])), 0.)
        self.assertLess(np.max(np.abs(record['diode_storage_change_C'])), 1e-10)
        intrinsic = signal['conduction'] + signal['storage'] + signal['depletion']
        np.testing.assert_allclose(intrinsic, signal['intrinsic'], atol=1e-10)
        np.testing.assert_array_equal(signal['wind'][1:], signal['terminal'][1:])
        self.assertFalse(circuit.output_charge_balance(record, (10., 100.), (0., 0.))['passed'])
        resistance = circuit.outputs / (record['diode_terminal_charge_C'][1:] / record['period_s'])
        self.assertTrue(circuit.output_charge_balance(record, resistance, (0., 0.))['passed'])

    def test_capacitor_port_and_clamp_esr_obey_branch_kcl_and_energy(self):
        old, gate, _ = fixture()
        cap_banks = (OutputCapBank(((22e-6,.02),(10e-6,.035)), 220., .3),
                     OutputCapBank(((100e-6,.1),(.1e-6,.025)), 33.))
        clamp = replace(old.clamp, capacitor_esr_ohm=.01)
        c = QRChargeCircuit(old.matrix, old.r_winding, old.vin, old.outputs, old.diodes[1:],
                            old.switch, clamp, output_banks=cap_banks)
        seed = c.seed(.45, 32.)
        _, solved = c.integrate(gate, seed, rtol=6e-7, samples=True)
        record = c.characterize(gate, seed, solved)
        s = record['signals']
        self.assertEqual(record['scope'], 'fixed-gate-parallel-rc-output-ports-electrical-window')
        self.assertTrue(np.all(record['energy']['output_esr_J'] > 0.))
        np.testing.assert_allclose(s['clamp']-s['clamp_cap_V'], .01*s['clamp_cap_A'], atol=1e-12)
        for i, current in enumerate(s['output_capacitor_A']):
            np.testing.assert_allclose(current.sum(axis=0)+s['output_load_A'][i], s['wind'][i+1], atol=1e-12)
        self.assertGreater(float(np.ptp(s['output_port_V'][1])), .02)
        self.assertLess(abs(record['energy']['balance_J']), abs(record['energy']['input_J'])*.002)

    def test_endpoint_failures_do_not_return_a_solution(self):
        circuit, gate, seed = fixture(breakdown=2.)
        with self.assertRaisesRegex(ChargeCycleError, r'D_O2.*反向击穿'):
            circuit.integrate(gate, seed)
        with self.assertRaisesRegex(ChargeCycleError, '门极'):
            circuit.periodic([(0., 1.), (10e-6, 0.)], seed)

    def test_supported_avalanche_carries_charge_and_energy_without_voltage_clipping(self):
        old, _, _ = fixture()
        auxiliary = replace(old.diodes[-1], breakdown_V=12., breakdown_current_A=5e-6)
        circuit = QRChargeCircuit(old.matrix,old.r_winding,old.vin,old.outputs,
                                   (old.diodes[1],auxiliary),old.switch,old.clamp)
        seed = circuit.boundary_state((0.,0.,-.12),30.,32.,(-26.,-9.,-11.9))
        gate=[(0.,0.),(150e-9,0.)]
        _, solved=circuit.integrate(gate,seed,rtol=6e-7,samples=True)
        result=circuit.characterize(gate,seed,solved)
        s=result['signals']
        self.assertEqual(result['diode_avalanche_enabled'].tolist(),[False,False,True])
        self.assertGreater(result['diode_junction_reverse_peak_V'][-1],12.)
        self.assertLess(result['diode_avalanche_peak_A'][-1],-10.*auxiliary.breakdown_current_A)
        self.assertLess(result['diode_avalanche_charge_C'][-1],0.)
        self.assertGreater(result['energy']['diode_avalanche_J'][-1],0.)
        self.assertEqual(result['energy']['diode_avalanche_J'][0],0.)
        np.testing.assert_allclose(s['conduction']+s['storage']+s['depletion'],s['intrinsic'],atol=1e-11)
        np.testing.assert_allclose(s['terminal_voltage'][-1],s['junction'][-1]+auxiliary.series_ohm*s['terminal'][-1])

    def test_non_finite_caps_or_singular_magnetics_are_rejected(self):
        circuit, _, _ = fixture()
        with self.assertRaisesRegex(ChargeCycleError, '正定'):
            QRChargeCircuit(np.ones((3, 3)), circuit.r_winding, circuit.vin, circuit.outputs,
                            circuit.diodes[1:], circuit.switch, circuit.clamp)
        with self.assertRaisesRegex(ChargeCycleError, '输出电容曲线'):
            QRChargeCircuit(circuit.matrix, circuit.r_winding, circuit.vin, circuit.outputs,
                            circuit.diodes[1:], replace(circuit.switch, capacitance_curve=((0., -1e-9),)),
                            circuit.clamp)


if __name__ == '__main__':
    unittest.main(verbosity=2)
