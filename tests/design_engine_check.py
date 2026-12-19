"""Service contracts, ownership, cancellation, baseline and legacy parity."""
import copy
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
import numpy as np
from engine_baseline_cases import CASES, case_spec, metrics
from design_engine.contracts import content_hash
from design_engine.catalog import parameter_catalog, specification_schema
from design_engine.contracts import json_value
from design_engine.service import (calculate, calculate_parameters, read_snapshot,
                                  restore_report_bundle, validate_spec, SpecValidationError,
                                  export_report)
from design_api import load_spec, run_design, run_input_endpoints
from calculation_scheduler import CalculationCancelled
from power_stage import DEFAULT_PARAMS


class ContractChecks(unittest.TestCase):
    def test_import_is_lightweight_and_gui_free(self):
        code = "import sys, design_engine.service, design_engine.catalog; assert not {'tkinter','main','numpy','scipy','control','matplotlib','docx','openpyxl'} & set(sys.modules)"
        subprocess.run([sys.executable, '-c', code], cwd=ROOT, check=True, capture_output=True)

    def test_real_calculation_does_not_import_the_desktop_or_tk(self):
        code = "import sys; from design_engine.service import calculate; r=calculate({}); assert r.to_dict(include_details=False)['ok']; assert not {'tkinter','main'} & set(sys.modules)"
        subprocess.run([sys.executable, '-c', code], cwd=ROOT, check=True, capture_output=True)

    def test_catalogue_covers_existing_defaults_without_aliasing(self):
        rows = parameter_catalog()
        self.assertEqual(len(rows), len({row['name'] for row in rows}))
        self.assertTrue(set(DEFAULT_PARAMS) <= {row['name'] for row in rows})
        next(row for row in rows if row['name'] == 'coupling_config')['default']['enabled'] = True
        self.assertFalse(DEFAULT_PARAMS['coupling_config']['enabled'])
        with self.assertRaises(ValueError):
            parameter_catalog('NONEXISTENT')

    def test_catalogue_units_keep_percent_as_stored_ratio(self):
        row = next(row for row in parameter_catalog() if row['name'] == 'eta_guess')
        self.assertEqual((row['unit'], row['display_unit'], row['display_factor']), ('', '%', 100))

    def test_schema_is_valid_and_accepts_existing_examples(self):
        from jsonschema import Draft202012Validator, ValidationError
        schema = specification_schema()
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        for name in CASES:
            with self.subTest(name=name):
                validator.validate(case_spec(name))
        with self.assertRaises(ValidationError):
            validator.validate({'V_im': 30})

    def test_input_validation_never_solves_converter(self):
        with patch('loss_model.compute_design', side_effect=AssertionError('unexpected solve')):
            self.assertTrue(validate_spec(case_spec(CASES[0]))['ok'])

    def test_invalid_input_issues_are_structured(self):
        for changes in (dict(V_in=True), dict(V_in='bad'), dict(eta_guess=0), dict(V_in=float('nan')),
                        dict(output_capacitors=None, C_out=[]), dict(output_capacitors=[]),
                        dict(unknown_parameter=1),
                        dict(custom_core={'Ae': float('nan')}, core_choice='auto')):
            with self.subTest(changes=changes):
                outcome = validate_spec(dict(case_spec(CASES[0]), **changes))
                self.assertFalse(outcome['ok'])
                self.assertTrue(outcome['issues'])
                self.assertTrue({'field', 'code', 'message'} <= outcome['issues'][0].keys())
        with self.assertRaises(SpecValidationError):
            calculate([])

    def test_explicit_bank_projects_over_stale_legacy_scalar(self):
        # Exercise both input paths independently of the example's saved bank.
        bank = [dict(C=84e-6, ESR=.01, ESL=2e-9)]
        outcome = validate_spec(dict(case_spec(CASES[0]), output_capacitors=bank, C_out=[]))
        self.assertTrue(outcome['ok'], outcome['issues'])
        self.assertEqual(outcome['spec']['C_out'], bank[0]['C'])
        self.assertEqual(outcome['spec']['output_capacitors'], bank)

    def test_json_is_strict_and_preserves_explicit_nonfinite_diagnostics(self):
        diagnostics = []
        value = json_value(dict(x=np.array([1., np.inf, np.nan]), c=2+3j), diagnostics)
        json.dumps(value, allow_nan=False)
        self.assertEqual(value['x'], [1., None, None])
        self.assertEqual(value['c'], dict(real=2., imag=3.))
        self.assertEqual([row['path'] for row in diagnostics], ['$.x[1]', '$.x[2]'])
        with self.assertRaises(TypeError):
            json_value(object())

    def test_old_defaults_and_input_curves_are_owned(self):
        a = load_spec({})
        a['custom_core']['name'] = 'changed'
        self.assertNotIn('name', load_spec({})['custom_core'])


class CalculationChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = {name: calculate(case_spec(name)) for name in CASES}
        cls.expected = json.loads((ROOT/'tests/fixtures/engine_baseline_20261022.json').read_text(encoding='utf-8'))
        cls.reference = json.loads((ROOT/'tests/fixtures/engine_baseline_20261219.json').read_bytes())
        cls.ranged_spec = dict(case_spec(CASES[0]), V_in_min=24., V_in_max=40., input_voltage_case='max')
        cls.range_run = calculate(cls.ranged_spec, analysis='endpoints', include_cross_regulation=False)

    def test_pre_refactor_numerical_baselines(self):
        # The October inputs and model predate today's winding, purchased
        # inductor and capacitor-bank models. Keep that file immutable, audit
        # every divergence, and test each quantity against the pre-change run.
        self.assertEqual(content_hash(self.expected), self.reference['legacy_digest'])
        for name, run in self.runs.items():
            case = run.runtime_bundle()['cases'][0]
            actual = metrics(dict(res=case['result'], op=case['result']['op'], wf=case['result']['wf']))
            ref = self.reference['cases'][name]
            self.assertEqual(content_hash(case_spec(name)), ref['spec_id'])
            self.assertEqual(set(actual), set(self.expected[name]))
            drift = []
            for key, old in self.expected[name].items():
                same = (math.isclose(actual[key], old, rel_tol=2e-9, abs_tol=1e-11)
                        if type(old) is float and actual[key] is not None else actual[key] == old)
                if not same:
                    drift.append(key)
                expected = ref['selected'][key]
                with self.subTest(name=name, metric=key):
                    if isinstance(expected, (int, float)):
                        self.assertTrue(math.isclose(actual[key], expected, rel_tol=2e-9, abs_tol=1e-11),
                                        (actual[key], expected))
                    else:
                        self.assertEqual(actual[key], expected)
            self.assertEqual(drift, ref['changed_since_20261022'], name)

    def test_legacy_api_and_service_match(self):
        for name, run in self.runs.items():
            with self.subTest(name=name):
                legacy = run_design(case_spec(name))
                shared = run.legacy_report()
                self.assertEqual(legacy['operating_point'], shared['operating_point'])
                self.assertEqual(legacy['losses'], shared['losses'])
                self.assertEqual(legacy['checks'], shared['checks'])

    def test_selected_endpoint_and_full_range_share_hardware_and_values(self):
        selected = calculate(self.ranged_spec)
        full = self.range_run.runtime_bundle()
        self.assertEqual(selected.runtime_bundle()['hardware'], full['hardware'])
        self.assertEqual(selected.legacy_report()['losses'], self.range_run.reports()[1]['report']['losses'])
        self.assertNotEqual(full['cases'][0]['result']['op']['D'], full['cases'][1]['result']['op']['D'])

    def test_legacy_endpoint_report_shape_and_values(self):
        old = run_input_endpoints(self.ranged_spec)
        new = self.range_run.legacy_endpoints()
        self.assertEqual(old['hardware'], new['hardware'])
        self.assertEqual([c['report']['losses'] for c in old['cases']],
                         [c['report']['losses'] for c in new['cases']])

    def test_reading_summaries_and_snapshots_never_recalculates(self):
        run = self.runs[CASES[0]]
        with patch('loss_model.compute_design', side_effect=AssertionError('unexpected solve')), \
             patch('loop_tuning.analyze_loop', side_effect=AssertionError('unexpected loop analysis')):
            self.assertTrue(run.reports()[0]['report']['ok'])
            self.assertTrue(run.to_dict()['ok'])

    def test_caller_and_snapshot_mutations_are_isolated(self):
        spec = copy.deepcopy(self.ranged_spec)
        saved = copy.deepcopy(spec)
        run = calculate(spec)
        self.assertEqual(spec, saved)
        snapshot = run.to_dict()
        original = snapshot['spec']['V_in']
        spec['V_in'] = 999
        snapshot['spec']['V_in'] = 888
        bundle = run.runtime_bundle()
        bundle['cases'][0]['p']['V_in'] = 777
        self.assertEqual(run.to_dict()['spec']['V_in'], original)

    def test_strict_serialization_for_all_cases_and_deterministic_identity(self):
        for name, run in self.runs.items():
            with self.subTest(name=name):
                a, b = run.to_dict(), run.to_dict()
                json.dumps(a, allow_nan=False)
                self.assertEqual(a['snapshot_id'], b['snapshot_id'])
                self.assertEqual(a['provenance']['model_version'], self.reference['model'])
                self.assertEqual(len(a['provenance']['code_fingerprint']), 64)
                self.assertNotIn('models', a['cases'][0])

    def test_saved_audit_snapshot_verifies_content_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'设计快照.json'
            identity = self.range_run.save(path)
            payload = read_snapshot(path)
            self.assertEqual(payload['snapshot_id'], identity)
            payload['spec']['V_in'] += 1
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '哈希'):
                read_snapshot(path)

    def test_cancel_is_never_reported_as_valid_design(self):
        for mode in ('selected', 'endpoints'):
            with self.subTest(mode=mode), self.assertRaises(CalculationCancelled):
                calculate(self.ranged_spec, analysis=mode, cancelled=lambda: True)
        with patch('design_engine.service.calculate_parameters', side_effect=CalculationCancelled()):
            with self.assertRaises(CalculationCancelled):
                run_design(self.ranged_spec)

    def test_invalid_analysis_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate(self.ranged_spec, analysis='all')

    def test_export_requires_prepared_endpoint_efficiency_data(self):
        with self.assertRaisesRegex(ValueError, 'endpoints'):
            export_report(self.runs[CASES[0]], 'unused.xlsx')
        with self.assertRaisesRegex(ValueError, '效率扫描'):
            export_report(self.range_run, 'unused.xlsx')

    def test_mcp_new_contract_tools_smoke(self):
        from importlib.util import find_spec
        if find_spec('mcp') is None:
            self.skipTest('optional MCP transport not installed')
        import mcp_server
        outcome = json.loads(mcp_server.validate_spec(json.dumps(self.ranged_spec)))
        self.assertTrue(outcome['ok'])
        self.assertEqual(json.loads(mcp_server.parameter_schema())['type'], 'object')
        snapshot = json.loads(mcp_server.design_snapshot(json.dumps(case_spec(CASES[0]))))
        self.assertTrue(snapshot['ok'])
        self.assertIsNone(snapshot['cases'][0]['result'])
        self.assertIn('operating_point', snapshot['cases'][0]['summary'])

    def test_internal_solver_traces_are_not_duplicated_in_wire_results(self):
        run = self.runs['3_OUTPUT_COUPLED_FLYBACK.json']
        full = run.to_dict()
        self.assertNotIn('coupled_solution', json.dumps(full))
        self.assertIn('wf', full['cases'][0]['result'])
        compact = run.to_dict(include_waveforms=False, include_details=False)
        self.assertIsNone(compact['cases'][0]['result'])
        self.assertLess(len(json.dumps(compact)), len(json.dumps(full)))


class ReportSnapshotChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = case_spec('3_OUTPUT_COUPLED_FLYBACK.json')
        run = calculate(cls.spec, analysis='endpoints',
                        include_cross_regulation=False, include_efficiency=True)
        cls.live = run.runtime_bundle()
        cls.payload = json.loads(json.dumps(run.to_dict(), allow_nan=False))

    def test_restores_recorded_waveforms_and_complex_responses_without_solving(self):
        from report_architecture import report_cases
        with patch('loss_model.compute_design', side_effect=AssertionError('unexpected solve')), \
             patch('loop_tuning.analyze_loop', side_effect=AssertionError('unexpected loop analysis')):
            restored = restore_report_bundle(self.payload)
        self.assertEqual(len(report_cases(restored)), 1)
        live, saved = self.live['cases'][0], restored['cases'][0]
        self.assertEqual(saved['checks'], live['checks'])
        self.assertEqual(json_value(saved['efficiency_curve']), json_value(live['efficiency_curve']))
        self.assertEqual(restored['hardware'], json_value(self.live['hardware']))
        self.assertEqual(saved['p']['_fixed_transformer'], restored['hardware']['transformer'])
        self.assertNotIn('coupled_solution', saved['result']['op'])
        for key in ('t', 'i_sw', 'vout_ripple'):
            np.testing.assert_array_equal(saved['result']['wf'][key], live['result']['wf'][key])
        np.testing.assert_array_equal(saved['result']['loop']['gains'], live['result']['loop']['gains'])
        np.testing.assert_array_equal(saved['result']['loop']['multi_output']['load'],
                                      live['result']['loop']['multi_output']['load'])
        saved['result']['wf']['i_sw'][0] = -99.
        self.assertNotEqual(self.payload['cases'][0]['result']['wf']['i_sw'][0], -99.)

    def test_rejects_summary_only_missing_curve_and_mismatched_timebase(self):
        for mode, message in (('summary', '计算明细'), ('efficiency', '效率扫描'),
                              ('waveforms', '与时间轴不一致')):
            payload = copy.deepcopy(self.payload)
            if mode == 'summary':
                payload['options']['include_details'] = False
            elif mode == 'efficiency':
                payload['cases'][0]['efficiency_curve'] = None
            else:
                payload['cases'][0]['result']['wf']['i_sw'].pop()
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, message):
                restore_report_bundle(payload)

    def test_distinct_mos_events_at_the_same_voltage_stay_separate(self):
        from mos_manual import normalize_events
        from report_architecture import report_cases
        spec = case_spec('40W_CCM_FLYBACK.json')
        events = normalize_events(None, spec)
        events['max']['off']['Vgp'] += .2
        spec.update(mos_manual_events=events, mos_miller_mode='manual')
        run = calculate(spec, analysis='endpoints',
                        include_cross_regulation=False, include_efficiency=True)
        cases = report_cases(restore_report_bundle(run.to_dict()))
        self.assertEqual([case['id'] for case in cases], ['Vinmin', 'Vinmax'])
        self.assertEqual(cases[0]['voltage'], cases[1]['voltage'])
        self.assertNotEqual(cases[0]['result']['semi']['switch']['gate']['Vgp_off'],
                            cases[1]['result']['semi']['switch']['gate']['Vgp_off'])

    def test_different_saved_loop_and_failed_endpoint_stay_visible(self):
        from report_architecture import report_cases
        payload = copy.deepcopy(self.payload)
        payload['cases'][1]['result']['loop']['phases'][0][0] += 1.
        self.assertEqual(len(report_cases(restore_report_bundle(payload))), 2)
        payload['cases'][1].update(error='归档工况求解失败', result=None)
        cases = report_cases(restore_report_bundle(payload))
        self.assertEqual(len(cases), 2)
        self.assertEqual(cases[1]['error'], '归档工况求解失败')
        self.assertIsNone(cases[1]['result'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
