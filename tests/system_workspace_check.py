"""System-tree persistence, electrical interfaces and actual Tk return lifecycle."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import system_workspace as w


def auxiliary_qr_project():
    from system_sequence_config import defaults

    qr = json.loads((ROOT/'examples/90W_QR_L6565_252_442V_REFERENCE.json').read_text(encoding='utf-8'))
    project = w.normalize_project(w.fresh_project(qr))
    project['sequence_config'] = defaults(project)
    return project


class SystemChecks(unittest.TestCase):
    def test_legacy_config_metadata_and_roundtrip(self):
        raw = json.loads((ROOT/'examples/40W_CCM_3OUT_FLYBACK.json').read_text(encoding='utf-8'))
        p = w.normalize_project(w.fresh_project(raw))
        self.assertEqual(p['units'][0]['spec']['__comp'], raw['__comp'])
        self.assertEqual(len(p['units'][0]['rails']), 3)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'系统工程.json'
            w.save_project(p, path)
            self.assertEqual(w.load_project(path), p)
            path.write_text(json.dumps(raw), encoding='utf-8')
            imported = w.load_project(path)
            self.assertEqual(imported['units'][0]['spec']['__comp'], raw['__comp'])

    def test_cascade_budget_sync_and_cycle_rejection(self):
        p = w.normalize_project(w.fresh_project())
        buck = json.loads((ROOT/'examples/24W_BUCK_VM_TPS40200.json').read_text(encoding='utf-8'))
        p['units'].append(dict(id='PSU-02', name='下级 Buck', source=w.disconnected(), spec=buck))
        p = w.normalize_project(p)
        w.connect(p, 'PSU-02', dict(kind='unit', id='PSU-01', output=1))
        w.sync_input(p, 'PSU-02')
        self.assertEqual(p['units'][1]['spec']['V_in_min'], 30)
        self.assertEqual(p['units'][1]['spec']['V_in_max'], 30)
        rows = w.checks(p)
        self.assertTrue(rows['interfaces'][1]['ok'])
        demand = p['units'][1]['spec']['P_out']/p['units'][1]['spec']['eta_guess']
        self.assertAlmostEqual(next(r['allocated'] for r in rows['capacity'] if r['port']=='PSU-01/OUT1'), demand)
        before = copy.deepcopy(p)
        with self.assertRaises(ValueError):
            w.connect(p, 'PSU-01', dict(kind='unit', id='PSU-02', output=1))
        self.assertEqual(p, before)

    def test_port_reduction_delete_and_restore_preserve_child(self):
        raw = json.loads((ROOT/'examples/40W_CCM_3OUT_FLYBACK.json').read_text(encoding='utf-8'))
        p = w.normalize_project(w.fresh_project(raw))
        p['units'].append(dict(id='PSU-02', name='下级', source=dict(kind='unit', id='PSU-01', output=3), spec=w.fresh_project()['units'][0]['spec']))
        p = w.normalize_project(p)
        w.connect(p, 'PSU-02', dict(kind='unit', id='PSU-01', output=3))
        child = copy.deepcopy(p['units'][1]['spec'])
        detached = w.set_unit_config(p, 'PSU-01', w.fresh_project()['units'][0]['spec'])
        self.assertEqual(detached, ['PSU-02'])
        self.assertEqual(w.incoming(p, 'PSU-02'), [])
        self.assertEqual(p['units'][1]['spec'], child)
        w.connect(p, 'PSU-02', dict(kind='unit', id='PSU-01', output=1))
        record = w.remove_node(p, 'unit', 'PSU-01')
        self.assertEqual(p['units'][0]['spec'], child)
        w.restore_node(p, record)
        self.assertEqual(w.incoming(p, 'PSU-02')[0]['source']['id'], 'PSU-01')

    def test_switch_from_auxiliary_vcc_preserves_other_sequence_settings(self):
        project = auxiliary_qr_project()
        qr = copy.deepcopy(project['units'][0]['spec'])
        ccm = json.loads((ROOT/'examples/40W_CCM_3OUT_FLYBACK.json').read_text(encoding='utf-8'))
        project['units'].append(dict(id='PSU-02', name='独立准谐振电源', spec=qr))
        project = w.normalize_project(project)
        project['sequence_config']['units']['PSU-01']['enable_s'] = .004
        original = copy.deepcopy(project['sequence_config'])

        self.assertEqual(w.set_unit_config(project, 'PSU-01', ccm), [])
        unit = w.unit_by_id(project, 'PSU-01')
        self.assertEqual(unit['spec']['topology'], 'FLYBACK')
        self.assertEqual(len(unit['rails']), 3)
        resolved = project['sequence_config']
        self.assertEqual(resolved['units']['PSU-01'], dict(original['units']['PSU-01'], vcc_mode='ideal'))
        self.assertEqual(resolved['units']['PSU-02'], original['units']['PSU-02'])
        self.assertIn('PSU-01/OUT3', resolved['rail_loads'])

        invalid = copy.deepcopy(project)
        invalid['sequence_config']['units']['PSU-01']['vcc_mode'] = 'auxiliary'
        with self.assertRaisesRegex(ValueError, '请先在 QR 单元中启用'):
            w.normalize_project(invalid)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'system.json'
            w.save_project(project, path)
            project = w.load_project(path)
            self.assertEqual(project['sequence_config'], resolved)
        w.set_unit_config(project, 'PSU-01', qr)
        self.assertEqual(project['sequence_config']['units']['PSU-01'], original['units']['PSU-01'])
        self.assertFalse(project['sequence_config']['rail_loads']['PSU-01/OUT2']['enabled'])


class DesktopLifecycle(unittest.TestCase):
    def test_wheel_over_upstream_selector_never_connects_a_load(self):
        import tkinter as tk
        from tkinter import ttk
        from system_workspace_ui import SystemWorkspace

        root = tk.Tk()
        root.attributes('-alpha', 0)
        shell = SystemWorkspace(root, recovery=False)
        try:
            shell.initialize()
            shell.add_node('load')
            root.update()
            box = next(w for w in shell.inspector.winfo_children() if isinstance(w, ttk.Combobox))
            saved = copy.deepcopy(shell.project)
            self.assertEqual(box.current(), 0)
            box.event_generate('<MouseWheel>', delta=-120)
            root.update()
            self.assertEqual(shell.project, saved)
            self.assertEqual(box.current(), 0)
            self.assertFalse(shell._edit_dirty)
        finally:
            shell._network_worker.close()
            for job in root.tk.splitlist(root.tk.call('after', 'info')):
                root.after_cancel(job)
            root.destroy()

    def test_wheel_over_ccm_units_and_quantity_scrolls_without_editing(self):
        import tkinter as tk
        from system_workspace_ui import SystemWorkspace

        root = tk.Tk()
        root.attributes('-alpha', 0)
        shell = SystemWorkspace(root, recovery=False)
        try:
            shell.initialize()
            app = shell.open_unit(shell.project['units'][0]['id'])
            app.load_isolated_example('40W_CCM_3OUT_FLYBACK.json')
            self.assertTrue(app.update_all(), app.status_var.get())
            app._expand_params()
            root.update()
            app._sync_parameter_scrollregion()
            root.update()
            number, unit = app._param_widgets['f_sw'][1:3]
            count = app._inline_count_picker
            original = app._config_dict()
            with patch.object(app, 'schedule_update', wraps=app.schedule_update) as edit:
                for widget in (unit, number, count):
                    with self.subTest(field=widget):
                        self.assertTrue(widget.winfo_ismapped())
                        app.left_canvas.yview_moveto(0)
                        widget.event_generate('<MouseWheel>', delta=-120)
                        root.update()
                        self.assertGreater(app.left_canvas.yview()[0], 0)
                        self.assertEqual(app._config_dict(), original)
                view = app.topology_view
                before_zoom = view.scale
                view.canvas.event_generate('<MouseWheel>', delta=120, x=140, y=120)
                root.update()
                self.assertGreater(view.scale, before_zoom)
                edit.assert_not_called()
        finally:
            shell._reset_unit_views()
            shell._network_worker.close()
            for job in root.tk.splitlist(root.tk.call('after', 'info')):
                root.after_cancel(job)
            root.destroy()

    def test_canvas_add_keeps_inspector_edits_and_pending_wire_belongs_to_one_graph(self):
        import tkinter as tk
        from types import SimpleNamespace
        from system_workspace_ui import SystemWorkspace

        root = tk.Tk()
        root.withdraw()
        shell = SystemWorkspace(root, recovery=False)
        try:
            shell.initialize()
            shell.selected = ('bus', 'BUS-01')
            shell.show_inspector()
            shell._inspector_vars[0].set('新母线名称')
            shell.add_node('load')
            self.assertEqual(shell.project['sources'][0]['name'], '新母线名称')
            shell._inspector_vars[1].set('invalid')
            with patch('system_workspace_ui.messagebox.showerror') as error:
                shell.add_ldo()
            error.assert_called_once()
            self.assertEqual(shell.selected, ('load', 'LOAD-01'))
            self.assertTrue(shell._edit_dirty)
            shell._inspector_vars[1].set('1')
            shell.add_bus()
            shell.link = dict(kind='bus', id='BUS-02', output=1)
            with patch('system_workspace_ui.messagebox.askyesnocancel', return_value=None):
                shell.new()
            self.assertEqual(shell.link['id'],'BUS-02')
            with patch('system_workspace_ui.messagebox.askyesnocancel', return_value=False):
                shell.new()
            self.assertEqual(shell._previous_project[0]['sources'][0]['name'],'新母线名称')
            self.assertIsNone(shell.link)
            shell.motion(SimpleNamespace(x=15, y=25))
            self.assertFalse(shell.canvas.find_withtag('pending'))
        finally:
            shell._network_worker.close()
            for job in root.tk.splitlist(root.tk.call('after', 'info')):
                root.after_cancel(job)
            root.destroy()

    def test_ccm_example_can_close_from_auxiliary_qr_editor(self):
        import tkinter as tk
        from example_catalog import EXAMPLES
        from system_workspace_ui import SystemWorkspace

        root = tk.Tk()
        shell = SystemWorkspace(root, recovery=False)
        try:
            shell.project = auxiliary_qr_project()
            shell.initialize()
            qr = copy.deepcopy(shell.project['units'][0]['spec'])
            for route in ('返回系统架构', 'WM_DELETE_WINDOW'):
                with self.subTest(route=route), patch('tkinter.messagebox.showerror') as show_error:
                    w.set_unit_config(shell.project, 'PSU-01', qr)
                    app = shell.open_unit('PSU-01')
                    self.assertIsNotNone(app)
                    self.assertEqual(app._topo_key(), 'QR-FLYBACK')
                    examples = root.nametowidget(app.workspace_menu.entrycget('示例', 'menu'))
                    examples.invoke(EXAMPLES['40W_CCM_3OUT_FLYBACK.json'])
                    self.assertEqual(app._topo_key(), 'FLYBACK')
                    if route == 'WM_DELETE_WINDOW':
                        # Exercise the actual close callback while leaving teardown to this test.
                        with patch.object(root, 'destroy') as destroy:
                            root.tk.call(root.protocol(route))
                        destroy.assert_called_once_with()
                    else:
                        file_menu = root.nametowidget(app.workspace_menu.entrycget('文件', 'menu'))
                        file_menu.invoke(route)
                    show_error.assert_not_called()
                    self.assertIsNone(shell.calculator)
                    self.assertEqual(shell._architecture.winfo_manager(), 'grid')
                    self.assertEqual(shell.project['sequence_config']['units']['PSU-01']['vcc_mode'], 'ideal')
                    self.assertEqual(len(w.unit_by_id(shell.project, 'PSU-01')['rails']), 3)
        finally:
            shell._reset_unit_views()
            for job in root.tk.splitlist(root.tk.call('after', 'info')):
                root.after_cancel(job)
            root.destroy()

    def test_first_screen_and_two_independent_calculators_return(self):
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        import tkinter as tk
        from system_workspace_ui import SystemWorkspace
        root = tk.Tk()
        errors = []
        root.report_callback_exception = lambda *error: errors.append(str(error[1]))
        try:
            shell = SystemWorkspace(root, recovery=False)
            shell.initialize()
            root.maxsize(1920, 1080)
            root.geometry('1440x900')
            root.update()
            self.assertIn('szj', shell._github_button.cget('text'))
            with patch('project_identity.webbrowser.open_new_tab', return_value=True) as open_tab:
                shell._github_button.invoke()
                open_tab.assert_called_once_with('https://github.com/sunzhanjie2-sudo/power-supply-design-software')
            self.assertIsNone(shell.calculator)
            self.assertEqual(len(shell.project['units']), 1)
            shell.add_unit()
            shell.project['units'][1]['name'] = '独立 Buck'
            buck = json.loads((ROOT/'examples/24W_BUCK_VM_TPS40200.json').read_text(encoding='utf-8'))
            w.set_unit_config(shell.project, 'PSU-02', buck)
            shell.set_zoom(2)
            root.update()
            shell.canvas.xview_moveto(.27)
            view = shell.canvas.xview()
            visited = {}
            for identity in ('PSU-01','PSU-02','PSU-01'):
                shell.open_unit(identity)
                app = shell.calculator
                self.assertIsNotNone(app)
                self.assertIs(app.root, root)
                self.assertTrue(root.winfo_ismapped())
                self.assertFalse(shell._architecture.winfo_manager())
                self.assertEqual(app.container.winfo_manager(), 'grid')
                self.assertEqual(shell._github_button.winfo_manager(), 'grid')
                self.assertEqual(app._topo_key(), 'BUCK' if identity=='PSU-02' else 'FLYBACK')
                self.assertIs(app, visited.setdefault(identity, app))
                if identity=='PSU-01':
                    app.set_param('P_out', 42)
                    app.restore_result_page('mag')
                app.on_close()
                self.assertTrue(root.winfo_exists())
                self.assertIsNone(shell.calculator)
                self.assertEqual(shell._architecture.winfo_manager(), 'grid')
                self.assertAlmostEqual(shell.canvas.xview()[0], view[0], places=2)
                self.assertEqual(w.unit_by_id(shell.project, identity)['spec']['P_out'], 24 if identity=='PSU-02' else 42)
            shell.open_unit('PSU-01')
            self.assertIs(shell.calculator, app)
            self.assertEqual(app.selected_result_page(), 'mag')

            with tempfile.TemporaryDirectory() as directory:
                saved = str(Path(directory)/'system.json')
                app.set_param('P_out', 43)
                with patch('system_workspace_ui.filedialog.asksaveasfilename', return_value=saved):
                    self.assertTrue(shell.save())
                self.assertIs(shell.calculator, app)
                self.assertEqual(w.unit_by_id(w.load_project(saved), 'PSU-01')['spec']['P_out'], 43)
                self.assertEqual(shell._save_state.get(), '已保存到工程文件')

            field = app._param_widgets['P_out'][1]
            field.delete(0, 'end')
            field.insert(0, 'pending')
            with patch('system_workspace_ui.messagebox.showerror') as show_error:
                self.assertFalse(shell.back_to_architecture())
                show_error.assert_called_once()
            self.assertIs(shell.calculator, app)
            self.assertEqual(w.unit_by_id(shell.project, 'PSU-01')['spec']['P_out'], 43)
            app.set_param('P_out', 43)
            self.assertTrue(shell.back_to_architecture())
            # A read-only revisit preserves canvas widget IDs, even when selection changes.
            canvas_items = shell.canvas.find_all()
            with patch.object(w, 'set_unit_config', wraps=w.set_unit_config) as apply_config:
                shell.schedule_open_unit('PSU-02')
                self.assertIs(shell.calculator, visited['PSU-02'])
                self.assertTrue(shell.back_to_architecture())
                apply_config.assert_not_called()
            self.assertEqual(shell.canvas.find_all(), canvas_items)
            self.assertEqual(shell.selected, ('unit', 'PSU-02'))
            shell.add_ldo()
            ldo = shell.selected[1]
            self.assertIsNotNone(shell.open_unit(ldo))
            self.assertEqual(len(shell._editors), 2)
            self.assertFalse(visited['PSU-01'].container.winfo_exists())
            self.assertTrue(shell.back_to_architecture())
            root.update()
            # No dangling bind_all handlers referring to destroyed Toplevels.
            root.event_generate('<MouseWheel>', delta=-120)
            root.update()
            self.assertEqual(errors, [])
        finally:
            if shell.calculator:
                shell.calculator._workspace_return = lambda app: True
                shell.calculator.on_close()
            root.destroy()

    def test_system_simulation_returns_after_unit_navigation(self):
        import tkinter as tk
        from tkinter import ttk
        from simulation_center import show
        from system_workspace_ui import SystemWorkspace

        root = tk.Tk()
        shell = SystemWorkspace(root, recovery=False)
        shell.initialize()
        try:
            window = show(shell, 'unit', system=True)
            page = shell._simulation_center.pages['unit']
            next(widget for widget in page.winfo_children() if isinstance(widget, ttk.Button)).invoke()
            calculator = shell.calculator
            self.assertIsNotNone(calculator)
            self.assertIs(calculator.root, root)
            self.assertEqual(window.state(), 'withdrawn')
            self.assertFalse(calculator._simulation_center.closed)
            self.assertTrue(shell.back_to_architecture())
            root.update()
            self.assertEqual(window.state(), 'normal')
            self.assertTrue(calculator._simulation_center.closed)
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main(verbosity=2)
