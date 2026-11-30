"""Regressions for issues reproduced during the engineering audit."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()

from design_engine.service import calculate
from engineering_acceptance import input_fingerprint,report_snapshot
from isolated_outputs import output_specs
from power_network import analyze
from spice_export import project_files
from system_sequence_export import project_files as system_files
from system_workspace import fresh_project


def example(name):
    return json.loads((ROOT/'examples'/name).read_text(encoding='utf-8'))


class EngineeringAuditFixes(unittest.TestCase):
    def test_external_inductor_has_both_current_limits(self):
        buck=dict(topology='BUCK',control_mode='Voltage Mode',V_in_min=24.,V_in_max=32.,
                  V_out=12.,P_out=12.,L=100e-6,f_sw=100e3,inductor_design_enabled=False,
                  inductor_dcr=.035,inductor_rated_current=.8,inductor_saturation_current=1.)
        solved=calculate(buck,analysis='endpoints',include_loop=False,include_efficiency=False).runtime_bundle()
        verdicts={r['id']:r for r in report_snapshot(solved['base_spec'],solved)['rows']}
        for metric,limit in (('inductor_rms',.8),('inductor_peak',1.)):
            self.assertEqual(verdicts[metric]['cases']['Vinmax']['status'],'review')
            self.assertEqual(verdicts[metric]['cases']['Vinmax']['limit'],limit)
        self.assertNotIn('B_sat',verdicts)
        self.assertEqual(verdicts['inductor_thermal']['cases']['Vinmax']['status'],'undefined')

    def test_buck_out_of_input_range_does_not_supply_a_fictitious_rail(self):
        buck=example('24W_BUCK_VM_TPS40200.json')
        project=fresh_project(buck)
        project['sources'][0].update(min=8.,max=8.)
        project['loads']=[dict(id='LOAD',name='12 V 负载',power=3.,min=11.,max=13.)]
        project['connections'].append(dict(id='LINK-002',
            source=dict(kind='unit',id='PSU-01',output=1),target='LOAD',enabled=True))
        rows={r['unit']:r for r in analyze(project)['interfaces']}
        self.assertFalse(rows['PSU-01']['ok'])
        self.assertFalse(rows['LOAD']['ok'])
        self.assertIsNone(rows['LOAD']['source_min'])
        self.assertIn('超出设计范围',rows['LOAD']['note'])

    def test_simulation_is_retained_after_bom_regrade(self):
        data=example('90W_QR_L6565_252_442V_REFERENCE.json')
        old=input_fingerprint(data,electrical_only=True)
        edited=copy.deepcopy(data)
        edited['component_management']['items']['Q1']['note']='更新审核备注'
        edited['component_management'].update(overrides=dict(mos_voltage=.80),override_reason='测试降额')
        self.assertEqual(input_fingerprint(edited,electrical_only=True),old)
        self.assertNotEqual(input_fingerprint(edited),input_fingerprint(data))
        self.assertTrue(report_snapshot(edited,spice_evidence=dict(electrical_fingerprint=old,
                                                                  evidence=dict(cases=[])))['simulation_matched'])
        changed=dict(edited,L=edited['L']*1.1)
        self.assertNotEqual(input_fingerprint(changed,electrical_only=True),old)
        model_change=copy.deepcopy(edited)
        model_change['component_management']['items']['Q1']['model']='OTHER'
        self.assertNotEqual(input_fingerprint(model_change,electrical_only=True),old)
        winding_changed=copy.deepcopy(edited)
        winding_changed['spice_config']['qr_vcc_mode']=0
        self.assertNotEqual(input_fingerprint(winding_changed,electrical_only=True),old)

    def test_qr_bias_reaches_export_and_uses_the_actual_winding(self):
        qr=example('90W_QR_L6565_252_442V_REFERENCE.json')
        run=calculate(qr,analysis='endpoints',include_loop=False,include_efficiency=False)
        bundle=run.runtime_bundle()
        for case in bundle['cases']:
            self.assertIsNone(case['error'])
            op=case['result']['op']
            self.assertIn('qr_bias',op)
            self.assertGreater(case['result']['semi']['switch']['P_coss'],0.)
        self.assertEqual(output_specs(bundle['base_spec'])[1]['Ns'],qr['outputs'][1]['Ns'])
        files=project_files(bundle['base_spec'],bundle=bundle)
        stage=files['power_stage.inc'].decode('ascii')
        self.assertIn('LS2 0 rect2',stage)
        self.assertIn('V_VCC_FEED cap2 vcc 0',stage)
        self.assertNotIn('VCC_SOURCE',stage)
        self.assertNotIn('BLOAD2',stage)
        self.assertIn('R_VCC_START vin_bus vcc_start',files['support.inc'].decode('ascii'))
        self.assertIn('FLAG 1120 648 0',files['Flyback.asc'].decode('utf-8'))
        self.assertIn('uic',files['analysis.inc'].decode('ascii'))
        _,manifest=system_files(fresh_project(qr))
        self.assertEqual(manifest['units']['PSU-01']['config']['vcc_mode'],'auxiliary')
        self.assertTrue(manifest['units']['PSU-01']['outputs'][1]['internal_supply'])
        self.assertNotIn('PSU-01/OUT2',manifest['loads'])

    def test_qr_capacitor_energy_covers_near_zero_and_residual_valleys(self):
        from loss_model import _device_params
        from qr_spice_analysis import turn_on_energy_comparison
        from semiconductor import mosfet_loss

        qr=example('90W_QR_L6565_252_442V_REFERENCE.json')
        bundle=calculate(qr,analysis='endpoints',include_loop=False,include_efficiency=False).runtime_bundle()
        case=bundle['cases'][0]
        op=case['result']['op']
        device=_device_params(case['p'])
        clamped=mosfet_loss(dict(op,V_in_bus=op['V_r']),device)
        self.assertEqual(clamped['P_coss'],0.)
        switch=mosfet_loss(dict(op,V_in_bus=op['V_r']+200.),device)
        cap=switch['qr_turn_on']['capacitance_F']
        self.assertAlmostEqual(switch['qr_turn_on']['energy_J']/.5/cap,200.**2)
        record=turn_on_energy_comparison(switch,{'cycles':[
            {'period_s':20e-6,'turnon_vds_v':0.}, {'period_s':25e-6,'turnon_vds_v':300.}]})
        self.assertAlmostEqual(record['observation']['power_W'],.5*cap*300.**2/45e-6)


if __name__=='__main__':
    unittest.main()
