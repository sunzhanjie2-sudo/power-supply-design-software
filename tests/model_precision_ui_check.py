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
        self.app.load_isolated_example('24W_BUCK_VM_TPS40200.json')
        self.assertTrue(self.app.update_all(), self.app.status_var.get())
        self.hub.reset()
        self.app._show_precision_page('grades')
        self.root.update()

    def tearDown(self):
        self.root.update()
        self.assertFalse(self.errors)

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
