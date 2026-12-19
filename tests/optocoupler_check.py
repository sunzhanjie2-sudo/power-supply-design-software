"""Optocoupler bias, differential gain and independent two-endpoint verification."""
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from variants_check import example
from design_api import (optocoupler_point, read_optocoupler_curve, design_compensation,
                        compensation_project)
from design_engine.service import _parameters
from design_engine.variants import _bundle
from compensation_report import compensation_snapshot
from comp_design import controller_updates
from design_trials import compensation_trial
from loop_acceptance import phase_margin_for_acceptance
from optocoupler import check_bias, settings


class OpticalPoint(unittest.TestCase):
    cfg = dict(model='VO617A')

    def test_reference_and_small_signal_derivative(self):
        anchor = optocoupler_point(self.cfg, 1., 1000.)
        self.assertAlmostEqual(anchor['if_A'], .005, places=12)
        self.assertAlmostEqual(anchor['ctr_dc'], 1.)
        for temp in (-55, 0, 25, 48, 75, 100):
            def at(v):
                return optocoupler_point(dict(self.cfg, temp_C=temp, cold_C=-55, hot_C=100,
                                              pullup_V=v), 1.15, 10000.)
            a, b, c = at(9.9999), at(10.), at(10.0001)
            numeric = (c['ic_A']-a['ic_A'])/(c['if_A']-a['if_A'])
            self.assertAlmostEqual(numeric, b['ctr_ac'], places=7)
            self.assertAlmostEqual(b['ctr_dc']*b['if_A'], .0005)
            self.assertGreater(b['ctr_ac'], b['ctr_dc'])

    def test_linear_custom_table_and_rejections(self):
        csv = ('temp_C,if_mA,ctr_ratio,vf_V\n'
               '0,0.1,1,1.1\n0,1,1,1.2\n0,5,1,1.3\n'
               '50,0.1,0.5,1.0\n50,1,0.5,1.1\n50,5,0.5,1.2\n')
        rows = read_optocoupler_curve(StringIO(csv))
        self.assertEqual(rows[0][1], .0001)
        cfg = dict(model='table', rows=rows, source='synthetic', vce_V=4., hot_C=50.)
        point = optocoupler_point(cfg, 1.6, 5000.)
        self.assertAlmostEqual(point['if_A'], .001)
        self.assertAlmostEqual(point['vf_V'], 1.15)
        for k in ('ctr_dc', 'ctr_ac'):
            self.assertAlmostEqual(point[k], 1.2)
        for change in (dict(source=''), dict(rows=rows+[rows[0]]), dict(hot_C=55.),
                       dict(temp_C=float('nan')), dict(rows=rows[1:]), dict(vce_V=11)):
            with self.assertRaises(ValueError):
                settings(dict(cfg, **change))
        for rp in (10., 1e8):
            with self.assertRaises(ValueError):
                optocoupler_point(cfg, 1., rp)
        with self.assertRaises(ValueError):
            settings(dict(self.cfg, vce_V=3.))

    def test_kcl_and_headroom(self):
        b = optocoupler_point(self.cfg, 1., 1e4)
        fast = check_bias(self.cfg, b, 'tl431f', 30., 910)
        independent = check_bias(self.cfg, b, 'tl431nf', 60., 910)
        self.assertAlmostEqual(fast['ika_A'], b['if_A']+b['vf_V']/1000.)
        self.assertAlmostEqual(fast['vka_V']-independent['vka_V'], 18.)
        self.assertAlmostEqual(independent['vka_V']+b['vf_V']+910*fast['ika_A'], 12.)
        self.assertFalse(fast['issues'] or independent['issues'])
        for change in (dict(r_bias_ohm=0), dict(vka_max_V=26), dict(ika_max_A=.0015),
                       dict(if_max_A=.0005)):
            self.assertTrue(check_bias(dict(self.cfg, **change), b, 'tl431f', 30., 910)['issues'])


class OpticalLoop(unittest.TestCase):
    def test_corner_recalculation_and_diagnostics(self):
        source = example()
        targets = json.loads((ROOT/'docs/AI_POWER_DESIGN/optocoupler-targets.example.json').read_bytes())
        r = design_compensation(source, targets)
        self.assertEqual(r['status'], 'selected', r.get('message'))
        spec = compensation_project(source, r)
        self.assertEqual(source, example())
        p = _parameters(spec)
        op = _bundle(p)['cases'][0]['result']['op']
        comp = spec['__comp']
        self.assertEqual(comp['vars']['CTR']['v'], 1.)
        self.assertEqual(comp['opto'], r['opto'])
        fixed = deepcopy(comp)
        del fixed['opto']
        old_kp = controller_updates(compensation_snapshot(p, op, fixed)['realized'])['KP']
        self.assertAlmostEqual(p['KP']/old_kp, r['selection']['cases'][0]['opto']['ctr_ac'])
        diag = compensation_trial(p, comp, 80, preferred=True)
        for gain, ref in zip(diag['ctr_ac'], (1., .8)):
            self.assertAlmostEqual(gain, optocoupler_point(comp['opto'], ref, 10000.)['ctr_ac'])
        corners = r['selection']['corners']
        self.assertEqual(corners['count'], 99)
        self.assertEqual(corners['failed_endpoints'], 0)
        self.assertEqual({t['temp_C'] for t in corners['trials']}, {0, 25, 75})
        for trial in corners['trials'][::14]:
            state = deepcopy(comp)
            state['opto']['temp_C'] = trial['temp_C']
            for name, offset in trial['offset_pct'].items():
                if name == 'R_bias':
                    state['opto']['r_bias_ohm'] *= 1+offset/100
                else:
                    state['vars'][name]['v'] *= 1+offset/100
            net = compensation_snapshot(p, op, state)
            updates = controller_updates(net['realized'])
            updates.pop('controller_type')
            fresh = _bundle(dict(p, **updates))
            for endpoint, actual in zip(trial['cases'], fresh['cases']):
                self.assertAlmostEqual(endpoint['opto']['ika_A'], net['opto']['ika_A'])
                loop = actual['result']['loop']
                self.assertAlmostEqual(endpoint['fc_Hz'], loop['fc'], places=6)
                self.assertAlmostEqual(endpoint['min_pm_deg'], phase_margin_for_acceptance(loop))

    def test_insufficient_bias_blocks_writeback(self):
        r = design_compensation(example(), dict(opto=dict(model='VO617A', r_bias_ohm=0,
                                                          ika_min_A=.004), r_pct=0, c_pct=0))
        self.assertEqual(r['status'], 'review')
        self.assertFalse(r['ok'])
        self.assertTrue(any('阴极电流' in issue for c in r['selection']['cases'] for issue in c['issues']))
        with self.assertRaises(ValueError):
            compensation_project(example(), r)


if __name__ == '__main__':
    unittest.main()
