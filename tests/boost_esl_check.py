"""Boost source deck and independent peak calculation use one explicit RLC boundary."""

import json
from pathlib import Path
import unittest

import numpy as np

from boost_esl import CAP_PARALLEL_RATIO, solve
from design_engine.service import calculate
from spice_export import project_files


_EXAMPLE = Path(__file__).resolve().parents[1]/'examples/24W_BOOST_PCM_LM5022.json'


class BoostESLCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = json.loads(_EXAMPLE.read_text(encoding='utf-8'))
        config['spice_config'].update(include_cap_esl=1.,niso_edge_model=0.)
        cls.bundle = calculate(config,analysis='endpoints',include_loop=False,
                               include_cross_regulation=False,include_efficiency=False).runtime_bundle()

    def test_export_uses_explicit_parallel_capacitance_and_probe_resolution(self):
        files = project_files(self.bundle['base_spec'],bundle=self.bundle)
        manifest = json.loads(files['manifest.json'])
        self.assertTrue(manifest['boost_esl'])
        self.assertIn(b'Cpar={if(ESL>0,1e-06*C,0)}',files['GenericFlybackPWM.lib'])
        self.assertIn(b'plotwinsize=0',files['analysis.inc'])
        self.assertIn(b'V=V(cap1,sgnd) tripdv=',files['analysis.inc'])

    def test_independent_peak_is_not_the_low_band_ripple_and_closes_period(self):
        case = self.bundle['cases'][0]
        model = solve(case['p'],case['result']['op'])
        for many in (model['t'],model['vout'],model['i_d'],model['v_sw']):
            self.assertTrue(np.isfinite(many).all())
        self.assertLess(model['closure'],3e-5)
        self.assertAlmostEqual(model['mean_V'],24.,places=4)
        self.assertAlmostEqual(model['parallel_capacitance_F'],230e-12,delta=1e-16)
        self.assertAlmostEqual(model['ripple_pp'],np.ptp(model['vout']),places=6)
        self.assertGreater(model['ripple_pp'],case['result']['wf']['ripple_pp'])
        self.assertAlmostEqual(model['capacitor_rms_A'][0],1.32,delta=.3)
        self.assertGreater(CAP_PARALLEL_RATIO,0.)


if __name__ == '__main__':
    unittest.main()
