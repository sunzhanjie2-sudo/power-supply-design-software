"""Numerical equivalence, failure isolation and the headless comparison contract."""
from copy import deepcopy
import importlib.util
import json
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

from calculation_scheduler import CalculationCancelled
from component_management import evaluate_components
from design_api import evaluate_variants, variant_spec
from design_engine import service, variants
from loop_acceptance import phase_margin_for_acceptance


def example(name='40W_CCM_3OUT_FLYBACK'):
    return json.loads((ROOT/'examples'/(name+'.json')).read_text('utf-8-sig'))


def change(name, **values):
    return dict(id=name, changes=values)


class ComparisonChecks(unittest.TestCase):
    def test_independent_raw_edits_match_full_service(self):
        spec = example()
        old = deepcopy(spec)
        caps = {'outputs.1.output_capacitors.0.C': 330e-6, 'outputs.1.output_capacitors.0.ESR': .021}
        edits = [change('gate', Rs_on=4.7), change('comp', KP=3600), change('cap', **caps)]
        raw = [deepcopy(spec) for _ in range(4)]
        raw[1]['Rs_on'] = 4.7
        raw[2]['KP'] = 3600.
        raw[3]['outputs'][1]['output_capacitors'][0].update(C=330e-6, ESR=.021)
        results = evaluate_variants(spec, edits)
        self.assertTrue(results['ok'], results)
        self.assertEqual(spec, old)
        self.assertEqual(variant_spec(spec, caps), raw[3])
        self.assertEqual([r['id'] for r in results['results']], ['base','gate','comp','cap'])
        for row, candidate in zip(results['results'], raw):
            self.assertNotIn('reused_from', row)
            full = service.calculate(candidate, analysis='endpoints', include_cross_regulation=False)
            self.assertEqual(len(row['cases']), 2)
            for summary, case in zip(row['cases'], full.runtime_bundle()['cases']):
                r = case['result']
                self.assertEqual(summary['id'], case['id'])
                self.assertEqual(summary['loss_W'], r['P_total'])
                self.assertEqual(summary['efficiency'], r['eta'])
                self.assertEqual(summary['switch_peak_A'], r['op']['I_sw_pk'])
                self.assertEqual(summary['switch_voltage_V'], r['op']['V_sw_max'])
                self.assertEqual(summary['min_pm_deg'], phase_margin_for_acceptance(r['loop']))
                self.assertEqual(summary['undefined'], [c['id'] for c in case['checks'] if c['state']=='undefined'])
                for i, out in enumerate(summary['outputs']):
                    self.assertEqual(out['voltage_V'], r['op']['output_ops'][i]['V_out'])
                    self.assertEqual(out['ripple_V'], r['acceptance_ports']['values'][f'out{i+1}_ripple']['value'])
            self.assertEqual(row['endpoint_extremes']['min_pm_deg']['value'],
                             min(c['min_pm_deg'] for c in row['cases']))
        text = json.dumps(results, ensure_ascii=False, allow_nan=False)
        for field in ('"wf"', '"traces"', '"coupled_solution"', '"source_hashes"'):
            self.assertNotIn(field, text)

    def test_discovery_has_only_active_inputs_and_never_solves(self):
        with patch.object(variants, '_solve', side_effect=AssertionError):
            def paths(name):
                return {r['path'] for r in evaluate_variants(example(name), [])['parameters']}
            ccm = paths('40W_CCM_3OUT_FLYBACK')
            self.assertIn('outputs.1.output_capacitors.0.C', ccm)
            self.assertIn('KP', ccm)
            self.assertFalse(ccm & {'C_out','output_capacitors.0.C','fz2','outputs.1.V_out','K'})
            self.assertNotIn('KP', paths('96W_BUCK_COT_4PH'))
            self.assertNotIn('KP', paths('300W_LLC_HALF_HHC'))
            psr = paths('MP6005_PSR_FLYBACK')
            self.assertNotIn('KP', psr)
            self.assertIn('psr_Ccomp', psr)
            self.assertNotIn('output_capacitors.0.C', paths('24W_BUCK_CAP_IMPEDANCE'))

    def test_duplicate_reuse_is_local_and_mutable_results_are_isolated(self):
        spec = example()
        edits = [change('same', Rds_on=.05), change('a', Rds_on=.04), change('b', Rds_on=.04)]
        with patch.object(variants, '_solve', wraps=variants._solve) as solve:
            out = evaluate_variants(spec, edits)
            self.assertEqual(solve.call_count, 2)
            a,b,c,d = out['results']
            self.assertEqual((b['reused_from'],d['reused_from']), ('base','a'))
            b['cases'][0]['outputs'].clear()
            self.assertEqual(len(a['cases'][0]['outputs']), 3)
            d['endpoint_extremes']['loss_W'].clear()
            self.assertIn('value', c['endpoint_extremes']['loss_W'])
            evaluate_variants(spec, edits[:1])
            self.assertEqual(solve.call_count, 3)

    def test_invalid_candidates_are_local_and_not_echoed_as_nan(self):
        bad = [change('base', L=1), None, change('typo', Rds_onn=.01),
               change('duplicate', Rds_on=-1), change('duplicate', Rds_on=.04),
               change('bool', Rds_on=True), change('nan', Rds_on=float('nan')),
               change('mirror', C_out=3e-4), change('empty'),
               change('hidden', **{'outputs.-1.output_capacitors.0.C':1}),
               dict(id='extra', changes={'KP':1}, extra=2)]
        out = evaluate_variants(example(), bad + [change('good', Rds_on=.03)])
        self.assertFalse(out['ok'])
        self.assertEqual([r['status'] for r in out['results']], ['completed']+['invalid']*len(bad)+['completed'])
        self.assertEqual(out['results'][3]['issues'][0]['field'], 'Rds_onn')
        json.dumps(out, allow_nan=False)
        self.assertEqual(evaluate_variants({'V_im':10}, [])['error'], 'invalid_spec')
        self.assertEqual(evaluate_variants({}, [None]*33)['error'], 'invalid_batch')

    def test_solver_failure_is_never_reused_or_marked_complete(self):
        spec = dict(topology='BOOST', V_in=12., V_out=5.)
        with patch.object(variants, '_solve', wraps=variants._solve) as solve:
            out = evaluate_variants(spec, [change('bad1', Rds_on=.04), change('bad2', Rds_on=.04)])
        self.assertFalse(out['ok'])
        self.assertEqual(solve.call_count, 3)
        for row in out['results']:
            self.assertEqual(row['status'], 'incomplete')
            self.assertTrue(row['cases'][0]['error'])
            self.assertNotIn('endpoint_extremes', row)

    def test_no_valid_pm_never_substitutes_the_other_endpoint(self):
        p = service._parameters(example())
        bundle = service.prepare_endpoint_bundle(p, include_efficiency=False, include_cross_regulation=False)
        bundle['cases'][1]['result']['loop']['model']['margin_review_reason'] = '需复核'
        with patch.object(variants,'prepare_endpoint_bundle',return_value=bundle):
            data = variants._solve(p)
        self.assertIsNone(data['endpoint_extremes']['min_pm_deg'])
        self.assertEqual(data['cases'][1]['pm_note'], '需复核')

    def test_cancel_propagates_and_resets(self):
        with self.assertRaises(CalculationCancelled):
            evaluate_variants(example(), [], cancelled=lambda:True)
        with patch.object(variants, '_solve', side_effect=CalculationCancelled):
            with self.assertRaises(CalculationCancelled):
                evaluate_variants(example(), [change('gate', Rs_on=2.)])
        self.assertTrue(evaluate_variants(example(), [])['ok'])

    def test_legacy_scalar_bank_and_rcd_alias(self):
        spec = dict(topology='BUCK', C_out=200e-6, __note='retain')
        updated = variant_spec(spec, {'output_capacitors.0.C':330e-6})
        self.assertEqual(updated['output_capacitors'][0]['C'], 330e-6)
        self.assertEqual(updated['__note'], 'retain')
        self.assertNotIn('output_capacitors', spec)
        p = example('MP6005_PSR_FLYBACK')
        p['rcd_K'] = .98
        self.assertEqual(service._parameters(variant_spec(p, {'K':.97}))['K'], .97)

    def test_stress_checks_equal_full_bom_without_reading_vendor_evidence(self):
        for name in ('40W_CCM_3OUT_FLYBACK','90W_QR_L6565_252_442V_REFERENCE',
                     '300W_LLC_HALF_HHC','24W_BUCK_VM_TPS40200','96W_BUCK_COT_4PH'):
            with self.subTest(name=name), patch('model_credibility.grades', wraps=__import__('model_credibility').grades) as grades:
                bundle = service.calculate(example(name), analysis='endpoints',include_cross_regulation=False).runtime_bundle()
                grades.assert_not_called()
                for case in bundle['cases']:
                    p, r = case['p'], case['result']
                    full = evaluate_components(p, r)
                    light = evaluate_components(p, r, checks_only=True)
                    self.assertEqual(light['checks'], full['checks'])
                self.assertEqual(grades.call_count, 2)

    def test_runtime_versions_only_cache_success_and_provenance_is_owned(self):
        service._runtime_version.cache_clear()
        self.addCleanup(service._runtime_version.cache_clear)
        with patch.object(service, 'version', side_effect=[service.PackageNotFoundError(), '1.2']) as version:
            with self.assertRaises(service.PackageNotFoundError):
                service._runtime_version('test')
            self.assertEqual(service._runtime_version('test'), '1.2')
            self.assertEqual(service._runtime_version('test'), '1.2')
            self.assertEqual(version.call_count, 2)
        a = service._provenance({})
        b = service._provenance({})
        self.assertEqual(a,b)
        a['packages'].clear()
        self.assertIn('numpy', b['packages'])

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'MCP is optional')
    def test_stdio_first_call_discovery_and_batch(self):
        # Importing mcp_server in-process preloads the scientific stack and
        # bypasses the Windows pipe reader. Exercise an actual cold child.
        import asyncio
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def check():
            server = StdioServerParameters(command=sys.executable,
                args=['-X','utf8',str(ROOT/'mcp_server.py')], cwd=str(ROOT))
            async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                self.assertIn('evaluate_variants', {t.name for t in (await session.list_tools()).tools})
                args = dict(spec_json=json.dumps(example()))
                listing = await session.call_tool('evaluate_variants', args)
                self.assertFalse(listing.isError)
                paths = {r['path'] for r in json.loads(listing.content[0].text)['parameters']}
                self.assertIn('Rs_on', paths)
                args['variants_json'] = json.dumps([change('gate', Rs_on=4.7)])
                result = await session.call_tool('evaluate_variants', args)
                self.assertFalse(result.isError)
                payload = json.loads(result.content[0].text)
                self.assertTrue(payload['ok'])
                self.assertEqual([r['id'] for r in payload['results']], ['base','gate'])
        asyncio.run(asyncio.wait_for(check(), timeout=60))

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'MCP is optional')
    def test_mcp_matches_python_and_handles_invalid_json(self):
        import mcp_server
        s = example()
        changes = [change('gate', Rs_on=4.7)]
        out = json.loads(mcp_server.evaluate_variants(json.dumps(s), json.dumps(changes)))
        self.assertEqual(out, evaluate_variants(s, changes))
        self.assertEqual(json.loads(mcp_server.evaluate_variants('bad'))['error'], 'invalid_json')

    def test_cli_outputs_structured_data_and_preserves_projects(self):
        with tempfile.TemporaryDirectory() as name:
            spec = ROOT/'examples/40W_CCM_3OUT_FLYBACK.json'
            edits, out = Path(name)/'edits.json', Path(name)/'result.json'
            edits.write_text(json.dumps([change('a', Rs_on=4.7),change('bad', typo=3)]), encoding='utf-8')
            args = [sys.executable,'-X','utf8',str(ROOT/'cli.py'),'variants','--spec',str(spec),'--variants',str(edits)]
            r = subprocess.run(args+['--out',str(out)],cwd=ROOT,capture_output=True,timeout=60)
            self.assertEqual(r.returncode,2,r.stderr)
            self.assertEqual(json.loads(out.read_bytes())['results'][1]['status'],'completed')
            before = edits.read_bytes()
            r = subprocess.run(args+['--out',str(edits)],cwd=ROOT,capture_output=True,timeout=60)
            self.assertEqual(r.returncode,2,r.stderr)
            self.assertEqual(json.loads(r.stdout)['error'],'io_error')
            self.assertEqual(before,edits.read_bytes())


if __name__ == '__main__':
    unittest.main()
