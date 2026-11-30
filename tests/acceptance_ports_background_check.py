"""Regressions for shared port windows and a unit job outliving its visible editor."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from acceptance_ports import attach_simulation_verdicts, calculation_values, simulation_values
from acceptance_port_plot import series
from config_io import decode_config
from engineering_acceptance import input_fingerprint
from tolerance_metrics import resolve_external_limits


class PortWindows(unittest.TestCase):
    def setUp(self):
        self.p = dict(V_out=12., ripple_target=.01,
                      external_limits={'outputs': {'1': dict(voltage_min=11.7,voltage_max=12.4,
                                                             ripple_pp=.1,transient_pp=.55)}})
        events = [dict(rail=1,before=a,after=b,stable_before=True,min_v=low,max_v=high)
                  for a,b,low,high in ((.1,.9,11.75,12.00),(.9,.1,11.97,12.36))]
        port = dict(rail=1, peak_v=19., steady_min_v=11.96, steady_max_v=12.04, steady_pp_v=.08,
                    steady_waveform={'time':[.01,.01001],'v(out1)':[11.96,12.04]})
        self.c = dict(id='Vinmin', complete=True, nominal_comparable=True,
                      black_box=dict(steady_qualified=True, ports=[port]),
                      load_transient=dict(complete=True,available=True,feedback_output=1,
                          response_by_port={'1':events},waveform={'time':[.02,.025], 'ports':{'1':[11.75,12.36]}}))

    def test_same_limits_old_json_explicit_priority_and_regrading(self):
        raw = {'V_out':12., '__tolerance':{'external_limits':self.p['external_limits']}}
        self.assertEqual(resolve_external_limits(decode_config(raw))['outputs']['1']['ripple_pp'], .1)
        self.assertIsNone(resolve_external_limits(decode_config(dict(raw,external_limits={})))['outputs']['1']['ripple_pp'])
        self.assertEqual(input_fingerprint(raw),input_fingerprint(dict(raw,external_limits={})))
        env = dict(cases=[self.c])
        attach_simulation_verdicts(env,self.p)
        r = {k['id']:k for k in self.c['output_acceptance']}
        self.assertAlmostEqual(r['out1_transient']['value'], .61)
        self.assertAlmostEqual(r['out1_transient']['margin'], -.06)
        self.assertEqual(r['out1_transient']['status'],'review')
        self.assertAlmostEqual(r['out1_voltage_high']['value'],12.36)
        self.assertEqual(series('仿真','steady',1,self.c,self.p)[0][2],[11.96,12.04])

    def test_independent_windows_and_missing_direction(self):
        self.c['nominal_comparable'] = False
        observed = simulation_values(self.c,self.p)
        self.assertTrue(observed['out1_transient']['complete'])
        self.assertFalse(observed['out1_voltage_low']['complete'])
        self.assertNotIn('out1_ripple', observed)
        self.c['load_transient']['response_by_port']['1'][1]['stable_before']=False
        self.assertNotIn('out1_transient',simulation_values(self.c,self.p))

    def test_compare_only_the_same_load_statistic(self):
        from engineering_acceptance import _case_evidence
        from report_acceptance_tables import simulation_step_rows
        transient = self.c['load_transient']
        transient.update(load_model='恒阻',slew_s=1e-6,other_outputs='其余输出保持各自满载',band_pct=2.)
        transient['response_by_port']['1'][0].update(recovery_s=.00031,hold_s=.00008)
        measured = simulation_values(self.c,self.p)['out1_transient']
        criterion = dict(id='out1_transient',group='performance',comparison='<=',limit=1.)
        def compare(calc,sim,stale=False):
            return _case_evidence(criterion,{},442.,{},None,None,'key',origin='LTspice',
                stale_calculation=stale,port_calculation=calc,port_simulation=sim)
        ideal = dict(measured,value=.6,comparison_key=('step-10-90-pair','OUT1','恒流',0.,'其余输出保持各自满载'))
        self.assertIsNone(compare(ideal,measured)['delta_simulation'])
        self.assertIsNone(compare(dict(ideal,comparison_key=('corner-dc',92.,.1)),measured)['delta_simulation'])
        matched = dict(ideal,comparison_key=list(measured['comparison_key']))
        cell = compare(matched,measured)
        self.assertAlmostEqual(cell['delta_simulation'],100*(.61-.6)/.6)
        self.assertIsNone(compare(matched,measured,stale=True)['delta_simulation'])
        self.assertIsNone(compare(dict(matched,value=0.),measured)['delta_simulation'])
        _,steps = simulation_step_rows({'rows':[dict(criterion,cases={'Vinmin':cell})]},['固定输入'])
        self.assertEqual([s[2] for s in steps],['10%→90%','90%→10%'])
        self.assertEqual(steps[0][5],.31)
        self.assertIn('80 µs',steps[0][6])
        self.assertIsNone(steps[1][5])

    def test_llc_evidence_identity_follows_the_windings_used_by_the_tank(self):
        design = dict(topology='LLC', Np=48, Ns=6, N=.5)
        self.assertEqual(input_fingerprint(design), input_fingerprint(dict(design, N=8)))
        self.assertNotEqual(input_fingerprint(design), input_fingerprint(dict(design, Ns=7)))
        automatic = dict(design, Np=0, Ns=0)
        self.assertNotEqual(input_fingerprint(automatic), input_fingerprint(dict(automatic, N=8)))

    def test_partial_corner_can_disprove_limit_without_fabricated_waveform(self):
        saved = {'values':{f'out1_voltage_{kind}':dict(value=v, complete=False, condition='额定',wave=None)
                           for kind,v in (('low',12.),('high',12.))}}
        case = dict(result={'acceptance_ports':saved,'cross_regulation':dict(supported=True,complete=False,
                        cases=[dict(id='L/H',status='ok',powers=[2.,4.],voltages=[11.1,5.])])})
        self.assertEqual(calculation_values(case,self.p)['out1_voltage_low']['value'],11.1)
        self.assertEqual(series('计算','corners',1,case,self.p)[0][2],(11.1,))
        self.assertEqual(saved['values']['out1_voltage_low']['value'],12.)


class BackgroundDesktop(unittest.TestCase):
    def test_frozen_run_cancel_failure_and_reused_unit_id(self):
        import system_workspace as model
        from system_workspace_ui import SystemWorkspace
        from main import PowerSupplyAnalyzer
        root = tk.Tk()
        root.attributes('-alpha',0)
        errors = []
        root.report_callback_exception = lambda a,b,c: errors.append(repr(b))
        gate = threading.Event()
        seen = {}
        def export(path, spec):
            seen.update(copy.deepcopy(spec))
            if not gate.wait(40):
                raise RuntimeError('test timed out')
            Path(path).write_bytes(b'project')
        try:
            with tempfile.TemporaryDirectory() as directory, patch.object(PowerSupplyAnalyzer,'schedule_update'), patch(
                    'spice_ui.export_project',side_effect=export), patch('tkinter.messagebox.showinfo') as notify, patch(
                    'tkinter.filedialog.asksaveasfilename',return_value=str(Path(directory)/'qr.zip')):
                shell = SystemWorkspace(root,recovery=False)
                shell.initialize()
                shell.add_unit()
                for unit,name in (('PSU-01','90W_QR_L6565_252_442V_REFERENCE.json'),('PSU-02','24W_BUCK_VM_TPS40200.json')):
                    raw=json.loads((ROOT/'examples'/name).read_text('utf-8-sig'))
                    model.set_unit_config(shell.project,unit,raw)
                app=shell.open_unit('PSU-01')
                app._open_simulation_center('circuit')
                panel=app._simulation_center.panels['circuit']
                panel.rerun('export')
                job=next(iter(shell.simulation_tasks.entries.values()))
                self.assertTrue(job.active)
                self.assertTrue(shell.back_to_architecture())
                other=shell.open_unit('PSU-02')
                other.set_param('P_out',23.)
                shell.back_to_architecture()
                self.assertEqual(seen['topology'],'QR-FLYBACK')
                self.assertEqual(shell.project['units'][1]['spec']['P_out'],23.)
                app=shell.open_unit('PSU-01')
                app.set_param('V_in_min',253.)
                shell.back_to_architecture()
                shell.simulation_tasks.show()
                root.update()
                self.assertIn('参数已变',shell.simulation_tasks.detail.cget('text'))
                # Removing the originating editor must keep the worker and protect a reused ID.
                shell._reset_unit_views()
                self.assertTrue(job.active)
                self.assertTrue(shell._retired_editors)
                shell.open_unit('PSU-01')
                self.assertIsNot(shell._unit_tokens['PSU-01'],job.token)
                gate.set()
                until=time.monotonic()+10
                while job.active and time.monotonic()<until:
                    root.update()
                    time.sleep(.02)
                root.update()
                self.assertEqual(job.state,'已完成')
                self.assertTrue(Path(job.path).is_file())
                self.assertFalse(shell._retired_editors)
                self.assertTrue(shell.simulation_tasks.retry_button.instate(['disabled']))
                notify.assert_not_called()
                fresh=shell.calculator
                tasks=shell.simulation_tasks
                stopped=threading.Event()
                item=tasks.start(fresh,'field','电磁',fresh._config_dict(),stopped.set,lambda:'运行中')
                tasks.stop(item)
                self.assertTrue(stopped.is_set())
                tasks.finish(item,'已取消','用户取消')
                item=tasks.start(fresh,'joint','联合',fresh._config_dict(),lambda:None,lambda:'运行中')
                tasks.finish(item,'失败','求解未收敛')
                self.assertFalse(item.active)
                self.assertEqual(item.detail,'求解未收敛')
                self.assertFalse(errors)
                tasks.hide()
                shell._reset_unit_views()
        finally:
            gate.set()
            for job_id in root.tk.splitlist(root.tk.call('after','info')):
                root.after_cancel(job_id)
            root.destroy()

if __name__ == '__main__':
    unittest.main()
