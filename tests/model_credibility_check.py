"""Evidence registration, portability, conservative downgrade and report display."""
import copy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from component_management import evaluate_components, normalize_management
from component_report import component_reference_tables
from design_engine.specification import load_spec
from engineering_acceptance import input_fingerprint, report_snapshot
from model_credibility import bind, check_vendor_file, normalize_evidence, _grade
from web_app.metadata import read_example
from example_models import select


def grade(p, ref='Q1'):
    return next(row['credibility'] for row in evaluate_components(p)['rows'] if row['ref'] == ref)


class EvidenceTests(unittest.TestCase):
    def test_file_check_is_explicit_and_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.lib'
            path.write_bytes(b'.model DTEST D (IS=1n RS=0.03 CJO=20p)\n')
            entry = dict(part_number='DTEST', manufacturer='test', pins=['A','K'],
                         subcircuit='DTEST', source_url='https://example.org/test.lib',
                         path=str(path), sha256=sha256(path.read_bytes()).hexdigest())
            models = {'D_O2':entry, 'Q1':{'path':'do-not-open'}}
            item = dict(model='DTEST')
            p = dict(topology='QR-FLYBACK', outputs=[{},{}],
                     component_management=dict(items=dict(D_O2=item)),
                     parasitic_config=dict(vendor_models=models))
            record = check_vendor_file(p,'D_O2')
            self.assertIn(entry['sha256'],record['record'])
            self.assertEqual(record['source'],entry['source_url'])
            self.assertNotIn('model_evidence',item)
            item['model'] = 'DOTHER'
            with self.assertRaises(ValueError):
                check_vendor_file(p,'D_O2')
            item['model'] = 'DTEST'
            path.write_bytes(path.read_bytes().replace(b'20p',b'30p'))
            with self.assertRaises(ValueError):
                check_vendor_file(p,'D_O2')

    def test_only_active_miller_parameters_are_traced(self):
        from mos_manual import normalize_events
        from tools.qualify_qr_startup import menu_spec, PUBLIC_QR
        p = load_spec(select(menu_spec(PUBLIC_QR), 'fixed'))
        p['mos_manual_events'] = normalize_events({},p)
        p['Vgp_on'] = 4.4
        self.assertEqual(grade(p)['level'],2)
        p['mos_manual_events']['max']['off']['Vgp'] += 0.1
        self.assertEqual(grade(p)['level'],1)

    def setUp(self):
        # Exercise the original manual evidence path without a user's installed
        # supplier files and two-endpoint qualifications on the test machine.
        isolated = tempfile.TemporaryDirectory()
        self.addCleanup(isolated.cleanup)
        directory = patch('vendor_library.directory',return_value=Path(isolated.name))
        directory.start()
        self.addCleanup(directory.stop)
        self.p = load_spec(select(read_example('24W_BUCK_VM_TPS40200.json'), 'fixed'))
        self.item = self.p['component_management']['items']['Q1']
        self.record = dict(kind='identified', source='DPT-A', record='fit-A',
                           scope='20–30 V 25°C', validation='DPT-B', metric='Eon 25V 1A',
                           error_pct=4., limit_pct=5.)

    def test_preset_uses_only_active_evidence(self):
        # A traceable surface replaces Rds_on for the conduction term.
        # Enabling it neither grants a vendor grade nor retains manual evidence.
        for mode in ('curve', 'multi'):
            p = load_spec(select(self.p, mode))
            self.assertEqual(grade(p)['level'], 2)
            self.assertEqual(grade(dict(p, Rds_on=2*p['Rds_on']))['level'], 2)
            p['component_management']['items']['Q1']['model_evidence'] = bind(self.p,'Q1',self.record)
            self.assertEqual(grade(p)['level'], 1)

    def test_binding_and_grade(self):
        p, item = self.p, self.item
        before = input_fingerprint(p)
        self.assertEqual(grade(p)['level'], 2)
        self.assertEqual(grade(dict(p,Rds_on=p['Rds_on']*2))['level'],1)
        self.assertEqual(grade(p,'C_O1')['level'],2)
        changed=copy.deepcopy(p)
        changed['output_capacitors'][0]['ESR'] *= 1.25
        self.assertEqual(grade(changed,'C_O1')['level'],1)
        for kind, expected in [('curve',1), ('fit',3), ('vendor',1), ('identified',5)]:
            item['model_evidence'] = bind(p,'Q1',dict(self.record,kind=kind))
            self.assertEqual(grade(p)['level'], expected)
        frozen = copy.deepcopy(p)
        self.assertEqual(input_fingerprint(p), before)
        self.assertEqual(p, frozen)
        loaded = load_spec(json.loads(json.dumps(p,ensure_ascii=False)))
        self.assertEqual(grade(loaded)['level'], 5)
        self.assertEqual(grade(dict(loaded, target_eta=.98))['level'], 5)
        self.assertEqual(grade(dict(loaded, L=loaded['L']*1.05))['level'], 1)
        self.assertIn('输入已变', grade(dict(loaded, L=loaded['L']*1.05))['reason'])
        self.assertEqual(_grade('Q2',item,[],None,input_fingerprint(p,electrical_only=True))['level'],1)
        tables = {key: rows for key, _, rows, _ in component_reference_tables(evaluate_components(p))}
        self.assertIn('DPT-B',str(tables['器件模型可信度']))
        item['model'] += '-B'
        self.assertEqual(grade(p)['level'],1)

    def test_provenance_limits_and_legacy(self):
        self.assertNotIn('eta', {r['id'] for r in report_snapshot(self.p)['rows']})
        for changes, level in [({'validation':'DPT-A'},4),({'validation':'fit-A'},4),
                               ({'error_pct':5.01},4),({'error_pct':5.},5),({'record':''},1)]:
            self.item['model_evidence'] = bind(self.p,'Q1',dict(self.record,**changes))
            self.assertEqual(grade(self.p)['level'], level)
        for value in (True, -1, float('nan'), '5%'):
            with self.assertRaises(ValueError):
                normalize_evidence(dict(self.record,error_pct=value))
        with self.assertRaises(ValueError):
            normalize_management(dict(items={'Q1':dict(reverse_test_V=2.)}))
        with self.assertRaises(ValueError):
            normalize_management(dict(items={'D_IN':dict(reverse_test_V=-1.)}))

    def test_active_curves_and_simulation_model(self):
        p, item = self.p, self.item
        fp = input_fingerprint(p,electrical_only=True)
        curves = [('Qg','test.csv','')]
        self.assertEqual(_grade('Q1',item,curves,None,fp)['level'],1)
        item['model_evidence'] = bind(p,'Q1',dict(self.record,kind='curve'))
        self.assertEqual(_grade('Q1',item,curves,None,fp)['level'],2)
        item['model_evidence'] = bind(p,'Q1',dict(self.record,kind='vendor',validation=''))
        vendor = dict(part_number=item['model'],source_url='https://example.org/m.lib',sha256='a'*64)
        self.assertEqual(_grade('Q1',item,[],vendor,fp)['level'],4)
        self.assertEqual(_grade('Q1',item,[],dict(vendor,part_number='other'),fp)['level'],1)
        caps = load_spec(read_example('24W_BUCK_CAP_IMPEDANCE.json'))
        cap = caps['component_management']['items']['C_O1']
        cap['model_evidence'] = bind(caps,'C_O1',self.record)
        self.assertEqual(grade(caps,'C_O1')['level'],1)
        self.assertIn('合成',grade(caps,'C_O1')['reason'])


if __name__ == '__main__':
    unittest.main()
