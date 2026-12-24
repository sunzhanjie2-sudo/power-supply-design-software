"""Offline supplier library regressions. All cards and records live in a temporary folder."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from component_management import evaluate_components
from example_models import select
from tools.qualify_qr_startup import menu_spec
import vendor_library as bank
from vendor_spice_models import normalize_models
from vendor_validation import _stages, stage_mapping, validate

CARD = b'.SUBCKT FIXTURE D G S\nRD D S 1k\n.ENDS FIXTURE\n'
BUCK = '24W_BUCK_VM_TPS40200.json'


class SupplierChecks(unittest.TestCase):
    def setUp(self):
        clean = tempfile.TemporaryDirectory()
        self.addCleanup(clean.cleanup)
        self.root = Path(clean.name)
        isolate = patch.object(bank,'directory',return_value=self.root)
        isolate.start()
        self.addCleanup(isolate.stop)
        self.p = menu_spec(BUCK)
        self.name = self.p['component_management']['items']['Q1']['model']
        self.pins = ['D','G','S']

    def install(self):
        bank.install(self.name,CARD,'FIXTURE',self.pins,confirmed=True)
        return bank.selected_models(bank.positions(self.p))

    def test_no_inference_from_part_or_unapproved_bytes(self):
        self.assertFalse(bank.selected_models(bank.positions(self.p)))
        with self.assertRaises(ValueError):
            bank.install(self.name,CARD,'FIXTURE',self.pins)
        self.install()
        self.assertFalse(bank.proof(self.p))
        self.assertEqual(self.level(),2)
        bad = copy.deepcopy(self.p)
        bad['component_management']['items']['Q1']['manufacturer'] = 'OTHER'
        self.assertFalse(bank.positions(bad)['Q1']['ready'])
        with self.assertRaises(ValueError):
            bank.install(self.name,CARD,'FIXTURE',['S','G','G'],confirmed=True)

    def test_archive_and_card_polarity(self):
        name = 'STPS5H100B-TR'
        card = b'.model DFIX D (IS=1p RS=1m CJO=30p)\n'
        path = self.root/'bundle.zip'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('../card.lib',card)
            z.writestr('other.lib',CARD)
            z.writestr('bad.lib',b'.include unknown.lib\n'+card)
        choices = list(bank.candidates(name,path))
        self.assertEqual([x[1] for x in choices],['DFIX'])
        self.assertEqual(list(self.root.iterdir()),[path])
        with self.assertRaises(ValueError):
            bank.install(name,card,'DFIX',['K','A'],confirmed=True)
        bank.install(name,card,'DFIX',['A','K'],confirmed=True)
        self.assertTrue(bank.available(bank.catalog()[name]))

    def level(self):
        return next(x['credibility']['level'] for x in evaluate_components(self.p)['rows'] if x['ref']=='Q1')

    def fixture(self):
        models = self.install()
        fp = bank.configuration(self.p)
        manifest = dict(schema=bank.BENCH,temperature_C=27,binding=bank.signature(models),
                        fingerprint=fp,cases=[])
        for side,v in enumerate((18,30)):
            entry = dict(models['Q1'],nominal_simulation_temperature_C=27,library_sha256=bank._hash(CARD))
            manifest['cases'].append(dict(voltage=v,solver='LTspice fixture',completed=True,
                scope='unit test',deck=str(side)*64,raw='2'*64,log='3'*64,end_s=1e-4,step_s=1e-8,
                probes={'Q1':{'XQ1':{'probe':'i(xv_xq1:vprobe)'}}},models={'Q1':entry},
                devices={'Q1':{'XQ1':dict(swing_V=20.,peak_A=1.,max_V=25.,gate_V=10.,
                                         peak_at_s=3e-6,later_max_V=21.)}}))
        path = bank.proof_path(fp,models)
        manifest['record_sha256'] = bank.record_digest(manifest)
        bank._write(path,manifest)
        return path, manifest

    def test_identity_recheck_and_grade(self):
        # The original bank-only case has no active lookup table for Q1.
        self.p = select(self.p,'fixed')
        path, record = self.fixture()
        self.assertEqual(self.level(),4)
        self.assertTrue(bank.proof(dict(self.p,input_voltage_case='max')))
        self.assertFalse(bank.proof(dict(self.p,L=self.p['L']*2)))
        self.assertFalse(bank.proof(dict(self.p,parasitic_config={'vendor_models':{'Q1':{}}})))
        self.p['component_management']['items']['Q1']['voltage_V'] = 20.
        self.assertIn('Q1',bank.voltage_reviews(self.p,bank.proof(self.p)))
        self.assertEqual(self.level(),4)
        bank.model_path(bank.catalog()[self.name]).write_bytes(CARD+b'* changed')
        self.assertFalse(bank.proof(self.p))
        self.assertEqual(self.level(),2)

    def test_independent_validation_requires_the_same_two_endpoint_record(self):
        from model_grade_editor import proposal
        self.p = select(self.p,'fixed')
        path, record = self.fixture()
        values = dict(model=self.name, validation='LAB-B', metric='Vds at 30 V',
                      error_pct='1.5', limit_pct='2')
        self.p['component_management']['items']['Q1']['voltage_V'] = 20.
        config, grade = proposal(self.p, 'Q1', 'bank', 5, values)
        self.assertEqual(grade['level'], 5)
        self.assertIn('高于降额参考', grade['reason'])
        self.assertIn(record['record_sha256'], grade['evidence']['record'])
        self.assertEqual(self.level(), 4)  # Preview does not edit the user's project.
        self.p['component_management'] = config
        self.assertEqual(self.level(), 5)
        _, high = proposal(self.p, 'Q1', 'bank', 5, dict(values, error_pct='3'))
        self.assertEqual(high['level'], 4)
        with self.assertRaises(ValueError):
            proposal(self.p, 'Q1', 'bank', 5, dict(values, limit_pct='0'))
        with self.assertRaises(ValueError):
            proposal(self.p, 'Q1', 'bank', 5, dict(values, metric=''))
        record['cases'][0]['raw'] = 'f' * 64
        record['record_sha256'] = bank.record_digest(record)
        bank._write(path, record)
        self.assertTrue(bank.proof(self.p))
        self.assertLess(self.level(), 4)
        path.unlink()
        self.assertLess(self.level(), 4)
        with self.assertRaises(ValueError):
            proposal(self.p, 'Q1', 'bank', 5, values)

    def test_independent_bank_proof_does_not_raise_active_table_grade(self):
        for mode in ('curve','multi'):
            with self.subTest(mode=mode):
                self.p = select(self.p,mode)
                self.fixture()
                self.assertTrue(bank.proof(self.p))
                self.assertEqual(self.level(),2)

    def test_llc_asc_and_batch_split_keeps_one_vendor_bridge(self):
        from input_voltage_range import calculate_input_endpoints
        from llc_spice_comparison import export_files
        from vendor_validation import deck
        self.p = menu_spec('300W_LLC_HALF_HHC.json')
        self.name = self.p['component_management']['items']['Q1']['model']
        self.install()
        bundle = calculate_input_endpoints(self.p, include_loop=False,include_cross_regulation=False)
        generic = export_files(self.p,bundle)
        for case in bundle['cases']:
            files, checks = deck(self.p,case,generic,bank.positions(self.p))
            stage = files['llc_stage.inc'].decode('ascii')
            self.assertNotIn('llc_power.inc',files)
            self.assertNotIn(b'llc_power.inc',files['Flyback.cir'])
            self.assertEqual(files['Flyback.cir'].count(b'.tran '),1)
            self.assertEqual(stage.count('\nXV_SH1 '),1)
            self.assertNotIn('\nSH1 ',stage)
            self.assertNotIn('\nCOSSH1 ',stage)
            self.assertIn('SH1',checks['probes']['Q1'])
            self.assertIn(case['id']+'/llc_power.inc',generic)

    def test_incomplete_or_invalid_records_do_not_apply(self):
        path, record = self.fixture()
        bank._write(path,dict(record,record_sha256='0'*64))
        self.assertFalse(bank.proof(self.p))
        for mutate in [lambda s:s['cases'].pop(),
                       lambda s:s['cases'][1].update(completed=False),
                       lambda s:s['cases'][1]['devices']['Q1']['XQ1'].update(gate_V=0.1),
                       lambda s:s['cases'][0]['models']['Q1'].update(pins=['S','G','D']),
                       lambda s:s['cases'][0]['models']['Q1'].update(library_sha256='f'*64),
                       lambda s:s['cases'][0].update(probes={}),
                       lambda s:s['cases'][0].update(devices=None)]:
            invalid = copy.deepcopy(record)
            mutate(invalid)
            invalid['record_sha256'] = bank.record_digest(invalid)
            bank._write(path,invalid)
            self.assertFalse(bank.proof(self.p))
        path.write_text('{',encoding='utf8')
        self.assertFalse(bank.proof(self.p))

    def test_current_sign_and_phase_expansion(self):
        self.assertFalse(bank._valid_metrics(dict(swing_V=40,peak_A=.01,max_V=10,forward_A=-.001),False))
        p = menu_spec('96W_BUCK_COT_4PH.json')
        mapping = stage_mapping(p,['Q1','Q2'],llc=False,cot=True)
        self.assertEqual({f'SH{i}':'Q1' for i in range(1,5)}|{f'SL{i}':'Q2' for i in range(1,5)},mapping)
        self.assertEqual(stage_mapping({},['Q4','D2'],llc=True,cot=False),{'SL2':'Q4','DR2':'D2'})
        models = {'Q1':dict(wrapper='BANK_VENDOR_Q1')}
        matches = {'Q1':{'part':{'kind':'nmos'}}}
        with self.assertRaisesRegex(ValueError,'沟道'):
            _stages(self.p,'XQ1 sw gate bus GNISO_PMOS','',models,matches,llc=False,cot=False)
        with self.assertRaises(ValueError):
            normalize_models({'Q2':self.install()['Q1']})

    def test_cancel_and_failure_leave_no_result(self):
        from calculation_scheduler import CalculationCancelled
        self.install()
        with self.assertRaises(CalculationCancelled):
            validate(self.p,self.root,executable='fixture',cancelled=lambda: True)
        with patch('spice_runtime._run',side_effect=ValueError('fixture failure')):
            with self.assertRaisesRegex(ValueError,'fixture failure'):
                validate(self.p,self.root,executable='fixture')
        self.assertFalse(list(self.root.rglob('result.json')))
        self.assertFalse(bank.proof(self.p))


class PackagePaths(unittest.TestCase):
    def test_shared_checkout_and_standalone(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root/'vendor_library.py').touch()
            for name in ('PowerDesignDesktop','PowerDesignWeb'):
                base = root/'releases'/'Windows-x64'/'version'/name
                with patch.object(sys,'frozen',True,create=True),patch.object(sys,'executable',str(base/'test.exe')):
                    self.assertEqual(bank.directory(),root/'user_data'/'vendor_models')
                    standalone = base/'user_data'/'vendor_models'
                    standalone.mkdir(parents=True)
                    self.assertEqual(bank.directory(),standalone)


if __name__=='__main__':
    unittest.main()
