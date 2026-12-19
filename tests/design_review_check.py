"""Engineering review regressions. Uses the public examples and shared solver only."""
from __future__ import annotations

import copy
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
from tools.qualify_qr_startup import menu_spec
from design_engine.service import prepare_endpoint_bundle
from engineering_acceptance import report_snapshot, input_fingerprint
from operating_checks import controller_check
from design_trials import capacitor_trial, compensation_trial
from report_acceptance_tables import summary_tables
from system_workspace import checks, single_design
from multi_output_check import multi, make_waveforms, compute_design


def boost(top):
    spec=menu_spec('24W_BOOST_PCM_LM5022.json')
    spec['spice_config'].update(niso_pin_behavior=1.,niso_uvlo_top_k=float(top),niso_uvlo_bottom_k=10.)
    return spec


def endpoints(spec):
    return prepare_endpoint_bundle(spec,include_efficiency=False)


class DesignReviewCheck(unittest.TestCase):
    def test_recommend_only_compatible_directions(self):
        from initial_design_ui import suggest_topology
        self.assertEqual(suggest_topology(18,30,12)[0],'BUCK')
        self.assertEqual(suggest_topology(9,18,24)[0],'BOOST')
        self.assertIsNone(suggest_topology(9,18,12)[0])
        self.assertEqual(suggest_topology(9,18,12,True)[0],'FLYBACK')
        with self.assertRaises(ValueError):
            suggest_topology(18,9,12)

    def test_led_shunt_and_comp_headroom(self):
        from design_trials import opto_bias
        rc=dict(R_LED=1e3,Rpullup=1e4)
        spec=dict(vdd=5.,supply=5.,vf=1.1,rbias=1100.,comp_min=1.,comp_max=3.,
                  vce_min=.4,ctr_min=.5,ctr_max=2.,ika_min=.001,ika_max=.1,
                  vka_min=2.5,vka_max=36.,if_max=.01)
        rows=opto_bias(rc,**spec)
        self.assertEqual(len(rows),4)
        self.assertAlmostEqual(rows[0]['ic'],.4e-3)
        self.assertAlmostEqual(rows[0]['led'],.8e-3)
        self.assertAlmostEqual(rows[0]['ika'],1.8e-3)
        self.assertAlmostEqual(rows[0]['vka'],2.1)
        self.assertIn('阴极电压余量不足',rows[0]['issues'])
        self.assertFalse(rows[-1]['issues'])
        self.assertIn('阴极电流不足',opto_bias(rc,**dict(spec,rbias=None))[-1]['issues'])

    def test_cold_start_precedes_passing_steady_state_in_tree_and_report(self):
        for resistance, state, on, off in ((36,'pass',5.75,5.03),(100,'review',13.75,11.75),(200,'review',26.25,22.25)):
            p=boost(resistance)
            snap=report_snapshot(p,endpoints(p))
            self.assertEqual(snap['summary']['state'],state)
            self.assertEqual(snap['summary']['counts']['pass'],42)
            for key,point in snap['working_points'].items():
                self.assertAlmostEqual(point['start_V'],on)
                self.assertAlmostEqual(point['hold_V'],off)
                self.assertEqual(bool(point['issues']),point['bus_V']<=on)
            tree=checks(single_design(p,'启动试验'))
            self.assertEqual(tree['interfaces'][0]['ok'],state=='pass')
            if state=='review':
                text,_,todo=summary_tables(snap,('低线','高线'))
                self.assertIn('仅供试算',text)
                self.assertTrue(any('UVLO' in x[-1] for x in todo))
                self.assertNotIn('已覆盖已评估工况',tree['interfaces'][0]['note'])

    def test_rising_edge_after_input_drop_and_compatibility_mode(self):
        p=boost(100)
        p.update(d_in_enable=True,Vf_din=.75)
        test=controller_check(p,14.)
        self.assertTrue(test['can_hold'])
        self.assertAlmostEqual(test['bus_V'],13.25)
        self.assertTrue(test['issues'])
        self.assertTrue(controller_check(p,14.5)['issues'])
        self.assertFalse(controller_check(p,14.51)['issues'])
        p['spice_config']['niso_pin_behavior']=0.
        self.assertNotIn('start_V',controller_check(p,9.))

    def test_six_output_means_before_waveform_filtering(self):
        p=multi(n=6)
        op=compute_design(p)['op']
        self.assertLess(max(map(abs,op['nominal_balance']['capacitor_dc_A'])),1e-9)
        self.assertLess(abs(op['nominal_balance']['output_error_W']),1e-8)
        self.assertLess(op['nominal_balance']['primary_error_A'],1e-9)
        waves=make_waveforms(op,n_pts=200000)['outputs']
        self.assertEqual(len(waves),6)
        for branch,c in zip(waves,op['output_ops']):
            self.assertAlmostEqual(branch['i_d'].mean(),c['I_out'],delta=1e-3)
            self.assertAlmostEqual(branch['i_c'].mean(),0.,delta=1e-3)
        p['outputs'][-1]['P_out']=0.
        zero=compute_design(p)['op']['output_ops'][-1]
        self.assertEqual(zero['I_d_pk'],0.)

    def test_tolerance_breach_stale_limits_and_dry_run(self):
        from tolerance_analysis import analyze
        from tolerance_defaults import default_variables
        p=menu_spec('96W_BUCK_COT_4PH.json')
        original=copy.deepcopy(p)
        trial=capacitor_trial(p,90)
        self.assertEqual(p,original)
        self.assertEqual(trial['count'],16)
        first=trial['points'][0]
        self.assertEqual(first['id'],'out1_transient')
        self.assertAlmostEqual(first['before'],.17532,places=5)
        self.assertAlmostEqual(first['after'],.183403,places=5)
        self.assertEqual(first['status'],'review')
        variables=[v for v in default_variables(p) if v['path'].startswith('output_capacitors.')]
        result=analyze(p,variables,staged=True,load_fracs=(1.,),boundary_strategy='theory_guided')
        data=endpoints(p)
        snap=report_snapshot(p,data,tolerance_result=result)
        self.assertEqual(snap['summary']['state'],'review')
        self.assertEqual(snap['summary']['boundary_label'],'超限')
        self.assertEqual(snap['summary']['counts']['review'],0)
        self.assertIn('阶跃',snap['summary']['boundary_issue'])
        p['external_limits']['outputs']['1']['transient_pp']=.2
        stale=report_snapshot(p,data,tolerance_result=result)
        self.assertIn('需重算',stale['summary']['boundary_label'])

    def test_ctr_uses_same_network_across_both_inputs(self):
        from example_catalog import example_feedback_defaults
        spec=menu_spec('90W_QR_L6565_252_442V_REFERENCE.json')
        state=example_feedback_defaults(spec)['__comp']
        frozen=copy.deepcopy((spec,state))
        trial=compensation_trial(spec,state,80.,preferred=True)
        self.assertEqual(frozen,(spec,state))
        self.assertEqual(len(trial['points']),2)
        self.assertAlmostEqual(trial['changed'],trial['parts']['CTR']*.8)
        for point in trial['points']:
            self.assertGreater(point['preferred']['fc'],point['changed']['fc'])
            self.assertIsNotNone(point['changed']['pm'])

    def test_missing_and_incomplete_simulation_evidence(self):
        p=boost(36)
        data=endpoints(p)
        evidence=dict(input_fingerprint=input_fingerprint(p),evidence={
            'cases':[dict(id='Vinmin',voltage=9.,complete=False)]})
        review=report_snapshot(p,data,spice_evidence=evidence)
        self.assertEqual(review['summary']['simulation_label'],'未完成')
        self.assertNotEqual(review['summary']['state'],'pass')
        evidence['input_fingerprint']='old'
        stale=report_snapshot(p,data,spice_evidence=evidence)
        self.assertEqual(stale['summary']['simulation_label'],'已失效')
        self.assertEqual(stale['coverage_by_source']['simulation']['valid'],0)


if __name__=='__main__':
    unittest.main(verbosity=2)
