"""External SPICE binding checks with intentionally simple test-only devices."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from design_engine.service import calculate_parameters
from design_engine.specification import load_spec
from spice_export import project_files
from vendor_spice_models import diode_junction_parameters, inspect_subcircuits, prepare_models


class VendorSpiceModelsCheck(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Path(folder.name)/'测试器件.lib'
        self.library.write_bytes(b'* test-only\n.subckt MTEST G D\n+ S\nRds D S 12\n.ends\n'
                                 b'.SUBCKT DTEST K A\nDX A K MD\n.model MD D\n.ends\n')

    def entry(self, name='MTEST', pins=('G','D','S'), part='fixture-mos'):
        return dict(path=str(self.library),subcircuit=name,pins=list(pins),part_number=part,
                    manufacturer='Test fixture',source_url='https://example.test/model')

    def test_copy_is_byte_exact_and_one_library_is_shared_by_two_models(self):
        self.assertEqual(inspect_subcircuits(self.library), {'MTEST':3,'DTEST':2})
        models, files = prepare_models({'Q1':self.entry(), 'D_O1':self.entry('DTEST',('K','A'),'fixture-diode')},1)
        self.assertEqual(models['Q1']['file'],models['D_O1']['file'])
        data = self.library.read_bytes()
        self.assertEqual(files[models['Q1']['file']],data)
        self.assertEqual(models['Q1']['library_sha256'],sha256(data).hexdigest())
        wrapper = files['VendorSwitchDevices.lib']
        self.assertIn(b'XVENDOR G D_INTERNAL S MTEST',wrapper)
        self.assertIn(b'XVENDOR K A_INTERNAL DTEST',wrapper)
        self.assertIn(b'VPROBE D D_INTERNAL 0',wrapper)
        self.assertIn(b'VPROBE A A_INTERNAL 0',wrapper)

    def test_configuration_errors_are_not_replaced_by_a_generic_model(self):
        for ref, item, message in (
            ('Q1',self.entry('DTEST'),'端子数量'),
            ('D_O2',self.entry('DTEST',('A','K'),'fixture-diode'),'输出范围'),
            ('Q1',dict(self.entry(),sha256='0'*64),'文件内容已变化'),
            ('Q1',dict(self.entry(),path=str(self.library.parent/'moved.lib')),'无法读取'),
        ):
            with self.subTest(ref=ref,reason=message), self.assertRaisesRegex(ValueError,message):
                prepare_models({ref:item},1)
        with self.assertRaisesRegex(ValueError,'与器件 BOM 不一致'):
            prepare_models({'Q1':self.entry()},1,component_items={'Q1':{'model':'other'}})
        self.library.write_bytes(b'.include outside.lib\n.subckt DTEST A K\n.ends\n')
        with self.assertRaisesRegex(ValueError,'独立库'):
            inspect_subcircuits(self.library)

    def test_diode_model_card_uses_intrinsic_anode_cathode_order(self):
        self.library.write_bytes(b'.MODEL DI_US1D D (IS=667n\n+ TT=72n)\n')
        self.assertEqual(inspect_subcircuits(self.library),{'DI_US1D':2})
        selected = self.entry('DI_US1D',('A','K'),'fixture-diode')
        models,files = prepare_models({'D_O1':selected},1)
        self.assertEqual(models['D_O1']['source_kind'],'vendor_diode_card')
        self.assertIn(b'DVENDOR A_INTERNAL K DI_US1D',files['VendorSwitchDevices.lib'])
        with self.assertRaisesRegex(ValueError,'固定为 A、K'):
            prepare_models({'D_O1':dict(selected,pins=['K','A'])},1)

    def test_charge_metadata_reads_frozen_intrinsic_diode(self):
        data = b'.model MD D IS=500n RS=80M CJO=40p\n+ TT=70n m=.33 N=2.5 BV=150\n'
        self.library.write_bytes(data)
        selected = dict(self.entry('MD',('A','K'),'example'),
                        sha256=sha256(data).hexdigest())
        models,_ = prepare_models({'D_O1':selected},1)
        row = models['D_O1']['junction_parameters']
        self.assertAlmostEqual(row['saturation_A'],500e-9)
        self.assertAlmostEqual(row['series_ohm'],.080)
        self.assertAlmostEqual(row['transit_s'],70e-9)
        self.assertEqual(row['breakdown_V'],150)
        self.assertEqual(row['temperature_C'],27)

    def test_charge_metadata_requires_the_actual_diode_and_its_model(self):
        card = b'.MODEL LOCAL_D D(IS=2p CJO=1p IKF=1k ISR=10n NR=2.4 TNOM=27)\n'
        supported = b'.subckt WRAPPER K A\nDCORE A K LOCAL_D\n'+card+b'.ends\n'
        model = diode_junction_parameters(supported,'wrapper',['K','A'])
        self.assertAlmostEqual(model['recombination_A'],1e-8)
        self.assertEqual(model['high_injection_A'],1000)
        with self.assertRaisesRegex(ValueError,'标称温度'):
            diode_junction_parameters(supported,'wrapper',['K','A'],temperature_C=85)
        with self.assertRaisesRegex(ValueError,'简单封装'):
            diode_junction_parameters(supported,'wrapper',['A','K'])
        for unsupported in (supported.replace(b'.ends',b'Cdummy A K 2p\n.ends'),
                            supported.replace(b'DCORE A K',b'DCORE X K')):
            with self.assertRaisesRegex(ValueError,'简单封装'):
                diode_junction_parameters(unsupported,'wrapper',['K','A'])
        self.library.write_bytes(supported.replace(b'IS=2p',b'IS=2p CJSW=10p'))
        models,files = prepare_models({'D_O1':self.entry('wrapper',('K','A'),'example')},1)
        self.assertIn('CJSW',models['D_O1']['junction_unavailable'])
        self.assertEqual(files[models['D_O1']['file']],self.library.read_bytes())

    def test_charge_metadata_retains_explicit_reverse_knee_parameters(self):
        from diode_charge import DiodeJunction

        data=b'.model D_REV D(IS=620n RS=70m CJO=37p BV=200 IBV=5u NBV=1.25 TT=72n)\n'
        model=DiodeJunction(**diode_junction_parameters(data,'D_REV',('A','K')))
        self.assertAlmostEqual(model.avalanche_current(-200.),-5e-6)
        self.assertEqual(model.breakdown_ideality,1.25)
        no_knee=data.replace(b'IBV=5u ',b'')
        limited=DiodeJunction(**diode_junction_parameters(no_knee,'D_REV',('A','K')))
        self.assertEqual(limited.unsupported_breakdown_V,200.)
    def test_qr_export_keeps_pins_and_replaces_generic_capacitances_in_both_entries(self):
        example = ROOT/'examples/90W_QR_L6565_300V_TUNED.json'
        p = load_spec(json.loads(example.read_text(encoding='utf-8')))
        p.pop('component_management',None)
        bundle = calculate_parameters(p,analysis='endpoints',include_loop=False,include_cross_regulation=False).runtime_bundle()
        p.setdefault('parasitic_config',{})['vendor_models'] = {
            'Q1':self.entry(), 'D_O1':self.entry('DTEST',('K','A'),'fixture-diode')}
        files = project_files(p,bundle=bundle)
        stage = files['power_stage.inc'].splitlines()
        self.assertIn(b'XQ1 drain gate sense QR_VENDOR_Q1',stage)
        self.assertIn(b'XD_O1 rect1 cap1 QR_VENDOR_D_O1',stage)
        self.assertIn(b'.include VendorSwitchDevices.lib',files['Flyback.cir'])
        self.assertIn(b'SYMBOL VendorPowerMos',files['Flyback.asc'])
        self.assertIn(b'SYMBOL VendorPowerDiode',files['Flyback.asc'])
        self.assertIn(b'!.include VendorSwitchDevices.lib',files['Flyback.asc'])
        self.assertNotIn(b'SYMATTR ModelFile',files['VendorPowerMos.asy'])
        self.assertNotIn(b'SYMATTR ModelFile',files['VendorPowerDiode.asy'])
        manifest = json.loads(files['manifest.json'])
        self.assertEqual(set(manifest['vendor_models']),{'Q1','D_O1'})
        observations = manifest['current_observation']
        self.assertEqual(observations['mos_terminal'],'i(xq1:vprobe)')
        self.assertEqual(observations['outputs']['OUT1']['rectifier_terminal'],'i(xd_o1:vprobe)')
        self.assertNotIn(b'i(xq1:smain)',files['analysis.inc'])
        self.assertNotIn(b'i(xd_o1:cj)',files['analysis.inc'])

    def test_dedicated_bench_preserves_windings_clamp_and_vendor_devices(self):
        from qr_stress_bench import _fixture

        example = ROOT/'examples/90W_QR_L6565_300V_TUNED.json'
        p = load_spec(json.loads(example.read_text(encoding='utf-8')))
        p.pop('component_management',None)
        p.setdefault('parasitic_config',{})['vendor_models'] = {
            'Q1':self.entry(), 'D_O1':self.entry('DTEST',('K','A'),'fixture-diode')}
        bundle = calculate_parameters(p,analysis='endpoints',include_loop=False,include_cross_regulation=False).runtime_bundle()
        files = project_files(p,bundle=bundle)
        deck,setup,_,_ = _fixture(files,bundle['cases'][0])
        original = set(files['power_stage.inc'].splitlines())-{b''}
        source = set(deck['power_stage.inc'].splitlines())-{b''}
        kept = {line for line in original if not line.startswith((b'XU_CTRL ',b'XZCD '))}
        self.assertEqual(source,kept)
        self.assertEqual(deck['VendorSwitchDevices.lib'],files['VendorSwitchDevices.lib'])
        self.assertNotIn('Flyback.asc',deck)
        self.assertIn(b'.ic V(vin_bus)=',deck['analysis.inc'])
        self.assertIn(b'.tran ',deck['analysis.inc'])
        self.assertIn(b' uic',deck['analysis.inc'])
        self.assertEqual(setup['kind'],'forced_gate_two_pulse')
        self.assertLess(setup['mos_turnoff_s'],setup['rectifier_turnoff_s'])
        self.assertAlmostEqual(setup['init_voltages_V']['cap1'],bundle['cases'][0]['result']['op']['V_out_cap'])


if __name__=='__main__':
    unittest.main()
