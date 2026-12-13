"""Own-window checks for on-demand loop loading and numerical cache reuse."""
import copy
from pathlib import Path
import sys
import time
import tkinter as tk
from types import ModuleType
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main


class ResourceGUIChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.errors = []
        cls.root.report_callback_exception = lambda *exc: cls.errors.append(exc)
        with patch.object(main.PowerSupplyAnalyzer, 'schedule_update', return_value=None):
            cls.app = main.PowerSupplyAnalyzer(cls.root)
        for job in cls.root.tk.splitlist(cls.root.tk.call('after', 'info')):
            cls.root.after_cancel(job)
        cls.app._initial_update_job = None
        cls.config = copy.deepcopy(cls.app._config_dict())

    @classmethod
    def tearDownClass(cls):
        cls.app._closing = True
        cls.app._calculation_worker.close()
        for job in cls.root.tk.splitlist(cls.root.tk.call('after', 'info')):
            cls.root.after_cancel(job)
        cls.root.destroy()

    def setUp(self):
        self.app._apply_config(copy.deepcopy(self.config))
        self.app.nb.select(self.app.tab_topology)
        self.assertTrue(self.app.update_all(), self.app.status_var.get())
        self.errors.clear()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_default_page_does_not_start_control_background_work(self):
        app = self.app
        app._control_ready = False
        with patch.object(app, '_start_control_warmup') as warmup:
            app._rendered_tabs.clear()
            app._refresh_visible_tab()
            self.assertFalse(warmup.called)
        self.assertIsNone(app._control_warmup_job)
        self.assertFalse(app._control_loading)

    def test_new_dialog_wheel_keeps_inputs_and_dropdown_commit_explicit(self):
        from tkinter import ttk
        win = tk.Toplevel(self.root)
        win.attributes('-alpha', 0)
        self.addCleanup(win.destroy)
        number = tk.StringVar(win, '3')
        choice = tk.StringVar(win, 'item 4')
        spin = ttk.Spinbox(win, from_=1, to=8, textvariable=number)
        box = ttk.Combobox(win, values=[f'item {i}' for i in range(30)],
                           textvariable=choice, state='readonly', height=5)
        spin.pack()
        box.pack()
        win.update()
        edits = []
        for variable in (number, choice):
            variable.trace_add('write', lambda *_: edits.append('write'))
        for field in (box, spin):
            for delta in (-120, 120, -30):
                field.event_generate('<MouseWheel>', delta=delta)
                win.update()
                self.assertEqual((number.get(), choice.get()), ('3', 'item 4'))
        self.assertFalse(edits)
        spin.event_generate('<<Increment>>')
        self.assertEqual(number.get(), '4')
        x, y = spin.winfo_width() - 6, spin.winfo_height() // 4
        spin.event_generate('<ButtonPress-1>', x=x, y=y)
        spin.event_generate('<ButtonRelease-1>', x=x, y=y)
        win.update()
        self.assertEqual(number.get(), '5')
        spin.delete(0, 'end')
        spin.insert(0, '6')
        self.assertEqual(number.get(), '6')

        win.tk.call('ttk::combobox::Post', str(box))
        win.update()
        listing = win.tk.call('ttk::combobox::PopdownWindow', str(box)) + '.f.l'
        first = win.tk.call(listing, 'yview')[0]
        win.tk.call('event', 'generate', listing, '<MouseWheel>', '-delta', -120)
        win.update()
        self.assertGreater(win.tk.call(listing, 'yview')[0], first)
        self.assertEqual(choice.get(), 'item 4')
        y = int(win.tk.call('winfo', 'height', listing)) - 8
        index = int(win.tk.call(listing, 'nearest', y))
        self.assertNotEqual(index, box.current())
        win.tk.call('event', 'generate', listing, '<ButtonPress-1>', '-x', 6, '-y', y)
        win.tk.call('event', 'generate', listing, '<ButtonRelease-1>', '-x', 6, '-y', y)
        win.update()
        self.assertEqual(box.current(), index)

    def test_revisiting_loop_during_import_waits_for_the_complete_module(self):
        app = self.app
        app.nb.select(app.tab_loop)
        index = app.nb.index(app.tab_loop)
        app._rendered_tabs.discard(index)
        with patch.object(app, '_control_ready', False), patch.object(app, '_control_loading', True), \
             patch.dict(sys.modules, control=ModuleType('control')), patch.object(app, '_update_loop') as loop:
            app._refresh_visible_tab()
            self.assertFalse(app._control_ready)
            loop.assert_not_called()
            self.assertNotIn(index, app._rendered_tabs)
        app.nb.select(app.tab_topology)

    def test_loop_numeric_result_reused_for_redraw_not_for_new_parameters(self):
        from loop_tuning import analyze_loop
        app = self.app
        app._loop_result = app._loop_signature = None
        with patch('loop_tuning.analyze_loop', wraps=analyze_loop) as analyze:
            app._update_loop(app._last['p'], draw=False)
            first = app._loop_result
            self.assertIsNotNone(first, app.loop_esr_note.get())
            app._update_loop(app._last['p'], draw=True)
            app._update_loop(app._last['p'], draw=False)
            self.assertEqual(analyze.call_count, 1)
            self.assertIs(app._loop_result, first)
            app.set_param('V_in', app._last['p']['V_in'] + 1.)
            self.assertTrue(app.update_all(), app.status_var.get())
            # Revisiting a hidden page must not have done loop work yet.
            self.assertEqual(analyze.call_count, 1)
            app._update_loop(app._last['p'], draw=False)
            self.assertEqual(analyze.call_count, 2)
            self.assertIsNot(app._loop_result, first)

    def test_acceptance_reads_current_loop_evidence_after_hidden_design_change(self):
        from loop_tuning import analyze_loop
        app = self.app
        app._update_loop(app._last['p'], draw=False)
        old_signature = app._loop_signature
        app.set_param('V_in', app._last['p']['V_in'] + 2.)
        self.assertTrue(app.update_all(), app.status_var.get())
        self.assertNotEqual(main.parameter_signature(app._last['p']), old_signature)
        app.nb.select(app.tab_review)
        with patch('loop_tuning.analyze_loop', wraps=analyze_loop) as analyze:
            app._refresh_visible_tab()
            self.assertEqual(analyze.call_count, 1)
        self.assertEqual(main.parameter_signature(app._last['p']), app._loop_signature)
        self.assertIn('phase_margin', {c['id'] for c in app._last['checks']})
        self.assertIs(app._last['res']['loop'], app._loop_result)
        phase_margin = app.acceptance_panel.rows['phase_margin']['cases']['Vinmin']['calculation']
        self.assertEqual(phase_margin, app._loop_result['min_pm'])

    def test_failed_control_import_stops_polling_and_reports_error(self):
        import builtins
        real_import = builtins.__import__
        app = self.app
        self.root.update()  # Settle pending layout before timing the dependency poll.
        app._control_ready = False

        def fail_control(name, *args, **kwargs):
            if name == 'control':
                raise ImportError('deliberate dependency failure')
            return real_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=fail_control):
            app._start_control_warmup()
            deadline = time.monotonic() + 3.
            while app._control_poll_job is not None:
                self.root.update()
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)
        self.assertFalse(app._control_loading)
        self.assertIn('deliberate dependency failure', app.loop_esr_note.get())
        self.assertIsNone(app._control_poll_job)
        app._control_error = None


if __name__ == '__main__':
    unittest.main(verbosity=2)
