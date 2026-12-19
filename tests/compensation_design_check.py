"""Independent endpoint and corner checks for standard-part compensation selection."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from variants_check import example
from calculation_scheduler import CalculationCancelled
from compensation_report import compensation_snapshot
from comp_design import controller_updates
from design_api import design_compensation, compensation_project
from design_engine import compensation as solver
from design_engine.service import _parameters
from design_engine.variants import _bundle
from loop_acceptance import phase_margin_for_acceptance
from example_catalog import example_feedback_defaults


class RCCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = example()
        cls.targets = json.loads((ROOT/'docs/AI_POWER_DESIGN/compensation-targets.example.json').read_bytes())
        cls.result = design_compensation(deepcopy(cls.spec), cls.targets)
        cls.project = compensation_project(cls.spec, cls.result)

    def compare_cases(self, expected, actual):
        self.assertEqual(len(actual['cases']), 2)
        self.assertEqual(len(expected), 2)
        for row, endpoint in zip(expected, actual['cases']):
            self.assertFalse(endpoint['error'] or endpoint['loop_error'])
            self.assertEqual(endpoint['id'], row['endpoint'])
            res = endpoint['result']
            self.assertEqual(row['min_pm_deg'], phase_margin_for_acceptance(res['loop']))
            self.assertEqual(row['fc_Hz'], res['loop']['fc'])
            metric = res['acceptance_ports']['values']['out1_transient']
            self.assertTrue(metric['complete'])
            self.assertEqual(row['transient_V'], metric['value'])

    def test_standard_values_and_fresh_solve(self):
        r = self.result
        self.assertEqual(r, json.loads(json.dumps(r, allow_nan=False)))
        self.assertEqual(r['status'], 'selected')
        self.assertEqual(self.spec, example())
        self.assertEqual(self.project['__comp']['dir'], 'rev')
        self.assertEqual(self.project['__comp']['vars']['CTR'], dict(v=1., u=''))
        best = r['selection']
        self.assertEqual(best['tuned'], ['R_LED', 'C1', 'C2'])
        self.assertEqual(best['parts']['R_LED'], 1200.)
        self.assertAlmostEqual(best['parts']['C1']*1e9, 8.2)
        self.assertAlmostEqual(best['parts']['C2']*1e12, 330.)
        self.assertEqual(best['parts']['R1'], 51000.)
        self.assertEqual(best['parts']['Rpullup'], 10000.)
        self.assertEqual(best['parts']['CTR'], 1.)
        self.assertEqual(self.project['outputs'], self.spec['outputs'])
        self.compare_cases(r['baseline'], _bundle(_parameters(self.spec)))
        p = _parameters(self.project)
        bundle = _bundle(p)
        self.compare_cases(best['cases'], bundle)
        for c in bundle['cases']:
            network = compensation_snapshot(p, c['result']['op'], self.project['__comp'])
            self.assertTrue(network['buildable'])
            for k, v in controller_updates(network['realized']).items():
                if k != 'controller_type':
                    self.assertEqual(p[k], v)

    def test_all_eight_corners_match_full_recalculation(self):
        c = self.result['selection']['corners']
        self.assertEqual(c['count'], 8)
        self.assertEqual(c['failed_endpoints'], 0)
        self.assertEqual(c['off_target_endpoints'], 0)
        self.assertEqual(len({tuple(t['offset_pct'].items()) for t in c['trials']}), 8)
        p = _parameters(self.project)
        op = _bundle(p)['cases'][0]['result']['op']
        for trial in c['trials']:
            state = deepcopy(self.project['__comp'])
            for name, percent in trial['offset_pct'].items():
                self.assertEqual(abs(percent), 1 if name=='R_LED' else 10)
                part = state['vars'][name]
                mult = dict(k=1e3, n=1e-9, p=1e-12)[part['u']]
                part['v'] = (part['v']*mult)*(1+percent/100)/mult
            updates = controller_updates(compensation_snapshot(p, op, state)['realized'])
            updates.pop('controller_type')
            self.compare_cases(trial['cases'], _bundle(dict(p, **updates)))
        self.assertAlmostEqual(c['extremes']['min_pm_deg']['value'], 83.1414, places=3)
        self.assertAlmostEqual(c['extremes']['max_transient_V']['value'], .113622, places=6)

    def test_type_three_and_nonfast_network(self):
        buck = example('24W_BUCK_VM_TPS40200')
        r = design_compensation(buck)
        self.assertEqual(r['controller_type'], 'type3')
        self.assertEqual(r['network_source'], 'opamp-default')
        self.assertEqual(r['selection']['corners']['count'], 32)
        project = compensation_project(buck, r)
        self.assertEqual(project['__comp']['vars']['Vref']['v'], 2.5)
        self.compare_cases(r['selection']['cases'], _bundle(_parameters(project)))
        qr = example_feedback_defaults(example('90W_QR_L6565_252_442V_REFERENCE'))
        r = design_compensation(qr)
        self.assertEqual(r['network'], 'tl431nf')
        self.assertNotIn('R_LED', r['selection']['tuned'])
        self.compare_cases(r['selection']['cases'], _bundle(_parameters(compensation_project(qr, r))))

    def test_gain_corners_and_reverse_locked_parts(self):
        r = design_compensation(self.project, dict(gain_pct=5))
        self.assertNotIn('R_LED', r['selection']['tuned'])
        self.assertEqual(r['selection']['parts']['R_LED'], 1200.)
        self.assertEqual(r['selection']['corners']['varied_pct'], dict(CTR=5, C1=10, C2=10))
        gm = dict(topo='gm3', dir='fwd', vars={'gm': dict(v=2, u='m'), 'R2': dict(v=10, u='k'),
                                                 'R1u': dict(v=40, u='k')})
        r = design_compensation(dict(example('24W_BUCK_PCM_LTC3864'), __comp=gm),
                                dict(gain_pct=2, r_pct=0, c_pct=0))
        self.assertEqual(r['selection']['corners']['varied_pct'], dict(gm=2))
        self.assertEqual(r['selection']['parts']['R1'], 40000.)
        self.assertEqual(r['selection']['parts']['R2'], 10000.)

    def test_invalid_unsupported_cancel_and_stale(self):
        for name in ('300W_LLC_HALF_HHC', '96W_BUCK_COT_4PH', 'MP6005_PSR_FLYBACK'):
            self.assertEqual(design_compensation(example(name))['status'], 'unsupported')
        for bad in [[], {'r_pct':100}, {'fc_Hz':0}, {'PM':55}, {'pm_deg':True}, {'c_pct':float('nan')}]:
            self.assertFalse(design_compensation(self.spec, bad)['ok'])
        self.assertEqual(solver._targets(_parameters(self.spec), 1, dict(transient_V=10))['transient_V'], 3.)
        stages = []
        with self.assertRaises(CalculationCancelled):
            design_compensation(self.spec, cancelled=lambda: len(stages)>1,
                                progress=lambda *v: stages.append(v))
        with self.assertRaises(ValueError):
            compensation_project(dict(self.spec, KP=1.), self.result)
        edited = deepcopy(self.result)
        edited['updates']['KP'] *= 2
        with self.assertRaises(ValueError):
            compensation_project(self.spec, edited)

    def test_failed_nominal_and_corner_are_not_writable(self):
        r = design_compensation(self.spec, dict(transient_V=.001))
        self.assertEqual(r['status'], 'review')
        self.assertIsNone(r['updates'])
        self.assertTrue(r['selection']['corners']['failed_endpoints'])
        with self.assertRaises(ValueError):
            compensation_project(self.spec, r)
        r = design_compensation(example('24W_BOOST_PCM_LM5022'))
        self.assertEqual(r['status'], 'review')
        self.assertTrue(r['selection']['cases'][1]['target_misses'])
        self.assertIsNone(r['updates'])

    def test_pm_cutoff_and_missing_evidence(self):
        p = _parameters(self.spec)
        b = _bundle(p)
        b['cases'][0]['result']['loop']['min_pm'] = 45.
        b['cases'][1]['result']['loop']['load_step']['available'] = False
        first, second = solver._measure(b, 1, self.result['targets'])
        self.assertTrue(first['issues'])
        self.assertTrue(second['issues'])
        self.assertIsNone(second['transient_V'])

    def test_incremental_disagreement_blocks_write(self):
        def different(p, reference=None):
            b = _bundle(p, reference)
            if reference:
                b['cases'][0]['result']['loop']['fc'] *= 1.0001
            return b
        with patch.object(solver, '_bundle', side_effect=different):
            r = design_compensation(self.spec, dict(r_pct=0, c_pct=0))
        self.assertFalse(r['ok'])
        self.assertIn('独立重算', r['message'])

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'MCP is optional')
    def test_mcp(self):
        import mcp_server
        value = mcp_server.design_compensation(json.dumps(self.spec), json.dumps(self.targets))
        self.assertEqual(json.loads(value), self.result)
        self.assertEqual(json.loads(mcp_server.design_compensation('bad'))['error'], 'invalid_json')

    def test_cli_no_overwrite(self):
        with TemporaryDirectory() as folder:
            original, result, candidate = [Path(folder)/n for n in ('input.json', 'out.json', 'candidate.json')]
            original.write_text(json.dumps(self.spec), encoding='utf-8')
            cmd = [sys.executable, str(ROOT/'cli.py'), 'compensate', '--spec', str(original),
                   '--targets', str(ROOT/'docs/AI_POWER_DESIGN/compensation-targets.example.json'),
                   '--out', str(result), '--candidate']
            self.assertEqual(subprocess.run(cmd+[str(original)], capture_output=True).returncode, 2)
            self.assertEqual(json.loads(original.read_bytes()), self.spec)
            self.assertFalse(result.exists())
            run = subprocess.run(cmd+[str(candidate)], capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(result.read_bytes()), self.result)
            self.assertEqual(json.loads(candidate.read_bytes()), self.project)


if __name__ == '__main__':
    unittest.main(verbosity=2)
