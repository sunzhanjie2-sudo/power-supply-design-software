"""Independent electrical and numerical checks for the loop sweep kernel."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()

import control as ct
import numpy as np

from calculation_scheduler import CalculationCancelled
from design_engine.specification import load_spec
from input_voltage_range import _cancellation_scope
import loop_tuning as loop
import power_kernel as kernel
from plants import build_loop_models, Compensator2P2Z, Compensator3P3Z
from power_stage import compute_operating_point
from qr_loop import _bank_admittance


class TransferChecks(unittest.TestCase):
    def test_equal_time_constants_and_neighboring_physical_poles(self):
        # Three equal time constants, a distinct nearby one and ideal C.
        tau = 220e-6*.034
        bank = ((220e-6,tau), (220e-6,tau), (22e-6,22e-6*.34),
                (15e-6,tau*(1+1e-7)), (3e-6,0.), (1e-6,0.))
        num,den = _bank_admittance(bank)
        self.assertEqual(np.count_nonzero(den), 3)
        self.assertEqual(np.count_nonzero(num), 3)
        s = 2j*np.pi*np.geomspace(.01,1e6,6000)
        expected = sum(s*c/(1+s*t) for c,t in bank)
        y = np.polyval(num[::-1],s)/np.polyval(den[::-1],s)
        np.testing.assert_allclose(y,expected,rtol=3e-14)
        self.assertEqual(_bank_admittance(((1.,0.), (2.,0.))), ((0.,3.), (1.,0.)))

    def test_qr_reference_full_grid_compared_with_branch_kcl(self):
        p = load_spec(json.loads((ROOT/'examples/90W_QR_L6565_252_442V_REFERENCE.json').read_bytes()))
        for vin in (p['V_in_min'],p['V_in_max']):
            case = dict(p,V_in=vin)
            op = compute_operating_point(case)
            models, detail = build_loop_models(case,op)
            x = detail.qr_linearization
            s = 2j*np.pi*np.geomspace(.01,1e6,6000)
            y = x['output_conductance']
            for rail,ratio in zip(op['outputs'],x['multi_output']['voltage_ratios'],strict=True):
                for c in rail['output_capacitors']:
                    y = y + ratio**2*s*c['C']/(1+s*c['ESR']*c['C'])
            gain = x['d_iout_d_ipk']/x['sense_gain']
            command = loop._frequency_values(models[0],s)[0,0]
            np.testing.assert_allclose(command,gain/y,rtol=5e-13)
            load = loop._frequency_values(models[0]._load_plant,s)[0]
            np.testing.assert_allclose(load[0],command,rtol=2e-11,atol=1e-12)
            np.testing.assert_allclose(load[1],-1/y,rtol=2e-11,atol=1e-12)

    def test_compensators_keep_original_gain_poles_and_zeros(self):
        s = ct.tf('s')
        for kp in (0., 15., 2314.712):
            two = Compensator2P2Z(kp,172.5,32510.)
            three = Compensator3P3Z(kp,121.,172.5,20448.,32510.)
            for a,b in [(two.get_transfer_function(), kp*(1+s/two.wz)/s/(1+s/two.wp)),
                        (three.get_transfer_function(), kp*(1+s/three.wz1)*(1+s/three.wz2)
                         /s/(1+s/three.wp1)/(1+s/three.wp2))]:
                np.testing.assert_allclose(a.num[0][0], b.num[0][0], rtol=1e-15)
                np.testing.assert_allclose(a.den[0][0], b.den[0][0], rtol=1e-15)


@unittest.skipUnless(kernel.ENABLED, 'requires compiled backend')
class NativeSweepChecks(unittest.TestCase):
    def setUp(self):
        loop._sweep_cache.clear()
        self.addCleanup(loop._sweep_cache.clear)

    def test_conjugate_pairs_partial_chunks_and_all_ports(self):
        rng = np.random.default_rng(903)
        for n,m,p in ((2,1,1),(7,3,2),(34,7,6)):
            a = np.triu(rng.normal(size=(n,n)),1) - np.diag(np.geomspace(2.,1e5,n))
            a[:2,:2] = [[-2.,-100.],[100.,-2.]]
            b,c,d = rng.normal(size=(n,m)),rng.normal(size=(p,n)),rng.normal(size=(p,m))
            model = ct.ss(a,b,c,d)
            z = 1j*np.geomspace(.02,2e6,1542)[::2]
            z[1::2] *= -1
            saved = [v.copy() for v in (model.A,model.B,model.C,model.D,z)]
            with patch.object(kernel,'ENABLED',False):
                reference = loop._frequency_values(model,z)
            loop._sweep_cache.clear()
            with patch.object(kernel._LIB,'schur_response',wraps=kernel._LIB.schur_response) as native:
                actual = loop._schur_sweep(model,z)
                self.assertEqual(native.call_count,4)
                self.assertIsNotNone(actual)
            np.testing.assert_allclose(actual,reference,rtol=1e-11,atol=1e-12)
            for before,after in zip(saved,(model.A,model.B,model.C,model.D,z)):
                np.testing.assert_array_equal(before,after)

    def test_guard_rejects_bad_probe_and_preserves_library_poles(self):
        model = ct.ss([[0.,-2.],[2.,0.]],[[1.],[0.]],[[1.,0.]],[[0.]])
        z = 1j*np.linspace(.5,1.5,515)
        with patch.object(kernel,'schur_response',return_value=np.zeros((1,1,len(z)))):
            np.testing.assert_allclose(loop._frequency_values(model,z),model(z,squeeze=False))
        z[123] = 2j
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            actual = loop._frequency_values(model,z)
            expected = model(z,squeeze=False)
        np.testing.assert_allclose(actual,expected,equal_nan=True)
        with self.assertRaises(ValueError):
            kernel.schur_response(np.ones((3,3)),np.ones((3,1)),np.ones((1,3)),
                                  np.ones((1,1)),np.arange(3.))

    def test_cancellation_does_not_publish_partial_sweep(self):
        model = ct.ss([[-1.,.3],[.1,-2.]],[[1.],[1.]],[[1.,0.]],[[0.]])
        z = 1j*np.geomspace(.1,500.,6000)
        with patch.object(kernel._LIB,'schur_response',wraps=kernel._LIB.schur_response) as native:
            with self.assertRaises(CalculationCancelled), _cancellation_scope(lambda: native.call_count >= 2):
                loop._frequency_values(model,z)
            self.assertEqual(native.call_count,2)
            loop._frequency_values(model,z)[:] = np.nan
            self.assertEqual(native.call_count,26)
            result = loop._frequency_values(model,z)
            self.assertTrue(np.isfinite(result).all())
            self.assertEqual(native.call_count,26)
            model.B[0,0] *= 2
            self.assertFalse(np.array_equal(loop._frequency_values(model,z),result))
            self.assertEqual(native.call_count,50)

    def test_horner_and_pole_diagnostics(self):
        w = np.geomspace(.001,1e7,8201)
        g = ct.tf([1.,-300.,-1e4],[1.,6e4,1e7,0.])
        with patch.object(kernel._LIB,'transfer_response',wraps=kernel._LIB.transfer_response) as native:
            actual = loop._frequency_values(g,1j*w)
            self.assertEqual(native.call_count,2)
        np.testing.assert_allclose(actual,g(1j*w,squeeze=False),rtol=2e-14,atol=1e-14)
        w[25] = 0
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            np.testing.assert_allclose(loop._frequency_values(g,1j*w),
                                       g(1j*w,squeeze=False),equal_nan=True)
        self.assertIsNone(kernel.transfer_response(np.ones(66),np.ones(1),w))


if __name__ == '__main__':
    unittest.main(verbosity=2)
