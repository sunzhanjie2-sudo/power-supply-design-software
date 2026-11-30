"""Protect the electrical time and amplitude conventions of the QR audit."""
import unittest

import numpy as np

from qr_rectifier_pairing import pair_cycle
from spice_accuracy import qr_rectifier_cycle_audit


def _witness(offset=0., scale=1.):
    time = np.linspace(0.,5.e-6,25_001)
    omega = 2.*np.pi/80.e-9
    voltage = np.where(time<3.e-6,180.-60.*np.exp(-time/4.e-6)*np.cos(omega*time),4.)
    voltage = offset+scale*voltage
    return dict(time_s=time,reverse_V=voltage,on_s=3.e-6,period_s=5.e-6,command_offset_s=-2.5e-9)


class RectifierPairing(unittest.TestCase):
    def test_shared_clock_and_distinct_rating_peak(self):
        waveform = _witness()
        sample = waveform['time_s']
        waveform['reverse_V'] += 270.*np.maximum(0.,1.-np.abs(sample-4.e-6)/1.e-9)
        pair = dict(pair_cycle(waveform,waveform,timing_resolution_s=30.e-9),ref='D_O1')
        self.assertAlmostEqual(pair['common_late_s'][0],2.25e-6)
        self.assertAlmostEqual(pair['common_late_s'][1],2.70e-6)
        self.assertAlmostEqual(pair['design']['first_ns'],42.5,delta=.3)
        self.assertAlmostEqual(pair['design']['peak_V'],274.)
        self.assertGreater(pair['design']['late_ringing_Vpp'],55.)
        rows,trends = qr_rectifier_cycle_audit(pair)
        self.assertEqual(len(rows),6)
        self.assertTrue(all(row['status']=='符合 5%' for row in rows))
        self.assertTrue(all(row['minimum_correlation']>.99999 for row in trends))

    def test_shape_independent_of_amplitude_without_overriding_limit(self):
        prediction = _witness()
        simulation = _witness(scale=1.08)
        pair = dict(pair_cycle(prediction,simulation,timing_resolution_s=30.e-9),ref='D_O1')
        rows,trends = qr_rectifier_cycle_audit(pair)
        self.assertEqual(sum(row['status']=='超出 5%' for row in rows),5)
        self.assertTrue(all(row['status']=='趋势一致' for row in trends))

    def test_reject_incompatible_width_or_coarse_native_time(self):
        independent = _witness()
        native = dict(_witness(),on_s=3.1e-6)
        with self.assertRaisesRegex(ValueError,'控制节拍'):
            pair_cycle(independent,native,timing_resolution_s=30.e-9)
        native = _witness()
        native['time_s'] = native['time_s'][::4]
        native['reverse_V'] = native['reverse_V'][::4]
        with self.assertRaisesRegex(ValueError,'0.38 ns'):
            pair_cycle(independent,native,timing_resolution_s=30.e-9)
