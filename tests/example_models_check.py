"""Built-in examples opt in to reproducible, mutually exclusive model profiles."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runtime_resources import configure_numeric_threads
configure_numeric_threads()
from design_engine.specification import load_spec
from design_engine.service import calculate
from device_lut import bind
from device_lut_models import active, targets
from example_catalog import PUBLIC_QR
from example_models import MODES, describe_spec, prepare, select, selection
from isolated_ui import example_copy
from ldo import is_ldo
from system_workspace import architecture_example, load_project


def examples():
    for path in sorted((ROOT / 'examples').glob('*.json')):
        if path.name.startswith('SYSTEM_'):
            for u in architecture_example(path.name)['units']:
                if not is_ldo(u['spec']):
                    yield path.name + '/' + u['id'], u['spec']
        else:
            yield path.name, example_copy(path.name)[0]


class ExampleModels(unittest.TestCase):
    def test_every_template_and_all_three_choices(self):
        for name, cfg in examples():
            with self.subTest(name=name):
                p = load_spec(cfg)
                bank = p['device_luts']
                self.assertEqual(describe_spec(p)['mode'], 'multi')
                expected = {r+':'+k for r, kinds in targets(p).items()
                            for k in kinds if k in ('rds','vf')}
                self.assertEqual(set(bank), expected)
                self.assertTrue(all(b['temperature_C'] == 75. for b in bank.values()))
                for b in bank.values():
                    if b['table']['source'] == '合成示例':
                        self.assertTrue(name.startswith('SYSTEM_PCS_DAB_AUX.json/'))
                        self.assertIn('未指定', b['table']['model'])
                if p['topology'] != 'LLC' and bank['Q1:rds']['table']['source'] != '合成示例':
                    self.assertTrue(p['mos_miller_curve'] and p['mos_charge_curve'])
                for mode in MODES:
                    s = load_spec(json.loads(json.dumps(select(cfg, mode), allow_nan=False)))
                    self.assertEqual(describe_spec(s)['mode'], mode)
                    used = active(s)
                    self.assertEqual(set(used), set() if mode == 'fixed' else expected)
                    for key, b in s['device_luts'].items():
                        self.assertEqual(b['table'], bank[key]['table'])
                        if mode == 'curve':
                            self.assertEqual(used[key]['table']['axes'][0], [25.])
                        if mode == 'multi':
                            self.assertGreater(len(used[key]['table']['axes'][0]), 1)
                    self.assertEqual(select(s, 'multi')['device_luts'], bank)
                self.assertEqual(selection(cfg['device_luts']), 'multi')

    def test_original_file_open_and_custom_settings(self):
        for path in (ROOT/'examples').glob('SYSTEM_*.json'):
            saved = load_project(path)
            demo = architecture_example(path.name)
            for orig, prepared in zip(saved['units'], demo['units'], strict=True):
                self.assertNotIn('device_luts', orig['spec'])
                if is_ldo(orig['spec']):
                    self.assertEqual(prepared['spec'], orig['spec'])
        cfg, original = example_copy(PUBLIC_QR)
        self.assertNotIn('device_luts', load_spec(json.loads(original)))
        manual = copy.deepcopy(cfg)
        manual['device_luts']['Q1:rds']['temperature_C'] = 60.
        manual['device_luts']['Q1:rds'].pop('preset')
        self.assertEqual(prepare(manual), manual)
        self.assertEqual(selection(manual['device_luts']), 'custom')
        self.assertFalse(select(manual, 'curve')['device_luts']['Q1:rds']['enabled'])
        self.assertTrue(manual['device_luts']['Q1:rds']['enabled'])
        self.assertEqual(cfg['device_luts']['Q1:rds']['temperature_C'], 75.)
        with self.assertRaises(ValueError):
            select(cfg, 'unknown')

    def test_menu_hardware_frozen_across_presets(self):
        from example_catalog import available_examples
        from capacitor_banks import bank, output_ref
        for name in available_examples():
            with self.subTest(name=name):
                cfg, _ = example_copy(name)
                p = load_spec(cfg)
                items = p['component_management']['items']
                for i, _ in enumerate(bank(p, 'input'), 1):
                    self.assertLessEqual(p['V_in_max'], .9 * items[f'C_IN{i}']['voltage_V'])
                multi = bool(p.get('outputs') or p.get('feedback_mode') == 'PSR-MP6005')
                for i, rail in enumerate(p.get('outputs') or [p], 1):
                    for j, _ in enumerate(bank(rail), 1):
                        ref = output_ref(i, j, multi)
                        self.assertLessEqual(abs(rail['V_out']), .9 * items[ref]['voltage_V'])
                for mode in MODES:
                    chosen = load_spec(select(cfg, mode))
                    for field in ('component_management','winding_config','coupling_config',
                                  'spice_config','V_in_min','V_in_max','Rds_on','Vf_diode'):
                        self.assertEqual(chosen.get(field), p.get(field), field)

    def test_uncovered_temperature_and_part_mismatch_rejected(self):
        p = load_spec(example_copy(PUBLIC_QR)[0])
        table = copy.deepcopy(p['device_luts']['Q1:rds']['table'])
        table['axes'][0][0] = 30.
        with self.assertRaisesRegex(ValueError, '25'):
            bind(table, 75., preset='curve')
        p['component_management']['items']['Q1']['model'] = 'different MOS'
        for mode in ('multi','curve'):
            with self.assertRaisesRegex(ValueError, 'BOM'):
                active(select(p, mode))
        self.assertEqual(active(select(p, 'fixed')), {})

    def test_web_and_engine_use_one_loss_source_per_item(self):
        from web_app.metadata import read_example, normalize_config, preview
        cfg = normalize_config(read_example('24W_BUCK_VM_TPS40200.json'))
        losses = []
        for mode in MODES:
            c = select(cfg, mode)
            self.assertEqual(preview(c)['example_models']['mode'], mode)
            run = calculate(c, analysis='endpoints', include_loop=False,
                            include_efficiency=False, include_cross_regulation=False)
            pair = []
            for case in run.runtime_bundle()['cases']:
                self.assertFalse(case.get('error'))
                r = case['result']
                rows = r.get('device_lut_usage', [])
                self.assertEqual(len(rows), 0 if mode == 'fixed' else len(cfg['device_luts']))
                self.assertTrue(all(x['mode'] == mode for x in rows))
                pair.append(r['P_semi'])
            self.assertEqual(len(pair), 2)
            losses.append(pair)
        for endpoint in zip(*losses):
            self.assertEqual(len(set(endpoint)), 3)


if __name__ == '__main__':
    unittest.main()
