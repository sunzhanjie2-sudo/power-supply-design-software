"""Central desktop model configuration, using only temporary project data."""
import json
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
import main
import vendor_library


class ModelPrecisionUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.errors = []
        cls.root.report_callback_exception = lambda *_args: cls.errors.append(_args[1])
        empty = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.enterClassContext(patch.object(vendor_library, 'directory', return_value=Path(empty)))
        for name in ('schedule_update', 'request_update'):
            cls.enterClassContext(patch.object(main.PowerSupplyAnalyzer, name, return_value=None))
        cls.app = main.PowerSupplyAnalyzer(cls.root)
        cls.hub = cls.app._precision_panel

    @classmethod
    def tearDownClass(cls):
        cls.app._closing = True
        cls.app._calculation_worker.close()
        for job in cls.root.tk.splitlist(cls.root.tk.call('after','info')):
            cls.root.after_cancel(job)
        cls.root.destroy()

    def setUp(self):
        self.errors.clear()
        # Preserve coverage of an existing, unbound file and its first import.
        self.app._apply_config(json.loads((ROOT/'examples/24W_BUCK_VM_TPS40200.json').read_bytes()))
        self.assertTrue(self.app.update_all(), self.app.status_var.get())
        self.hub.reset()
        self.app._show_precision_page('grades')
        self.root.update()

    def tearDown(self):
        self.root.update()
        self.assertFalse(self.errors)

    def test_example_mode_buttons_and_roundtrip(self):
        a = self.app
        for filename in ('24W_BUCK_VM_TPS40200.json','24W_BUCK_CAP_IMPEDANCE.json',
                         '300W_LLC_HALF_HHC.json','90W_QR_L6565_252_442V_REFERENCE.json',
                         '96W_BUCK_COT_4PH.json'):
            with self.subTest(filename=filename), patch('tkinter.messagebox.showerror', side_effect=AssertionError):
                a.load_isolated_example(filename)
                self.assertEqual(a._example_mode.get(),'multi')
                self.assertFalse(a._legacy_curve_choices.winfo_manager())
                original = json.loads(json.dumps(a._device_luts))
                values = {}
                for mode in ('multi','fixed','curve','multi'):
                    a._example_buttons[mode].invoke()
                    self.root.update()
                    self.assertEqual(a._example_mode.get(),mode)
                    saved = json.loads(json.dumps(a._config_dict()))
                    a._apply_config(saved)
                    self.assertTrue(a.update_all(), a.status_var.get())
                    self.assertEqual(a._example_mode.get(),mode)
                    if 'QR_L6565' in filename:
                        from qr_example_evidence import matching
                        self.assertIsNotNone(matching(dict(a.get_params(), **a._rcd_parameters())))
                    res = a._last['res']
                    rows = res.get('device_lut_usage',[])
                    self.assertEqual(len(rows),0 if mode=='fixed' else len(original))
                    self.assertTrue(all(u['mode']==mode for u in rows))
                    if 'CAP_IMPEDANCE' in filename:
                        from capacitor_impedance import active_curve
                        self.assertEqual(bool(active_curve(saved['output_capacitors'][0])),mode!='fixed')
                    if mode in values:
                        self.assertAlmostEqual(res['eta'],values[mode],places=10)
                    values[mode] = res['eta']
                self.assertEqual(len(set(values.values())),3)
                self.assertEqual(a._device_luts,original)
        a._apply_config(json.loads((ROOT/'examples/24W_BUCK_VM_TPS40200.json').read_bytes()))
        self.assertEqual(a._example_mode.get(),'')
        self.assertEqual(a._legacy_curve_choices.winfo_manager(),'pack')

    def test_designator_links_and_filters(self):
        a, h = self.app, self.hub
        h.query.set('q1')
        self.assertEqual(h.tree.get_children(), ('Q1',))
        h.toggle(5)
        self.assertFalse(h.tree.get_children())
        self.assertTrue(h.actions['grade'].instate(['disabled']))
        h.reset()
        h.focus_ref('D1')
        h.open('model')
        self.assertEqual(a._precision_page.get(), 'chips')
        self.assertEqual(a._selected_curve_row()['ref'], 'D1')
        a._show_precision_page('grades')
        self.assertEqual(h.current, 'D1')
        h.focus_ref('C_O1')
        h.open('model')
        self.assertEqual(a._cap_model_picker.port.get(), '输出')
        self.assertEqual(a._cap_model_picker.device.get(), 'C_O1')
        a._show_precision_page('grades')
        self.assertEqual(h.current, 'C_O1')
        self.assertTrue(h.actions['library'].instate(['disabled']))
        h.open('bom')
        self.root.update()
        self.assertEqual(a._bom_editor.current, 'C_O1')
        self.assertEqual(a.nb.select(), str(a.tab_bom))
        self.assertEqual({k:r['credibility'] for k,r in h.rows.items()},
                         {k:r['credibility'] for k,r in a._bom_editor.rows.items() if r.get('credibility')})
        a._snapshot_valid = False
        a._sync_device_curve_controls()
        self.assertFalse(h.rows)
        self.assertFalse(h.tree.get_children())
        self.assertTrue(h.actions['grade'].instate(['disabled']))

    def test_published_usage_is_separate_from_evidence_and_pending_inputs(self):
        a,h = self.app,self.hub
        a.load_isolated_example('90W_QR_L6565_252_442V_REFERENCE.json')
        self.assertTrue(a.update_all(),a.status_var.get())
        summary = a._param_summary_vars['curves']
        self.assertIn('本次计算采用多维特性',summary.get())
        self.assertIn('252 V',summary.get())
        lines = dict(a._usage_panel.current[1])
        self.assertIn('第 3 档',summary.get())
        self.assertIn('75 °C',lines['导通电阻'])
        section = a._param_sections['curves']
        a._folded_sections.add(section)
        a._filter_params()
        self.assertIn('多维特性',section._section_header.cget('text'))
        a._folded_sections.discard(section)
        a._filter_params()
        self.assertIn('转移曲线',lines['Q1 驱动'])
        self.assertIn('固定 RLC',lines['输入输出电容'])
        self.assertIn('曲线',h.rows['Q1']['mode'])
        self.assertIn('等效',h.rows['Q1']['usage'])
        h.focus_ref('C_IN1')
        self.assertIn('ESR',h.detail.cget('text'))
        self.assertIn('固定 RLC',h.detail.cget('text'))
        h.toggle(5)
        self.assertEqual(dict(a._usage_panel.current[1]),lines)
        self.assertIn('多维特性',summary.get())
        h.reset()
        a._example_buttons['curve'].invoke()
        a._snapshot_valid = False
        a._sync_device_curve_controls()
        self.assertIn('已选单工况曲线',summary.get())
        self.assertNotIn('本次计算',summary.get())
        self.assertFalse(a._usage_panel.current[1])
        self.assertNotIn('ESR',h.detail.cget('text'))
        self.assertNotIn('本次查表',a._lut_button.cget('text'))
        a.params['input_voltage_case'].set('max')
        self.assertTrue(a.update_all(),a.status_var.get())
        self.assertIn('442 V',summary.get())
        self.assertIn('25 °C',dict(a._usage_panel.current[1])['导通电阻'])
        self.assertIn('单工况曲线',h.rows['D_O1']['mode'])
        a._example_buttons['fixed'].invoke()
        self.assertTrue(a.update_all(),a.status_var.get())
        self.assertIn('本次计算采用固定参数',summary.get())
        self.assertNotIn('多维表',str(a._usage_panel.current[1]))
        self.assertEqual(h.rows['D_O1']['mode'],'固定压降')
        a._show_calculation_error(ValueError('test'))
        self.assertFalse(a._usage_panel.current[1])
        self.assertNotIn('442 V',summary.get())
        self.assertNotIn('本次查表',a._lut_button.cget('text'))

    def test_grid_preview_apply_save_and_revert(self):
        from device_lut import build,library
        a, h = self.app, self.hub
        h.focus_ref('Q1')
        original = a._last['res']['eta']
        window = a._open_device_luts()
        self.root.update()
        self.assertEqual(window.key,'Q1:rds')
        t=build('rds',[[75,10,0,50],[75,10,10,65]],model=window.bom['model'],
                manufacturer=window.bom['manufacturer'],source='合成示例',version='1',evidence='test')
        window.stage(t)
        self.assertIn('试查',window.value.cget('text'))
        self.assertFalse(a._device_luts)
        with patch('tkinter.messagebox.showerror',side_effect=AssertionError):
            window.apply()
        self.assertEqual(list(library('rds',window.bom['model'])),[t])
        window.close()
        saved = json.loads(json.dumps(a._config_dict(),ensure_ascii=False))
        a._apply_config(saved)
        self.assertTrue(a.update_all(),a.status_var.get())
        self.assertNotEqual(original,a._last['res']['eta'])
        self.assertIn('多维表',h.rows['Q1']['mode'])
        self.assertEqual(h.rows['Q1']['level'],1)
        h.focus_ref('Q1')
        self.assertNotEqual(h.open('model'),None)
        window=self.root.grab_current()
        window.deactivate()
        window.close()
        self.assertTrue(a.update_all(),a.status_var.get())
        self.assertEqual(original,a._last['res']['eta'])
        self.assertEqual(a._config_dict()['device_luts']['Q1:rds']['table'],t)

    def test_grade_save_clear_and_persistence(self):
        a, h = self.app, self.hub
        h.focus_ref('Q1')
        original = h.rows['Q1']['level']
        self.assertEqual(original, 2)
        h.toggle(2)
        window = h.open('grade')
        window.target.set(3)
        window.choose()
        self.assertIsNone(window.save())
        self.assertIn('请填写', window.status.cget('text'))
        self.assertEqual(h.rows['Q1']['level'], original)
        for key, value in [('source','LAB-A'),('scope','18–30 V'),('record','FIT-01')]:
            window.values[key].set(value)
        with patch('loss_model.compute_design', side_effect=AssertionError('unexpected re-solve')):
            self.assertEqual(window.save()['level'], 3)
        self.assertEqual(h.rows['Q1']['level'], 3)
        self.assertEqual(h.tree.selection(), ('Q1',))
        self.assertEqual(a._bom_editor.rows['Q1']['credibility'], h.rows['Q1']['credibility'])
        saved = json.loads(json.dumps(a._config_dict(), ensure_ascii=False))
        a._apply_config(saved)
        self.assertTrue(a.update_all(), a.status_var.get())
        self.assertEqual(h.rows['Q1']['level'], 3)
        h.focus_ref('Q1')
        window = h.open('grade')
        window.target.set(5)
        window.choose()
        self.assertNotEqual(window.values['source'].get(), 'LAB-A')
        window.destroy()
        self.assertEqual(h.rows['Q1']['level'], 3)
        with patch('tkinter.messagebox.askyesno', return_value=True):
            h.open('grade').clear()
        self.assertEqual(h.rows['Q1']['level'], original)
        self.assertNotIn('model_evidence', a.get_params()['component_management']['items']['Q1'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
