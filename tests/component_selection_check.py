"""End-to-end selection, electrical checks, immutable baseline and stale plans."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from variants_check import ROOT, example
from calculation_scheduler import CalculationCancelled
from design_api import select_components, selected_project
from design_engine.contracts import content_hash


class ComponentSelection(unittest.TestCase):
    def test_discovery_locks_measured_curves(self):
        spec = example('24W_BUCK_CAP_IMPEDANCE')
        view = select_components(spec)
        self.assertEqual(view['status'], 'catalog')
        self.assertTrue(view['slots']['C_O1']['locked'])
        attempt = select_components(spec, {'capacitors': {'C_O1': ['EEUFR1H471']}})
        self.assertEqual(attempt['status'], 'invalid')

    def test_bad_plan_and_cancellation(self):
        spec = example()
        for plan in ({}, {'objective': 'eta'}, {'capacitors': {'C_O1A': ['unknown']}},
                     {'parameters': {'Rs_on': [True]}}, {'parameters': {'Rs_on': [1, 1]}},
                     {'parameters': {'Rs_on': list(range(1, 34))}},
                     {'parameters': {'Rs_on': [4.7], 'Rs_off': [float('nan')]}}):
            self.assertEqual(select_components(spec, plan)['status'], 'invalid', plan)
        with self.assertRaises(CalculationCancelled):
            select_components(spec, {'parameters': {'Rs_off': [12]}}, cancelled=lambda: True)

    def test_rank_then_reconstruct_and_reject_stale_input(self):
        spec = example()
        old = deepcopy(spec)
        progress = []
        part = 'HHXF500ARA221MJH0G'
        plan = {'capacitors': {'C_O1A': ['EEUFR1E101', part]},
                'parameters': {'Rs_on': [4.7, 6.8]}}
        result = select_components(spec, plan, progress=lambda i, n: progress.append((i, n)))
        self.assertEqual(progress, [(i, 5) for i in range(1, 6)])
        self.assertEqual(result['status'], 'selected')
        self.assertEqual(result['ranking'], ['P04', 'P03', 'base'])
        base, bad, _, tie, best = result['results']
        self.assertTrue(any(p['id']=='bom_C_O1A_voltage' and p['value']>p['limit']
                            for p in bad['pending']))
        self.assertFalse(bad['eligible'])
        self.assertEqual(best['worst'], tie['worst'])
        self.assertEqual(best['change_count'], 1)
        self.assertLess(best['worst'], base['worst'])
        self.assertEqual(best['cross']['successful_cases'], 16)
        self.assertTrue(all(c['stable'] for c in best['endpoints']))
        project = selected_project(spec, result)
        self.assertEqual(content_hash(project), best['project_id'])
        self.assertEqual(project['Rs_on'], spec['Rs_on'])
        self.assertEqual(project['__real_parts']['selections']['C_O1A']['key'], part)
        self.assertEqual(project['component_management']['items']['C_O1A']['voltage_V'], 50)
        self.assertEqual(project['outputs'][0]['output_capacitors'][0],
                         select_components(spec)['parts'][part]['calculation'])
        self.assertEqual(spec, old)
        with self.assertRaises(ValueError):
            selected_project(project, result)
        best['edits']['parameters']['Rs_on'] = 10
        with self.assertRaises(ValueError):
            selected_project(spec, result)

    def test_retain_current_when_candidate_exceeds_voltage(self):
        spec = example()
        r = select_components(spec, {'capacitors': {'C_O1A': ['EEUFR1E101']}})
        self.assertEqual((r['status'], r['winner']), ('keep', 'base'))
        with self.assertRaises(ValueError):
            selected_project(spec, r)
        changed = deepcopy(spec)
        changed['component_management']['items']['C_O1A']['voltage_V'] = 10
        r = select_components(changed, {'capacitors': {'C_O1A': ['EEUFR1E101']}})
        self.assertEqual((r['status'], r['winner'], r['ranking']), ('review', None, []))

    def test_cli_never_overwrites_existing_project(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'project.json'
            path.write_bytes(json.dumps(example()).encode())
            old = path.read_bytes()
            p = subprocess.run([sys.executable, '-X', 'utf8', 'cli.py', 'select',
                                '--spec', str(path), '--out', str(path)], cwd=ROOT, capture_output=True)
            self.assertEqual(p.returncode, 2)
            self.assertEqual(json.loads(p.stdout)['error'], 'io_error')
            self.assertEqual(path.read_bytes(), old)


if __name__ == '__main__':
    unittest.main()
