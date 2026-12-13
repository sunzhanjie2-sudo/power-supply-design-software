"""Help menu actions, original Word documents and portable bundle data."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_resources import resource_path
from main import PowerSupplyAnalyzer

TUTORIAL = '多路反激电源设计入门教程.docx'
REFERENCE = '计算方法与公式说明.docx'
DERIVATIONS = '开关电源介绍与计算方法.docx'
BASIS = '自动计算参数依据.docx'


class HelpDocuments(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(PowerSupplyAnalyzer)

    def test_help_document_order(self):
        import tkinter as tk
        from help_library import MANUALS, add_help_menu
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        menu = add_help_menu(tk.Menu(root), root, lambda: None)
        expected = [REFERENCE[:-5], DERIVATIONS[:-5], TUTORIAL[:-5], BASIS[:-5]]
        self.assertEqual([menu.entrycget(i, 'label') for i in range(4)], expected)
        with patch('help_library.open_reader') as open_page:
            for i, book in enumerate(MANUALS):
                menu.invoke(i)
                open_page.assert_called_with(root, book.slug)
            menu.invoke('打开 HTML 帮助中心')
            open_page.assert_called_with(root)
            menu.invoke('版本与更新记录')
            open_page.assert_called_with(root, 'changes')
        originals = root.nametowidget(menu.entrycget('Word 原稿', 'menu'))
        self.assertEqual([originals.entrycget(i, 'label') for i in range(4)], expected)
        self.assertEqual(menu.type('关于'), 'command')

    def test_derivations_open_exact_shipped_document(self):
        with patch('main.os.startfile') as launch:
            self.app.open_switching_power_supply_guide()
            self.assertEqual(Path(launch.call_args.args[0]).resolve(), resource_path(DERIVATIONS).resolve())

    def test_unit_simulation_center_opens_controller_handbook(self):
        import tkinter as tk
        from tkinter import ttk
        from help_library import CONTROLLER_MANUAL
        from system_workspace_ui import SystemWorkspace
        root = tk.Tk()
        self.addCleanup(root.destroy)
        shell = SystemWorkspace(root, recovery=False)
        shell.initialize()
        shell.open_unit(shell.project['units'][0]['id'])
        with patch('help_library.open_reader') as open_page:
            window = shell.calculator._open_simulation_center('tools')
            root.update()
            children = list(window.winfo_children())
            while children:
                widget = children.pop()
                if isinstance(widget, ttk.Button) and widget.cget('text') == '控制器参数手册':
                    self.assertTrue(widget.winfo_ismapped())
                    widget.invoke()
                    break
                children.extend(widget.winfo_children())
            open_page.assert_called_once_with(window, CONTROLLER_MANUAL.slug)
            shell.calculator._simulation_center.close()
        shell.back_to_architecture()

    def test_tree_unit_and_ldo_keep_the_same_help_button(self):
        import tkinter as tk
        from system_workspace_ui import SystemWorkspace
        root = tk.Tk()
        self.addCleanup(root.destroy)
        shell = SystemWorkspace(root, recovery=False)
        shell.initialize()
        root.geometry('1100x720')
        with patch('system_workspace_ui.open_reader') as launch:
            button = shell._help_button
            for mode in ('tree', 'switcher', 'ldo'):
                if mode == 'switcher':
                    shell.open_unit(shell.project['units'][0]['id'])
                elif mode == 'ldo':
                    shell.back_to_architecture()
                    shell.add_ldo()
                    shell.open_unit(shell.project['units'][-1]['id'])
                root.update()
                self.assertTrue(button.winfo_ismapped())
                self.assertLessEqual(button.winfo_rootx() + button.winfo_width(), root.winfo_rootx() + root.winfo_width())
                menu = root.nametowidget(root.cget('menu'))
                help_menu = root.nametowidget(menu.entrycget('帮助', 'menu'))
                self.assertEqual(help_menu.type('开关电源设计软件操作教程'), 'command')
                button.invoke()
                launch.assert_called_with(root)
                self.assertTrue(root.bind('<F1>'))

    def test_design_basis_opens_exact_shipped_document(self):
        with patch('main.os.startfile') as launch:
            self.app.open_auto_design_basis()
            self.assertEqual(Path(launch.call_args.args[0]).resolve(), resource_path(BASIS).resolve())

    def test_tutorial_opens_exact_shipped_document(self):
        with patch('main.os.startfile') as launch, patch('main.messagebox.showerror') as error:
            self.app.open_design_tutorial()
            self.assertEqual(Path(launch.call_args.args[0]).resolve(), resource_path(TUTORIAL).resolve())
            error.assert_not_called()

    def test_reference_still_opens(self):
        with patch('main.os.startfile') as launch:
            self.app.open_calculation_reference()
            self.assertEqual(Path(launch.call_args.args[0]).resolve(), resource_path(REFERENCE).resolve())

    def test_missing_tutorial_has_useful_error(self):
        with patch('main.os.path.isfile', return_value=False), patch('main.os.startfile') as launch, \
                patch('main.messagebox.showerror') as error:
            self.app.open_design_tutorial()
            launch.assert_not_called()
            self.assertIn(TUTORIAL, error.call_args.args[1])

    def test_missing_word_association_has_useful_error(self):
        with patch('main.os.startfile', side_effect=OSError('no association')), \
                patch('main.messagebox.showerror') as error:
            self.app.open_design_tutorial()
            self.assertIn('Word 或 WPS', error.call_args.args[1])

    def test_both_documents_are_bundled_without_build_scripts(self):
        from runpy import run_path
        DATA = run_path(str(ROOT/'packaging/bundle_common.py'))['DATA']
        for name in (REFERENCE, DERIVATIONS, TUTORIAL, BASIS):
            self.assertIn((str(resource_path(name)), '.'), DATA)
        self.assertFalse(any('tutorials' in source and not source.endswith('.docx') for source, _ in DATA))


if __name__ == '__main__':
    unittest.main(verbosity=2)
