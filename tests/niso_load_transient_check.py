"""Regression for the independent fixed-frequency switched load step."""

import json
from pathlib import Path
import unittest

import numpy as np

from design_engine.service import calculate
from niso_boost_startup_edges import FiniteBoostStartup, input_rc
from niso_load_transient import (
    _Predicted, _Transient, _boost_current_sense, _finite_input, _finite_steady,
    _startup_inductor, _startup_semiconductors, _steady_inductor_voltage, predict, predict_startup,
)
from spice_boundary import load_definition
from spice_export import project_files
from nonisolated import effective


class FixedFrequencyLoadStep(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        spec = json.loads((root/'examples'/'24W_BOOST_PCM_LM5022.json').read_bytes())
        cls.spec = spec
        bundle = calculate(spec,analysis='endpoints',include_loop=False,include_efficiency=False,
                           include_cross_regulation=False).runtime_bundle()
        cls.case = bundle['cases'][0]
        files = project_files(bundle['base_spec'],bundle=bundle)
        cls.manifest = json.loads(files['manifest.json'])
        cls.settings = cls.manifest['settings']
        cls.definition = load_definition(cls.case['p'],cls.settings)
        cls.definition.update(slew_s=1e-6,load_model='恒阻')

    def test_light_load_dcm_and_distinct_step_directions(self):
        result = predict(self.case,self.manifest['resolved_controller'],self.definition,self.settings)
        self.assertTrue(result['available'],result['reason'])
        self.assertGreater(result['dcm_cycles'],0)
        self.assertEqual(result['current_limit_cycles'],0)
        rise,fall = result['events']
        self.assertGreater(rise['droop_v'],1.08*fall['overshoot_v'])
        self.assertGreater(fall['recovery_s'],rise['recovery_s'])
        self.assertGreater(rise['before_v'],rise['min_v'])
        self.assertGreater(fall['max_v'],fall['before_v'])

    def test_esl_model_explicitly_requires_separate_validation(self):
        settings = self.settings | {'include_cap_esl':1.}
        result = predict(self.case,self.manifest['resolved_controller'],self.definition,settings)
        self.assertFalse(result['available'])

    def test_finite_startup_rejects_missing_capacitance_and_esl_boundary(self):
        settings = self.settings | {'niso_edge_model':1.}
        ctrl = self.manifest['resolved_controller'] | {'DIODE_CJ':0.}
        with self.assertRaisesRegex(ValueError,'Coss、Cj'):
            predict_startup(self.case,ctrl,settings,end_s=.002)
        with self.assertRaisesRegex(ValueError,'快速闭环'):
            settings = settings | {'include_cap_esl':1.}
            predict_startup(self.case,self.manifest['resolved_controller'],settings,end_s=.002)

    def test_finite_boost_startup_resolves_fast_charge_spike(self):
        settings = self.settings | {'niso_edge_model':1.}
        ctrl = self.manifest['resolved_controller'] | {'DIODE_CJ':20e-12}
        output,meta = predict_startup(self.case,ctrl,settings,end_s=.0014)
        self.assertEqual(meta['method'],'lm5022-clock-c-esr-coss-cj-startup')
        self.assertAlmostEqual(output.time[-1],.0014,places=12)
        self.assertTrue(np.all(output.trace('i(l1)')>0.))
        self.assertGreater(np.max(output.trace('i(xq1:smain)')),1.5*np.max(output.trace('i(l1)')))
        self.assertGreater(meta['current_limit_cycles'],0)

    def test_finite_step_has_light_load_prebias_and_unclipped_dcm(self):
        p = effective(self.case['p'])
        op = self.case['result']['op']
        ctrl = self.manifest['resolved_controller'] | {'DIODE_CJ':20e-12}
        definition = self.definition | {'startup':True}
        control = _Transient(p,op,ctrl,definition)
        model = FiniteBoostStartup(control,p,ctrl,load_step=True)
        initial = model._initial()
        load = p['V_out']**2/(p['P_out']*definition['low_fraction'])+control.rout
        passive = (p['V_in']-p['Vf_diode'])/(load+control.dcr+control.rin+.001)
        self.assertAlmostEqual(initial[0],passive)
        self.assertAlmostEqual(initial[1],passive*load)
        target = definition['stimulus'][0]['time_s']
        self.assertGreater(model.flow(initial,target)[0],
                           model.flow(initial,target+definition['slew_s'])[0])
        times = np.concatenate([edge['time_s']+definition['slew_s']*np.linspace(-2.,3.,71)
                                for edge in definition['stimulus']])
        states = np.repeat(initial[None,:],len(times),axis=0)
        states[:,0] += np.linspace(-.1,2.,len(times))
        self.assertEqual([model.load_conductance(t) for t in times],
                         [control.conductance(t) for t in times])
        expected = [model.flow(state,t)[0]*(1-control.rout*control.conductance(t))
                    for t,state in zip(times,states)]
        np.testing.assert_allclose(model.load_port_voltage(times,states),expected,rtol=0.,atol=1e-12)
        _,_,_,dcm,_,_ = model.run(.002,lambda:False)
        self.assertGreater(dcm,0)

    def test_finite_steady_uses_individual_capacitor_probes_with_exact_aliases(self):
        t = np.linspace(0.,.08,16001)
        frequency = 5000.
        ripple = np.sin(2*np.pi*frequency*t)
        calculated = _Predicted(t,24.+.01*ripple)
        calculated.signals.update({'i(xq1:smain)':1.+ripple,'i(xd_o1:dmain)':2.+ripple,
                                   'q1_vds':17.+ripple,'d_o1_vr':16.+ripple})
        calculated.output_bank = _Predicted(t,24.+.01*ripple)
        calculated.output_bank.signals.update({'i(co1)':ripple,'i(co2)':.30*ripple})
        measured = _Predicted(t,24.+.01*ripple)
        measured.signals.update({'v(cap1)':24.+.01*ripple,'v(sgnd)':np.zeros_like(t),
                                 'v(sense)':np.full_like(t,8.),'v(sw)':25.+ripple,
                                 'v(rect1)':8.-.99*ripple, 'i(xq1:smain)':-1.-ripple,
                                 'i(xd_o1:dmain)':2.+ripple,'i(xc_o1:cmain)':ripple,
                                 'i(xc_o1_2:cmain)':.31*ripple})

        result = _finite_steady(calculated,measured,.08,frequency)
        self.assertTrue(result['available'],result['reason'])
        rows = {row['replaces'][0]:row for row in result['devices']}
        self.assertEqual(len(rows),9)
        self.assertAlmostEqual(rows['C_O2 纹波 AC RMS']['simulation']/
                               rows['C_O2 纹波 AC RMS']['design'],.31/.30)
        self.assertEqual(rows['C_O1 端电压绝对峰值']['replaces'],
                         ['C_O1 端电压绝对峰值','C_O2 端电压绝对峰值'])
        self.assertEqual(rows['Q1 |Id| 峰值']['simulation'],rows['Q1 |Id| 峰值']['design'])
        del measured.signals['i(xc_o1_2:cmain)']
        self.assertFalse(_finite_steady(calculated,measured,.08,frequency)['available'])

    def test_input_rc_preserves_ramp_solution_and_branch_signs(self):
        time = np.linspace(0.,.012,411)**2/.012
        source_r,capacitance,esr,slope = .001,220e-6,.03,640.
        load = 2.2+slope*time
        branch,supply = input_rc(time,load,[dict(ESR=esr,C=capacitance)],source_r)
        tau = (source_r+esr)*capacitance
        closed_form = source_r*capacitance*slope*np.expm1(-time/tau)
        np.testing.assert_allclose(branch[0],closed_form,rtol=0.,atol=2e-15)
        np.testing.assert_allclose(supply,load+closed_form,rtol=0.,atol=2e-15)

    def test_input_bank_terminal_peak_is_common_and_has_no_ripple_claim(self):
        from capacitor_banks import bank

        t = np.linspace(0.,.012,4001)
        vin = self.case['p']['V_in']
        il = 3.+.8*np.sin(2*np.pi*50e3*t)
        predicted = _Predicted(t,np.full_like(t,24.))
        predicted.input_source_resistance_ohm = 1e-6
        predicted.signals['i(l1)'] = il
        ripple,supply = input_rc(t,il,bank(self.case['p'],'input'),1e-6)
        observed = _Predicted(t,predicted.trace('v(out1)'))
        observed.signals['i(vin_source)'] = -supply
        for i,trace in enumerate(ripple,1):
            observed.signals[f'i(xc_in{i}:cmain)'] = trace
        observed.signals['v(vin_bus)'] = (vin-1e-6*supply).astype(np.float32)
        reference,rows,_ = _finite_input(self.case,predicted,observed,.008,.0118,.012,50e3)
        self.assertTrue(reference['available'])
        voltage = [row for row in rows if row['unit']=='V']
        self.assertEqual(len(voltage),1)
        self.assertEqual(voltage[0]['replaces'],['C_IN1 端电压绝对峰值','C_IN2 端电压绝对峰值'])
        self.assertNotIn('trend_metric',voltage[0])
        self.assertNotIn('correlation',voltage[0])
        del observed.signals['v(vin_bus)']
        reference,rows,_ = _finite_input(self.case,predicted,observed,.008,.0118,.012,50e3)
        self.assertTrue(reference['available'])
        self.assertTrue(all(row['unit']=='A' for row in rows))

    def test_inductor_terminal_voltage_keeps_negative_polarity(self):
        t = np.linspace(0.,.012,4001)
        floating = np.sin(2*np.pi*50e3*t)
        supply = 2.+.1*floating
        positive = 9.-1e-6*supply
        switch = 12.+13.*floating
        model = _Predicted(t,np.full_like(t,24.))
        model.output_bank = _Predicted(t[100:],np.full_like(t[100:],24.))
        model.output_bank.signals['v(sw)'] = switch[100:]
        measured = _Predicted(t,model.trace('v(out1)'))
        measured.signals.update({'v(vin_bus)':positive,'v(sw)':switch})
        rows = _steady_inductor_voltage(model,measured,9.,1e-6,supply,.008,.0118,50e3)
        self.assertEqual(len(rows),3)
        self.assertGreater(rows[0]['design'],0.)
        self.assertLess(rows[2]['design'],0.)
        for row in rows:
            self.assertEqual(row['design'],row['simulation'])
        self.assertAlmostEqual(rows[0]['correlation'],1.)

    def test_boost_limit_meter_excludes_blanking_and_gate_off(self):
        t = np.linspace(0.,.004,2001)
        f = 1000.
        age = np.mod(t,1/f)
        pulse = np.floor(f*t)
        gate = (age<.00065).astype(float)
        sense = np.where((age<.00020)|(gate==0.),.9,.3+.28*(pulse%2))
        ctrl = dict(FSW=f,TBLANK=.00020,CS_LIM=.5,VG=10.,SLOPE=10.)
        design = _Predicted(t,np.full_like(t,24.))
        design.signals.update({'v(sense)':sense,'gate_command':gate})
        raw = _Predicted(t,np.full_like(t,24.))
        raw.signals.update({'v(sense)':sense,'v(gate)':sense+10.*gate,'v(ramp)':sense+10.*age})
        window = dict(available=True,start_s=.001,end_s=.003)
        proof, startup, rated = _boost_current_sense(self.case,ctrl,design,raw,.004,window)
        self.assertTrue(proof['available'])
        self.assertEqual(startup[0]['simulation'],.9)
        self.assertLess(startup[1]['simulation'],.6)
        self.assertEqual(startup[2]['simulation'],2)
        self.assertEqual(startup[2]['design'],2)
        self.assertEqual({row['replaces_power_stage'][0] for row in rated},
                         {'Vcs 峰值','MOS Q1 电流 峰值','MOS Q1 电流 RMS','MOS Q1 电流 平均值'})

    def test_finite_boost_export_uses_uncompressed_tighter_solver(self):
        precision = b'reltol=1e-5 abstol=1e-10 vntol=1e-7 trtol=1 plotwinsize=0'
        overrides = [{'niso_edge_model':1.,'include_cap_esl':0.},
                     {'niso_edge_model':1.,'include_cap_esl':1.},
                     {'niso_edge_model':0.,'include_cap_esl':0.}]
        for mode, expected in zip(overrides,(True,False,False)):
            spec = self.spec | {'spice_config':self.spec['spice_config'] | mode}
            bundle = calculate(spec,analysis='endpoints',include_loop=False,include_efficiency=False,
                               include_cross_regulation=False).runtime_bundle()
            files = project_files(bundle['base_spec'],bundle=bundle)
            self.assertEqual(json.loads(files['manifest.json'])['boost_finite_startup'],expected)
            self.assertEqual(precision in files['analysis.inc'],expected)
            # Precision options must leave the nominal integration horizon.
            self.assertIn(b'.tran 0 {TSTOP} 0 {1/FSW/60}',files['analysis.inc'])

    def test_finite_buck_resolves_discontinuous_conduction(self):
        root = Path(__file__).resolve().parents[1]
        for example, family, precision in (
            ('24W_BUCK_VM_TPS40200','voltage-mode-buck',
             b'reltol=1e-4 abstol=1e-10 vntol=1e-7 trtol=1 plotwinsize=300 plotreltol=1e-5'),
            ('24W_BUCK_PCM_LTC3864','peak-current-buck',
             b'reltol=1e-5 abstol=1e-10 vntol=1e-7 trtol=1 plotwinsize=0'),
        ):
            with self.subTest(example=example):
                spec = json.loads((root/'examples'/f'{example}.json').read_bytes())
                spec['spice_config'].update(niso_edge_model=1.,include_cap_esl=0.)
                bundle = calculate(spec,analysis='endpoints',include_loop=False,include_efficiency=False,
                                   include_cross_regulation=False).runtime_bundle()
                files = project_files(bundle['base_spec'],bundle=bundle)
                main = json.loads(files['manifest.json'])
                self.assertTrue(main['niso_finite_startup'])
                self.assertFalse(main['boost_finite_startup'])
                self.assertIn(precision,files['analysis.inc'])
                self.assertEqual(main['settings']['stop_ms'],spec['spice_config']['stop_ms'])
                self.assertEqual(main['settings']['simulation_timeout_s'],spec['spice_config']['simulation_timeout_s'])
                self.assertIn(b'.tran 0 {TSTOP} 0 {1/FSW/60}',files['analysis.inc'])
                case = bundle['cases'][0]
                output,meta = predict_startup(case,main['resolved_controller'],main['settings'],end_s=.0003)
                self.assertEqual(meta['method'],family+'-clock-c-esr-coss-cj-startup')
                self.assertGreater(meta['dcm_cycles'],0)
                self.assertLess(np.min(output.trace('i(l1)')),0.)
                self.assertGreater(np.max(output.trace('i(xq1:smain)')),np.max(output.trace('i(l1)')))
                self.assertAlmostEqual(output.trace('q1_vds')[0],-case['voltage'])

    def test_boost_startup_includes_passive_rated_dc_operating_point(self):
        p=self.case['p']
        op=self.case['result']['op']
        output, meta = predict_startup(self.case,self.manifest['resolved_controller'],
                                      self.settings,end_s=.002)
        self.assertEqual(output.time[0],0.)
        load=p['V_out']**2/p['P_out']
        dcr=op['niso_model']['dcr']
        initial=(p['V_in']-p['Vf_diode'])*load/(load+dcr+.001+2e-6)
        self.assertAlmostEqual(output.trace('v(out1)')[0],initial,places=8)
        self.assertAlmostEqual(output.trace('i(l1)')[0],initial/load,places=8)
        self.assertAlmostEqual(output.trace('v(out1)')[0],meta['initial_output_V'])
        self.assertGreater(meta['current_limit_cycles'],0)
        self.assertGreater(output.trace('v(out1)')[-1],.95*p['V_out'])

        peak,rms = _startup_inductor(output,output,.002,p['f_sw'])
        self.assertEqual(peak['ref'],'L1')
        self.assertGreater(peak['design'],rms['design'])
        self.assertEqual(peak['design'],peak['simulation'])
        self.assertAlmostEqual(peak['correlation'],1.)
        # Before enable Boost conducts through the rectifier. Switch terminal
        # blocking stress uses the source reference, with the cathode lower
        # than the anode at the forward-biased diode.
        self.assertAlmostEqual(output.trace('i(xd_o1:dmain)')[0],initial/load)
        self.assertEqual(output.trace('i(xq1:smain)')[0],0.)
        self.assertLess(output.trace('d_o1_vr')[0],0.)
        self.assertGreater(output.trace('q1_vds')[0],initial)

    def test_startup_semiconductor_probe_polarity_and_no_proxy_substitution(self):
        class Record:
            def __init__(self,**channels):
                self.time = np.linspace(0.,.003,7)
                self.channels = {name:np.array(values) for name,values in channels.items()}

            def trace(self,name):
                return self.channels[name]

        model = Record(**{'i(xq1:smain)':[0,1,0,3,0,2,0],'i(xd_o1:dmain)':[0,0,2,0,4,0,0],
                          'q1_vds':[0,0,20,0,30,0,0],'d_o1_vr':[0,10,-.8,17,-.8,14,0]})
        raw = Record(**{'i(xq1:smain)':[0,-1,0,-3,0,-2,0],'i(xd_o1:dmain)':[0,0,2,0,4,0,0],
                        'v(sw)':[35,35,15,35,5,35,35],'v(qsource)':[35]*7,
                        'v(rect1)':[.1,10.1,-.7,17.1,-.7,14.1,.1],'v(sgnd)':[.1]*7,
                        'i(v_d1)':[0,0,100,0,150,0,0]})
        rows = _startup_semiconductors(model,raw,.003,1000.,buck=True)
        self.assertEqual(len(rows),6)
        for row in rows:
            self.assertAlmostEqual(row['design'],row['simulation'])
        self.assertEqual([row['simulation'] for row in rows if row['unit']=='V'],[30.,17.])
        for row in rows:
            if 'trend_metric' in row:
                self.assertAlmostEqual(row['correlation'],1.)

        del raw.channels['i(xd_o1:dmain)']
        rows = _startup_semiconductors(model,raw,.003,1000.,buck=True)
        self.assertEqual(len(rows),4)
        self.assertEqual(len([row for row in rows if row['ref']=='D_O1' and row['unit']=='A']),0)


if __name__=='__main__':
    unittest.main()
