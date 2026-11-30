"""Stress inputs stay opt-in and preserve existing simulation defaults."""
from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engineering_acceptance import input_fingerprint
from parasitics import effective_parameters, normalize, resolved
from switching_stress_ui import _DevicePage, _diagnostic_cases, _read_curve, open_editor


class SwitchingStressInputs(unittest.TestCase):
    def test_curve_config_alone_preserves_legacy_qr_capacitance(self):
        settings = normalize({'switching_stress': {'enabled': True}})
        self.assertNotIn('mode', settings)
        p = dict(topology='QR-FLYBACK', Coss=140e-12, spice_config={'qr_cds_pf': 470}, parasitic_config=settings)
        self.assertEqual(effective_parameters(p)['Coss'], 140e-12)
        self.assertEqual(resolved(p)['coss'], 470e-12)
        self.assertTrue(resolved(p)['switching_stress']['enabled'])

    def test_input_identity_invalidates_old_diagnostic(self):
        spec = dict(topology='QR-FLYBACK', V_in=300)
        row = dict(ref='Q1', prediction={}, observed={}, comparison={})
        evidence = dict(input_fingerprint=input_fingerprint(spec), evidence=dict(
            cases=[dict(voltage=300, fault_test=False, switching_stress={'rows': [row]})]))
        self.assertEqual(_diagnostic_cases(spec, None, evidence, None)[0], [(300, row)])
        rows, summary = _diagnostic_cases(dict(spec, V_in=350), None, evidence, None)
        self.assertEqual(rows, [])
        self.assertIn('不匹配', summary)

    def test_curve_columns_are_volts_and_picofarads(self):
        self.assertEqual(_read_curve('0, 200\n100, 50'), [[0., 200e-12], [100., 50e-12]])
        with self.assertRaises(ValueError):
            _read_curve('0, 200\n100')

    def test_qr_editor_creates_routable_device_pages(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        app = type('EditorHost', (), {})()
        app.root = root
        app._parasitic_config = {}
        app.get_params = Mock(return_value=dict(topology='QR-FLYBACK', outputs=[{}, {}]))
        dialog = open_editor(app)
        self.assertIs(dialog, open_editor(app))
        tabs = next(child for child in dialog.winfo_children() if isinstance(child, ttk.Notebook))
        self.assertEqual([tabs.tab(tab, 'text') for tab in tabs.tabs()], ['Q1', 'D_O1', 'D_O2'])
        page = _DevicePage(tk.Frame(root), 'D_O1', dict(part_number='SiC', source='datasheet'), {}, {})
        page.curve.insert('1.0', '0,200\n200,40')
        page.fields['qrr_C'].set('0')
        calc, vendor = page.read()
        self.assertEqual(calc['qrr_C'], 0.)
        self.assertIsNone(vendor)

    def test_vendor_junction_page_can_save_without_datasheet_curve(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        library = dict(path='device.lib', subcircuit='SIC', pins=['A', 'K'],
                       manufacturer='ST', part_number='SiC', source_url='https://www.st.com/',
                       sha256='a'*64)
        page = _DevicePage(tk.Frame(root), 'D_O1', dict(part_number='SiC'), library, {})
        page.capacitance_source.set('原厂结模型')
        calc, vendor = page.read()
        self.assertEqual(calc['capacitance_source'], 'vendor_junction')
        self.assertNotIn('capacitance_curve', calc)
        self.assertEqual(vendor['sha256'], library['sha256'])

        page._clear_library()
        with self.assertRaisesRegex(ValueError, '原厂结模型需要绑定'):
            page.read()


if __name__ == '__main__':
    unittest.main()
