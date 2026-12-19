"""MP6005 sampled-return regression against independent switched-circuit FRA."""
import copy
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from design_api import autotune_loop, load_spec
from design_engine.service import calculate_parameters
from plants import build_loop_models
from psr_loop import _sampling_window
from loop_acceptance import phase_margin_for_acceptance


class SampledPSRChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = json.loads((ROOT/'examples/MP6005_PSR_FLYBACK.json').read_text(encoding='utf-8'))
        cls.spec = spec
        cls.p = load_spec(spec)
        cls.case = cls.calculate(cls.p)

    @staticmethod
    def calculate(p):
        return calculate_parameters(p, analysis='endpoints', include_loop=True,
                                    include_cross_regulation=False).runtime_bundle()['cases'][0]

    def test_endpoint_against_both_injection_amplitudes(self):
        case = self.case
        self.assertFalse(case['error'] or case['loop_error'])
        loop = case['result']['loop']
        # Independent 30 V, 28/8/4 W, 250 kHz switching decks, 14 tones.
        for fc, pm in ((1083.052, 83.194), (1084.473, 81.741)):
            self.assertAlmostEqual(loop['fc']/fc, 1, delta=.02)
            self.assertAlmostEqual(loop['min_pm'], pm, delta=3.)
        self.assertEqual(loop['model']['kind'], 'mp6005-sampled-winding')
        self.assertTrue(loop['closed_loop_stable'])
        self.assertLess(loop['model']['inner_spectral_radius'], 1.)
        self.assertGreater(loop['model']['sample_fraction'], loop['model']['duty'])
        self.assertEqual(len(loop['all_crosses']), 1)

    def test_auto_wire_near_end_of_conduction_refines_derivative(self):
        spec = copy.deepcopy(self.spec)
        for rail in spec['outputs']:
            rail['d_wire_s'] = 0
        case = self.calculate(load_spec(spec))
        self.assertFalse(case['error'] or case['loop_error'])
        model = case['result']['loop']['model']
        self.assertLess(model['derivative_step'], 1e-5)
        self.assertLessEqual(model['derivative_error'], .03)
        self.assertAlmostEqual(case['result']['loop']['fc'], 1084.385, delta=.05)

    def test_auxiliary_phase_and_distinct_physical_ports(self):
        plant = self.case['models'][0]
        freq = 2j*np.pi*1000
        ports = plant._psr_ports(freq, squeeze=False)[:,0]
        self.assertAlmostEqual(np.angle(plant(freq)/ports[0], deg=True), 21.074, delta=1.5)
        multi = self.case['result']['loop']['multi_output']
        self.assertFalse(np.allclose(multi['reference'][0], multi['reference'][1]))
        self.assertIsNone(multi['load'])

    def test_off_reference_capacitance_and_legacy_representation(self):
        spec = copy.deepcopy(self.spec)
        spec['psr_sample_fraction'] = .835
        nominal = self.calculate(load_spec(spec))['models'][2]
        rail = spec['outputs'][1]
        for c in rail['output_capacitors']:
            c['C'] *= 2
        doubled = self.calculate(load_spec(spec))['models'][2]
        freq = 2j*np.pi*1000
        change = 20*np.log10(abs(doubled(freq)/nominal(freq)))
        self.assertAlmostEqual(change, -.962, delta=.25)
        p = load_spec(spec)
        for row in p['outputs']:
            cs = row.pop('output_capacitors')
            for i, cap in enumerate(cs):
                for name, key in [('C_out','C'),('Rc','ESR'),('ESL','ESL')]:
                    row[name+('2' if i else '')] = cap[key]
            row['cout2_enable'] = len(cs) == 2
        legacy = self.calculate(p)['models'][2]
        self.assertAlmostEqual(abs(legacy(freq)/doubled(freq)-1), 0., delta=1e-6)

    def test_sampling_during_switch_on_is_rejected(self):
        case = self.calculate(dict(self.p, psr_sample_fraction=.15))
        self.assertTrue(case['loop_error'])
        self.assertIn('采样', case['loop_error'])
        self.assertIsNone(case.get('models'))

    def test_sampling_tracks_only_contiguous_demagnetisation(self):
        # Clamp commutation precedes two contiguous secondary states, then there is an idle gap.
        segs = [SimpleNamespace(t=t,dt=end-t,active=active,on=on) for t,end,active,on in (
            (0,.30,(0,),True),(.30,.425,(0,1),False),(.425,.50,(1,2),False),
            (.50,.80,(2,),False),(.80,.98,(),False),(.98,1.,(1,),False))]
        self.assertEqual(_sampling_window(segs,.30,1.,.075,.51), (.51,.425,.80))
        sample, first, last = _sampling_window(segs,.30,1.,.075,0.)
        self.assertAlmostEqual(sample, .7625)
        self.assertEqual((first,last), (.425,.80))
        for end in (.44,.81,.99):
            with self.subTest(end=end), self.assertRaisesRegex(ValueError,'整个辅助采样窗'):
                _sampling_window(segs,.30,1.,.075,end)

    def test_dcm_retains_numeric_design_estimate_separately_from_acceptance(self):
        p = copy.deepcopy(self.spec)
        for rail in p['outputs']:
            rail['P_out'] *= .25
            rail['P_out_min'] = rail['P_out']
        p.update(V_in=40.,V_in_min=40.,V_in_max=40.)
        case = self.calculate(load_spec(p))
        loop = case['result']['loop']
        self.assertFalse(case['loop_error'])
        self.assertEqual(case['result']['op']['mode'],'DCM')
        self.assertGreater(loop['min_pm'],45)
        self.assertIsNone(phase_margin_for_acceptance(loop))
        check = next(c for c in case['checks'] if c['id']=='phase_margin')
        self.assertEqual((check['state'],check['value'],check['margin']),('reference',loop['min_pm'],None))
        window = loop['model']['sampling_window']
        self.assertLess(window['demag_end_s'],window['period_s'])
        self.assertGreaterEqual(window['start_s'],window['valid_from_s'])
        self.assertLess(window['hold_s'],window['valid_until_s'])
        self.assertAlmostEqual((window['hold_s']-window['start_s'])/window['period_s'],.035)
        self.assertEqual(phase_margin_for_acceptance(self.case['result']['loop']),self.case['result']['loop']['min_pm'])

    def test_ideal_coupling_explicitly_labels_nominal_model(self):
        p = dict(self.case['p'], K=1.)
        op = self.case['result']['op']
        (plant, _, _), info = build_loop_models(p, op)
        self.assertEqual(plant._loop_metadata['kind'], 'mp6005-ideal-ratio')
        self.assertIn('刚性匝比', info.model_note)
        with self.assertRaisesRegex(ValueError, '指定采样位置'):
            build_loop_models(dict(p, psr_sample_fraction=.9), op)

    def test_report_records_all_capacitor_branches_and_physical_states(self):
        from docx import Document
        from loop_report import add_capacitor_bank_snapshot
        spec = copy.deepcopy(self.spec)
        spec['outputs'][1]['output_capacitors'].append(dict(C=68e-6, ESR=.034, ESL=0.))
        loop = self.calculate(load_spec(spec))['result']['loop']
        model = loop['model']
        banks = model['capacitor_banks']
        self.assertEqual(model['capacitor_states'], sum(bank['states'] for bank in banks))
        self.assertEqual(model['state_count'], model['capacitor_states'] + len(banks))
        doc = Document()
        add_capacitor_bank_snapshot(doc, model)
        rows = [[cell.text for cell in row.cells] for row in doc.tables[0].rows[1:]]
        self.assertEqual(len(rows), sum(len(bank['branches']) for bank in banks))
        self.assertIn(['OUT2','3','68','34',''], rows)

    def test_single_output_project_without_a_secondary_list(self):
        case = self.calculate(dict(self.p, outputs=[], feedback_output=1))
        self.assertFalse(case['error'] or case['loop_error'], case['error'] or case['loop_error'])
        loop = case['result']['loop']
        self.assertEqual(len(loop['model']['outputs']), 1)
        self.assertEqual(loop['model']['kind'], 'mp6005-sampled-winding')
        self.assertGreater(loop['fc'], 0)

    def test_input_range_keeps_auxiliary_winding_and_divider(self):
        p = dict(self.p,V_in_min=30.,V_in_max=40.)
        cases = calculate_parameters(p, analysis='endpoints', include_loop=True,
                                     include_cross_regulation=False).runtime_bundle()['cases']
        self.assertEqual([c['voltage'] for c in cases], [30.,40.])
        low, high = [c['result'] for c in cases]
        for key in ('Np','Ns','Na','RfbH','RfbL','Rcomp','Ccomp','Cpole'):
            self.assertEqual(low['psr'][key],high['psr'][key],key)
        self.assertTrue(all(c['loop_error'] is None for c in cases))
        self.assertNotEqual(low['loop']['fc'], high['loop']['fc'])

    def test_auto_tune_verifies_applied_physical_compensation(self):
        tuned = autotune_loop(self.spec, 1000, 60)
        self.assertTrue(tuned['feasible'])
        self.assertEqual(set(tuned['spec_updates']), {'psr_Rcomp','psr_Ccomp','psr_Cpole'})
        result = self.calculate(dict(self.p, **tuned['spec_updates']))['result']['loop']
        self.assertAlmostEqual(result['fc'], 1000., delta=1.)
        self.assertAlmostEqual(result['min_pm'], 60., delta=.2)
        self.assertAlmostEqual(result['min_pm'], tuned['achieved']['min_pm'], delta=.05)


if __name__ == '__main__':
    unittest.main(verbosity=2)
