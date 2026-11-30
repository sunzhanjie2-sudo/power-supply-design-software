"""Real Word/Excel authoring consumes one prepared engineering snapshot."""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
from zipfile import ZipFile
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
from design_engine.service import calculate, export_report


class ReportServiceChecks(unittest.TestCase):
    def test_real_exports_do_not_recalculate_or_mutate_the_run(self):
        spec = json.loads((ROOT/'examples/40W_CCM_FLYBACK.json').read_text(encoding='utf-8'))
        spec.update(V_in_min=24., V_in_max=40., input_voltage_case='max')
        run = calculate(spec, analysis='endpoints', include_efficiency=True, include_cross_regulation=False)
        identity = run.to_dict()['snapshot_id']
        # Import authoring libraries before patching their legacy fallbacks.
        import report_docx
        import report_xlsx
        from docx import Document
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch('loss_model.compute_design') as compute, \
                 patch('report_docx.compute_design') as fallback, \
                 patch('report_docx.loop_data') as loop, \
                 patch('design_checks.check_catalog') as checks:
                for suffix in ('.docx', '.xlsx', '.html'):
                    name = 'QA <script>工程</script>' if suffix == '.html' else None
                    result = export_report(run, folder/('design' + suffix), power_supply_name=name)
                    self.assertEqual(result['successful_cases'], 2)
                    self.assertFalse(result['incomplete'])
                compute.assert_not_called()
                fallback.assert_not_called()
                loop.assert_not_called()
                checks.assert_not_called()
            document = Document(folder/'design.docx')
            text = '\n'.join(paragraph.text for paragraph in document.paragraphs)
            combined=text+'\n'+'\n'.join(c.text for t in document.tables for r in t.rows for c in r.cells)
            self.assertIn('Vinmin', combined)
            self.assertIn('Vinmax', combined)
            self.assertIn('需求与共同硬件',text)
            self.assertGreater(len(document.inline_shapes), 5)
            with ZipFile(folder/'design.xlsx') as archive:
                self.assertIsNone(archive.testzip())
                sheets = ET.fromstring(archive.read('xl/workbook.xml')).findall('{*}sheets/{*}sheet')
                self.assertGreater(len(sheets), 5)
                self.assertGreater(len([name for name in archive.namelist() if name.startswith('xl/media/')]), 5)
            page = (folder/'design.html').read_text(encoding='utf-8')
            self.assertIn('评审结论', page)
            self.assertIn('需求与共同硬件', page)
            self.assertIn('data:image/png;base64,', page)
            self.assertIn('QA &lt;script&gt;工程&lt;/script&gt;设计报告', page)
            self.assertIn('<math ', page)
            self.assertNotRegex(page, r'<(?:img|script)\b[^>]*\bsrc=["\'](?!data:)')
            chart_json = re.search(r'<script id="chart-data" type="application/json">(.*?)</script>', page)[1]
            charts = json.loads(chart_json)['views']
            self.assertEqual(set(charts['bode-phase']['traces']), {'Vinmin', 'Vinmax'})
            bundle = run.runtime_bundle()
            for case in bundle['cases']:
                trace = charts['bode-phase']['traces'][case['id']]
                self.assertEqual(trace['y'], case['result']['loop']['phases'][2].tolist())
        self.assertEqual(run.to_dict()['snapshot_id'], identity)

    def test_desktop_preparation_uses_the_shared_service(self):
        import main
        marker = object()
        cancel = lambda: False
        for topology in ('FLYBACK', 'LLC'):
            with patch('design_engine.service.prepare_endpoint_bundle', return_value=marker) as prepare:
                parameters = {'V_in': 30, 'topology': topology}
                self.assertIs(main._calculate_input_report(dict(p=parameters), cancel), marker)
                prepare.assert_called_once_with(parameters, cancelled=cancel, include_efficiency=topology!='LLC')

    def test_review_targets_are_frozen_before_preparation(self):
        import main
        app = main.PowerSupplyAnalyzer.__new__(main.PowerSupplyAnalyzer)
        app._engineering_acceptance = {}
        limits = {'outputs': {'1': {'ripple_pp': 0.12}}}
        app._tolerance_panel = Mock(external_limits=limits)
        app.params = {'target_eta': Mock(get=lambda: .95), 'pm_target': Mock(get=lambda: 70.)}
        app.get_param = lambda key: 1200.
        app._winding_config = lambda: dict(winding_config=dict(window_width=0., window_height=0.))
        original = dict(V_in=30., target_eta=.9, pm_target=60., fc_target=1000.)
        prepared = app._report_input_parameters(original)
        self.assertEqual(prepared['target_eta'], .95)
        self.assertEqual(prepared['pm_target'], 70.)
        self.assertEqual(prepared['fc_target'], 1200.)
        self.assertEqual(prepared['external_limits'], limits)
        self.assertIsNot(prepared['external_limits']['outputs'], limits['outputs'])
        self.assertEqual(original['target_eta'], .9)

    def test_changed_review_target_rejects_a_stale_report_without_mutation(self):
        import main
        spec = json.loads((ROOT/'examples/40W_CCM_FLYBACK.json').read_text(encoding='utf-8'))
        run = calculate(spec, analysis='endpoints', include_cross_regulation=False)
        bundle = run.runtime_bundle()
        app = main.PowerSupplyAnalyzer.__new__(main.PowerSupplyAnalyzer)
        app._engineering_acceptance = {}
        app._tolerance_panel = Mock(external_limits={})
        app._acceptance_evidence_reference = None
        app._acceptance_evidence_cache = None
        app._snapshot_valid = True
        app._last = {'p': bundle['base_spec']}
        app.root, app.status_var = Mock(), Mock()
        app.params = {'target_eta': Mock(get=lambda: .999),
                      'pm_target': Mock(get=lambda: bundle['base_spec']['pm_target'])}
        app.get_param = lambda key: bundle['base_spec'][key]
        app._winding_config = lambda: dict(winding_config=dict(window_width=0., window_height=0.))
        before = bundle['cases'][0]['p']['target_eta']
        with patch('main.tk.StringVar', return_value=Mock(get=lambda: 'Word 工程报告')), \
             patch('main.filedialog.asksaveasfilename', return_value='not_written.docx'), \
             patch('main.messagebox.showerror') as error, \
             patch('input_range_report.export_input_range_docx') as writer:
            app.export_report(recompute=False, range_result=bundle)
            writer.assert_not_called()
            error.assert_called_once()
            self.assertIn('已变化', error.call_args.args[1])
        self.assertEqual(bundle['cases'][0]['p']['target_eta'], before)

    def test_invalid_report_only_setting_does_not_escape_the_ui_callback(self):
        import main
        app = main.PowerSupplyAnalyzer.__new__(main.PowerSupplyAnalyzer)
        app._snapshot_valid, app._closing = True, False
        app._last = {'p': {}}
        app._export_after_calculation = True
        app._report_input_parameters = Mock(side_effect=ValueError('窗口宽度无效'))
        app._calculation_worker, app.status_var = Mock(), Mock()
        with patch('main.messagebox.showerror') as error:
            app._queue_report_efficiency_curve()
            error.assert_called_once_with('Export report', '窗口宽度无效')
        self.assertFalse(app._export_after_calculation)
        app._calculation_worker.submit.assert_not_called()

    def test_desktop_html_selection_handles_the_native_dialog_suffix(self):
        import main
        app = main.PowerSupplyAnalyzer.__new__(main.PowerSupplyAnalyzer)
        app._snapshot_valid = True
        spec = {'topology': 'BUCK', 'P_out': 24.}
        app._last = {'p': spec}
        app._tolerance_panel = Mock(external_limits={}, current_result=Mock(return_value=None))
        app._report_input_parameters = Mock(return_value=spec)
        app._acceptance_get_spice_evidence = Mock(return_value=None)
        app._comp_state = Mock(return_value={})
        app.mos_real_time = Mock(get=Mock(return_value=False))
        app.root, app.status_var = Mock(), Mock()
        bundle = dict(base_spec=spec, cases=[{'id':'Vinmin'}, {'id':'Vinmax'}])
        with tempfile.TemporaryDirectory() as temp:
            original = Path(temp) / '报告.docx'
            with patch('main.tk.StringVar', return_value=Mock(get=lambda:'HTML 交互报告')), \
                 patch('main.filedialog.asksaveasfilename', return_value=str(original)), \
                 patch('main.messagebox.showinfo') as info, patch('main.messagebox.showerror') as error, \
                 patch('report_html.export_input_range_html', return_value=dict(
                     failed_cases=[], chart_count=5, figure_count=5, check_count=2, incomplete=False)) as writer:
                app.export_report(recompute=False, range_result=bundle)
                error.assert_not_called()
                self.assertEqual(writer.call_args.args[0], str(original.with_suffix('.html')))
                self.assertIn('双击 HTML', info.call_args.args[1])


if __name__ == '__main__':
    unittest.main(verbosity=2)
