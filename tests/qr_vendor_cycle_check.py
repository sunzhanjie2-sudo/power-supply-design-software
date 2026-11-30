"""Focused tests for the original QR-MOS reciprocal charge primitive."""
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qr_charge_cycle import DrainDampingRC
from qr_vendor_cycle import DifferentialCapacitance, PackageBranch, VendorQRMos, bound_vendor_mos


def primitive():
    capacitance = DifferentialCapacitance(((0., 2e-10), (20., 1e-10), (300., 5e-12)))
    package = PackageBranch(1e-9, 10.)
    return VendorQRMos(capacitance, capacitance, 1e-9, 4., 4.6, 15., 4., 20., .01, .025, .01, .2,
                       .01, .043, DrainDampingRC(100., 100e-12), package, package, package, '', 'test')


class QRVendorCycleTest(unittest.TestCase):
    def test_reciprocal_rates_satisfy_same_signed_port_currents(self):
        mos = primitive()
        for bias in (.03, 30., 251.):
            with self.subTest(bias=bias):
                cgd = mos.cgd(bias)
                capacitance = np.array([[mos.cds(bias)+cgd, -cgd], [-cgd, mos.cgs_F+cgd]])
                ports = np.array([1.45, -.36])
                rates = np.asarray(mos.voltage_rates(bias, *ports))
                np.testing.assert_allclose(capacitance @ rates, ports, rtol=1e-12, atol=1e-12)

    def test_channel_cutoff_triode_and_saturation(self):
        mos = primitive()
        self.assertEqual(mos.channel_current(250., mos.threshold_V), 0.)
        self.assertEqual(mos.channel_current(0., 10.), 0.)
        currents = [mos.channel_current(v, 6.) for v in (.04, .12, .5, 5., 150.)]
        self.assertTrue(np.all(np.diff(currents) > 0.))
        self.assertAlmostEqual(mos.channel_current(-.12, 6.), -currents[1], places=12)
        self.assertGreater(mos.channel_current(.5, 10.), mos.channel_current(.5, 6.))
        self.assertAlmostEqual(mos.channel_current(.5, 17.), mos.channel_current(.5, 15.), places=12)

    def test_tables_hold_vendor_endpoints_and_reject_invalid_input(self):
        table = DifferentialCapacitance(((1., 2e-10), (5., 1e-10)))
        self.assertEqual(table(-2.), 2e-10)
        self.assertAlmostEqual(table(3.), 1.5e-10, places=19)
        self.assertEqual(table(20.), 1e-10)
        with self.assertRaises(ValueError):
            DifferentialCapacitance(((1., 2e-10), (1., 1e-10)))

    def test_binding_rejects_hash_change_bom_mismatch_and_unsupported_network(self):
        with TemporaryDirectory() as temporary:
            library = Path(temporary)/'unsupported.lib'
            source = b'.SUBCKT unsupported D G S\nR1 D S 1Meg\n.ENDS unsupported\n'
            library.write_bytes(source)
            model = dict(path=str(library), manufacturer='Fixture', subcircuit='unsupported', pins=('D','G','S'),
                         part_number='Test Model', source_url='https://example.com/test.lib')
            p = dict(parasitic_config=dict(vendor_models=dict(Q1=model)),
                     component_management=dict(items=dict(Q1=dict(model='Test Model'))))
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                bound_vendor_mos(p)
            model['sha256'] = sha256(source).hexdigest()
            with self.assertRaises(ValueError):
                bound_vendor_mos(p)
            p['component_management']['items']['Q1']['model'] = 'Different'
            with self.assertRaisesRegex(ValueError, 'BOM'):
                bound_vendor_mos(p)
            p['component_management']['items']['Q1']['model'] = 'Test Model'
            library.write_bytes(source+b'* changed\n')
            with self.assertRaisesRegex(ValueError, '已变化'):
                bound_vendor_mos(p)


if __name__ == '__main__':
    unittest.main()
