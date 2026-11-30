"""Series recovery fixture conserves conduction and both junction charges."""

from dataclasses import replace
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diode_charge import DiodeJunction, series_recovery


class DiodeJunctionChecks(unittest.TestCase):
    model = DiodeJunction(500e-9, 2.4, .08, 65e-9, 38e-12, .34, breakdown_V=200.)

    def test_depletion_charge_derivative_across_forward_continuation(self):
        v = np.array([-100., -25., -1., 0., .49, .5, .51, 1., 2.])
        dv = 1e-5
        derivative = (self.model.depletion_charge(v + dv) - self.model.depletion_charge(v - dv)) / (2. * dv)
        np.testing.assert_allclose(derivative, self.model.depletion_capacitance(v), rtol=2e-7, atol=0.)
        self.assertEqual(self.model.depletion_charge(0.), 0.)

    def test_series_fixture_separates_reverse_storage_and_depletion(self):
        drive = [(0., 1.3), (200e-9, 1.3), (220e-9, -7.), (800e-9, -7.)]
        full = series_recovery(self.model, drive, 2e-6, .9, sample_s=.025e-9)
        no_storage = series_recovery(replace(self.model, transit_s=0.), drive, 2e-6, .9, sample_s=.1e-9)
        t = full['time_s']
        np.testing.assert_allclose(full['terminal_A'], full['conduction_A'] + full['storage_A'] + full['depletion_A'], atol=1e-12)
        self.assertGreater(full['terminal_A'][0], .3)
        self.assertLess(np.min(full['terminal_A']), -.15)
        self.assertLess(abs(float(np.min(no_storage['terminal_A']))), abs(float(np.min(full['terminal_A']))))
        for current, charge in (('storage_A', 'stored_C'), ('depletion_A', 'depletion_C')):
            expected = full[charge][-1] - full[charge][0]
            # The final depletion charge can nearly cancel over subsequent
            # ringing. Bound quadrature error by the actual charge excursion.
            self.assertAlmostEqual(np.trapezoid(full[current], t), expected, delta=np.ptp(full[charge]) * .003)
        self.assertFalse(np.any(no_storage['storage_A']))
        self.assertLess(np.min(full['junction_V']), -7.)

    def test_breakdown_does_not_return_an_out_of_scope_prediction(self):
        model = replace(self.model, breakdown_V=20.)
        drive = [(0., 1.3), (200e-9, 1.3), (220e-9, -7.), (800e-9, -7.)]
        with self.assertRaisesRegex(ValueError, '击穿'):
            series_recovery(model, drive, 2e-6, .9)

    def test_explicit_ibv_adds_reverse_conduction_and_native_storage(self):
        model = replace(self.model, breakdown_current_A=5e-6, breakdown_ideality=1.5)
        scale = model.avalanche_scale_V
        knee = -model.breakdown_V
        reverse = np.array([knee, knee-scale*np.log(2.), knee-scale*np.log(4.)])
        np.testing.assert_allclose(model.avalanche_current(reverse), -5e-6*np.array([1.,2.,4.]), rtol=1e-9)
        np.testing.assert_allclose(model.diffusion_capacitance(reverse),
                                   model.transit_s * -model.avalanche_current(reverse) / scale, rtol=1e-9)
        self.assertIsNone(model.unsupported_breakdown_V)
        model.check_solution(reverse)

    def test_supported_avalanche_does_not_clip_the_series_voltage_at_bv(self):
        model = replace(self.model, breakdown_V=20., breakdown_current_A=5e-6)
        drive = [(0., 1.3), (200e-9, 1.3), (220e-9, -7.), (800e-9, -7.)]
        result = series_recovery(model, drive, 2e-6, .9, sample_s=.1e-9)
        self.assertLess(float(np.min(result['junction_V'])), -model.breakdown_V)
        self.assertLess(float(np.min(result['avalanche_A'])), -model.breakdown_current_A)
        np.testing.assert_allclose(result['terminal_A'],
                                   result['conduction_A']+result['storage_A']+result['depletion_A'], atol=1e-13)

    def test_storage_derivative_includes_recombination_and_high_injection(self):
        model = replace(self.model, recombination_A=1e-8, recombination_ideality=2.,
                        high_injection_A=.2)
        v = np.array([-.06, -.006, .006, .13, .65, .95])
        h = 1e-6
        derivative = (model.stored_charge(v+h)-model.stored_charge(v-h))/(2*h)
        np.testing.assert_allclose(derivative,model.diffusion_capacitance(v),rtol=2e-8,atol=0)
        self.assertLess(model.conduction(.95),self.model.conduction(.95))
        base = replace(self.model,recombination_A=0.)
        high = replace(base,high_injection_A=.2)
        v_at_knee = high.thermal_scale_V*np.log1p(high.high_injection_A/high.saturation_A)
        self.assertAlmostEqual(high.conduction(v_at_knee),.2/np.sqrt(2.))

if __name__ == '__main__':
    unittest.main(verbosity=2)
