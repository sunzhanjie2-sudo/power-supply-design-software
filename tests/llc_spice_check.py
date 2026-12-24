from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from llc_model import Tank, solve
from llc_spice import _modeled_gate_waveforms, measure_raw, project_files, write_project
from llc_spice_comparison import _steady_calculation
from spice_runtime import _run, find_ltspice, read_log


def example(bridge='half',mode='Voltage Mode'):
    return dict(topology='LLC', V_in=390., V_out=48., P_out=300.,
                N=4. if bridge=='half' else 8., llc_bridge=bridge, control_mode=mode,
                f_sw=100e3,llc_lr=50e-6,llc_cr=50.66e-9,llc_lm=250e-6,
                llc_tank_r=.20,llc_rect_r=.015,Vf_diode=.55,Rds_on=.09,
                llc_fmin=55e3,llc_fmax=220e3,llc_dead_time=180e-9,llc_hhc_sense=.01,
                llc_hhc_ramp=4e5,llc_kp=0.,llc_ki=0.,llc_ocp=26.,llc_ovp=65.,
                Coss=220e-12,Qg=29e-9,llc_soft_start=.002,C_out=470e-6,Rc=.03)


class LLCSwitchedProject(unittest.TestCase):
    @unittest.skipUnless(find_ltspice(),'LTspice not installed')
    def test_native_asc_pins_values_and_magnetic_polarity_match_cir(self):
        def cards(text):
            return Counter(' '.join(line.lower().split()) for line in text.splitlines()
                           if line and line[0] not in '*.;')

        for bridge in ('half','full'):
            for integrated in (False,True):
                mode = 'Voltage Mode' if bridge=='full' else 'Hybrid Hysteretic'
                p = dict(example(bridge,mode),llc_ki=1200.,llc_diode_cj=70e-12,
                         d_out_enable=True,Vf_dout=.3,d_in_enable=True,Vf_din=.4,
                         input_capacitors=[dict(C=10e-6,ESR=.1)]*5,
                         output_capacitors=[dict(C=47e-6,ESR=.02)]*6)
                if integrated:
                    p['llc_magnetic_config'] = {'mode':'integrated','source':'target'}
                with self.subTest(bridge=bridge,integrated=integrated), tempfile.TemporaryDirectory() as tmp:
                    folder = Path(tmp)
                    files = write_project(folder,p,{'frequency_Hz':100e3},load_step=integrated)['files']
                    subprocess.run([find_ltspice(),'-netlist',str(folder/'LLC.asc')], cwd=folder,
                                   timeout=30,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    native = (folder/'LLC.net').read_text(encoding='utf-8-sig',errors='replace')
                    self.assertEqual(cards(native), cards(files['llc_power.inc'].decode('ascii')))
                    self.assertEqual(native.lower().count('.tran '),1)
                    self.assertEqual(native.lower().count('.include llc_stage.inc'),1)
                    self.assertNotIn('.save ',files['llc_stage.inc'].decode('ascii'))

    def test_output_bridge_charge_sets_open_rectifier_voltage_slope(self):
        p = dict(example(), llc_diode_cj=70e-12)
        model = Tank(p, include_rectifier_charge=True)
        self.assertAlmostEqual(model.rect_c, 70e-12 / 4**2, delta=1e-22)
        state = np.r_[model.guess(100e3), model.amplitude]
        state[0], state[2], state[model.cap_end] = 1., .99, 0.
        derivative = model.derivative(state, rectifier=0, bridge='on', load_step=0.)
        self.assertAlmostEqual(model.rect_c * derivative[model.cap_end], .01, delta=1e-12)
        self.assertEqual(Tank(p).rect_c, 0.)

    def test_detailed_comparison_records_invalid_reference_and_zero_capacitor(self):
        original = {'op': {'llc': {'regulation_ok': False}}}
        spec = dict(example(), llc_diode_cj=0.)
        op, result, evidence = _steady_calculation(spec, original)
        self.assertIs(result, original)
        self.assertEqual(evidence['model'], 'affine-diode')
        spec['llc_diode_cj'] = 70e-12
        op, result, evidence = _steady_calculation(spec, original)
        self.assertIsNone(op)
        self.assertIsNone(result)
        self.assertEqual(evidence['status'], '待复核')

    def test_waveform_reference_is_positive_gate_rise_after_dead_time(self):
        time = np.arange(9,dtype=float)*1e-6
        samples = np.sin(2*np.pi*time/8e-6)
        model = dict(frequency_Hz=125e3, time_s=time,
                     gate_state=[0,0,1,1,0,0,-1,-1,0],
                     **dict.fromkeys(('i_res_A','i_mag_A','v_cr_V','i_rect_A','v_out_V'),samples))
        for _,phase,signal,_,_ in _modeled_gate_waveforms(model):
            np.testing.assert_allclose(phase,time,atol=1e-18)
            np.testing.assert_allclose(signal,np.roll(samples[:-1],-2)[[0,1,2,3,4,5,6,7,0]],atol=1e-14)

    def test_physical_switches_and_timing_export_in_four_modes(self):
        for bridge in ('half','full'):
            for mode in ('Voltage Mode','Hybrid Hysteretic'):
                with self.subTest(bridge=bridge,mode=mode):
                    p=example(bridge,mode)
                    p['llc_ki']=1e7 if mode=='Voltage Mode' else 1200.
                    p.update(d_out_enable=True,Vf_dout=.25)
                    files=project_files(p,{'frequency_Hz':96e3,'hhc_threshold_V':2.8})
                    stage = (files['llc_stage.inc'] + files['llc_power.inc']).decode('ascii')
                    meta = json.loads(files['manifest.json'])
                    self.assertIn('NTR='+('4' if bridge=='half' else '8'),stage)
                    self.assertIn('DBLOCKOUT cap out DREVOUT',stage)
                    self.assertIn('V(cap,sgnd)-V(inj)',stage)
                    self.assertEqual(meta['solver_method'],'gear')
                    for name in ('DR1','DR2','DR3','DR4'):
                        self.assertIn(f'{name} ',stage)
                    self.assertEqual(len(meta['switch_probes']),2 if bridge=='half' else 4)
                    self.assertIn('idtmod(' if mode=='Voltage Mode' else 'APHASE ',stage)
                    self.assertIn(b'!.include llc_stage.inc',files['LLC.asc'])
                    self.assertNotIn(b'llc_power.inc',files['LLC.asc'])
                    self.assertIn(b'.include llc_power.inc',files['Flyback.cir'])
                    self.assertNotIn(b'\nDR1 ',files['llc_stage.inc'])
                    self.assertEqual(files['LLC.asc'].count(b'SYMBOL sw '),len(meta['switch_probes']))
                    self.assertIn(b'SYMATTR InstName DBLOCKOUT',files['LLC.asc'])
                    self.assertIn(b'SYMBOL LLC_IdealT1 ',files['LLC.asc'])
                    self.assertIn('LLC_IdealT1.asy',files)
                    command = b'.tran 0 {TSTOP} 0 {TMAX} uic'
                    self.assertIn(b'!'+command, files['LLC.asc'])
                    self.assertIn(command, files['Flyback.cir'].splitlines())
                    self.assertNotIn(command, files['llc_stage.inc'].splitlines())
                    self.assertNotIn(command, files['llc_power.inc'].splitlines())

    def test_boundary_profiles_distinguish_load_step_and_small_signal_injection(self):
        p = dict(example(),llc_ki=1e7)
        op = {'frequency_Hz':96e3,'hhc_threshold_V':2.8}
        load=project_files(p,op,load_step=True)
        meta=json.loads(load['manifest.json'])
        self.assertGreater(meta['schedule']['step_down_s'],meta['schedule']['step_up_s'])
        self.assertIn(b' 0.1',load['llc_stage.inc'])
        self.assertIn(b' 0.9',load['llc_stage.inc'])
        full = project_files(dict(p,llc_bridge='full'),op,load_step=True)
        full_schedule = json.loads(full['manifest.json'])['schedule']
        self.assertLess(full_schedule['preload_s'],full_schedule['step_up_s'])
        self.assertIn(b'PWL(0 1 ',full['llc_stage.inc'])
        fra=project_files(p,op,fra_hz=1e3)
        fmeta=json.loads(fra['manifest.json'])
        self.assertEqual(fmeta['probes'],['v(cap)','v(inj)','v(fault)','v(gatep)'])
        full_fra = project_files(dict(p,llc_bridge='full'),op,fra_hz=1e3)
        self.assertIn(b'VINJ inj 0 SINE(0 0.1 1000 ',full_fra['llc_stage.inc'])
        self.assertRaises(ValueError,project_files,p,op,load_step=True,fra_hz=1e3)

    @unittest.skipUnless(find_ltspice(),'LTspice not installed')
    def test_native_switching_matches_case_after_startup(self):
        for bridge,mode in (('half','Voltage Mode'),('full','Hybrid Hysteretic')):
            with self.subTest(bridge=bridge,mode=mode), tempfile.TemporaryDirectory(prefix='llc-switched-') as tmp:
                p=example(bridge,mode)
                op=solve(p,points=100)
                write_project(tmp,p,op,tstop=.008)
                _run(find_ltspice(),tmp,75,lambda:False)
                _,_,errors,_=read_log(Path(tmp)/'Flyback.log')
                self.assertFalse(errors)
                measured=measure_raw(Path(tmp)/'Flyback.raw',p,op)
                self.assertTrue(measured['ready'])
                self.assertTrue(measured['no_gate_overlap'])
                self.assertFalse(measured['fault'])
                self.assertAlmostEqual(measured['V_out_V'],p['V_out'],delta=.5)
                for expected,actual in ((op['frequency_Hz'],measured['frequency_Hz']),
                                        (op['ir_rms_A'],measured['I_res_rms_A'])):
                    self.assertAlmostEqual(actual,expected,delta=.07*expected)
                self.assertGreater(measured['startup']['I_res_peak_A'],measured['I_res_peak_A'])
                self.assertIn('v(out)',measured['steady'])


if __name__ == '__main__':
    unittest.main()
