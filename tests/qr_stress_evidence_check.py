"""QR stress windows use device terminals, correct gate edges and original maxima."""
import unittest

import numpy as np

from qr_stress_evidence import (_gate_command_start, analyze, comparison_row, observe_edge,
                                peak_for_comparison, voltage_limit_status)


class SyntheticRaw:
    cycles = 12
    period = 20e-6
    ton = 4e-6

    def __init__(self):
        self.time = np.linspace(0, self.period*(self.cycles+1), (self.cycles+1)*2500+1)
        phase = np.remainder(self.time, self.period)
        on = phase < self.ton
        demag = phase < 13e-6
        d = np.maximum(phase-self.ton,0)
        turnoff = 560+95*np.exp(-d/.55e-6)*np.cos(2*np.pi*3e6*d)
        # A bigger late off-time peak in the valley window must stay out of
        # the MOS turn-off comparison.
        valley = 350+400*np.exp(-((phase-16e-6)/.06e-6)**2)
        # A peak outside primary conduction must stay out of the diode's
        # hard reverse-blocking comparison.
        recovery_valley = 120+280*np.exp(-((phase-18e-6)/.06e-6)**2)
        vr = np.where(on,300+45*np.exp(-phase/.35e-6)*np.cos(2*np.pi*4e6*phase),
                      np.where(demag,-.8,recovery_valley))
        self.values = {
            'v(drain)': np.where(on,2,np.where(demag,turnoff,valley)),
            'v(sense)': np.full_like(phase,.4),
            'v(rect1)': 70-vr,
            'v(cap1)': np.full_like(phase,70),
            'i(lp)': np.where(on,2.5*phase/self.ton,0),
            'i(ls1)': np.where(~on & demag,4*(13e-6-phase)/9e-6,0),
        }

    def trace(self, name):
        return self.values[name]


class QrStressEvidenceChecks(unittest.TestCase):
    def test_auxiliary_rectifier_voltage_across_device_not_series_resistor(self):
        raw = SyntheticRaw()
        raw.values.update({'i(ls2)':raw.values['i(ls1)']*.1,
                           'v(rect2)':raw.values['v(rect1)'],
                           'v(vcc_rect)':raw.values['v(cap1)'],
                           'v(cap2)':raw.values['v(cap1)']+11.})
        case = dict(result=dict(op={}))
        cycles = [dict(start_s=n*raw.period, end_s=(n+1)*raw.period,ton_s=raw.ton)
                  for n in range(1,raw.cycles+1)]
        record = dict(periodicity=dict(cycles=cycles),nominal_comparable=True)
        meta = dict(hardware=dict(windings=[{},{}]),vendor_models={'D_O2':{'part_number':'fixture'}})
        def peak(**extra):
            return next(r for r in analyze(raw,case,record,dict(meta,**extra),5)['rows'] if r['ref']=='D_O2')
        aux=peak(qr={'vcc_supply':{'mode':'auxiliary'}})
        self.assertEqual((aux['positive'],aux['negative']),('v(vcc_rect)','v(rect2)'))
        self.assertAlmostEqual(peak()['observed']['peak_V']-aux['observed']['peak_V'],11.)
        del raw.values['v(vcc_rect)']
        self.assertFalse(peak(settings={'qr_vcc_mode':1})['observed'])

    def test_command_origin_requires_a_valid_native_drive_ramp(self):
        from types import SimpleNamespace

        time = np.linspace(0,80e-9,321)
        start = 20e-9
        raw = SimpleNamespace(time=time)
        raw.trace = {'v(xu_ctrl:drive)':10*np.clip((time-start)/5e-9,0,1)}.__getitem__
        self.assertAlmostEqual(_gate_command_start(raw,26e-9,15e-9,10.),start,places=15)
        raw.trace = {'v(xu_ctrl:drive)':10*np.clip((time-start)/15e-9,0,1)}.__getitem__
        self.assertIsNone(_gate_command_start(raw,26e-9,15e-9,10.))
        raw.trace = {}.__getitem__
        self.assertIsNone(_gate_command_start(raw,26e-9,15e-9,10.))

    def analyze(self, *, stable=True, predicted=True):
        raw = SyntheticRaw()
        rows = [dict(ref='Q1', peak_V=660, plateau_V=560),
                dict(ref='D_O1',peak_V=330,plateau_V=300)] if predicted else []
        case = dict(result=dict(op=dict(switching_stress=dict(rows=rows))))
        quality = dict(cycles=[dict(start_s=n*raw.period, end_s=(n+1)*raw.period,ton_s=raw.ton)
                              for n in range(1,raw.cycles+1)])
        record = dict(periodicity=quality, nominal_comparable=stable)
        meta = dict(hardware=dict(windings=[{}]),vendor_models={'Q1': {'part_number':'example'}},
                    white_box_probes=[dict(ref='Q1',voltage_limit=900),dict(ref='D_O1',voltage_limit=320)])
        return analyze(raw,case,record,meta,10)['rows']

    def test_matched_events_have_exact_display_peaks_and_no_other_event_peaks(self):
        mos, diode = self.analyze()
        self.assertEqual(mos['event_count'],12)
        for row, expected in ((mos,655.),(diode,345.)):
            result = row['observed']
            self.assertAlmostEqual(result['peak_V'],expected,delta=2)
            self.assertEqual(result['peak_V'],max(result['trace']['voltage_V']))
            self.assertIsNotNone(row['comparison']['delta_percent'])
        self.assertAlmostEqual(mos['observed']['frequency_Hz'],3.e6,delta=.1e6)
        self.assertEqual(voltage_limit_status(diode),'观察峰值超过降额')
        self.assertEqual(mos['vendor_model']['part_number'],'example')

    def test_observation_is_preserved_when_working_point_or_model_does_not_qualify(self):
        for options in ({'stable':False}, {'predicted':False}):
            mos, diode = self.analyze(**options)
            for row in (mos,diode):
                self.assertTrue(row['observed']['trace']['time_s'])
                self.assertNotIn('delta_percent',row['comparison'])

    def test_controlled_edge_accepts_separate_plateau_window(self):
        raw = SyntheticRaw()
        event = raw.period+raw.ton
        value = observe_edge(raw,'v(drain)','v(sense)',event,event+.8e-6,
            current='i(lp)',plateau_window_s=(event+4e-6,event+6e-6))
        self.assertAlmostEqual(value['plateau_V'],559.6,delta=.1)
        active = (raw.time>=event) & (raw.time<event+.8e-6)
        exact_peak = max((raw.trace('v(drain)')-raw.trace('v(sense)'))[active])
        self.assertEqual(value['peak_V'],exact_peak)
        self.assertGreater(value['initial_current_A'],2.4)
        row = comparison_row('Q1','mos_turnoff',dict(peak_V=640),value,comparable=True,tolerance=10)
        self.assertAlmostEqual(row['comparison']['delta_V'],exact_peak-640)

    def test_diode_uses_pre_edge_bias_for_diagnosis_even_without_clear_plateau(self):
        prediction = dict(peak_V=460,plateau_V=280,parameters=dict(initial_voltage_V=135))
        observed = dict(peak_V=560,plateau_V=None,initial_voltage_V=52)
        row = comparison_row('D_O1','diode_reverse',prediction,observed,comparable=True,tolerance=10)
        self.assertNotIn('delta_V',row['comparison'])
        self.assertIn('开通谷底',row['next_check'])

    def test_first_crest_comparison_does_not_replace_observed_later_overstress(self):
        from spice_accuracy import build_accuracy

        prediction = dict(peak_V=442., peak_delay_s=50e-9, plateau_V=280.,
                          trace={'reference':'design_gate_command_start'})
        observed = dict(peak_V=540., first_crest_V=450., first_crest_delay_s=51e-9,
                        plateau_V=280., reference='gate_command_start')
        row = comparison_row('D_O1','diode_reverse',prediction,observed,comparable=True,
                             tolerance=5., limit_V=500.)
        label, comparable_peak, comparison = peak_for_comparison(row)
        self.assertEqual(label,'同命令首峰')
        self.assertEqual(comparable_peak,450.)
        self.assertAlmostEqual(comparison['delta_percent'],100.*8./442.)
        self.assertEqual(voltage_limit_status(row),'观察峰值超过降额')
        row['prediction']['trace'] = dict(reference='design_gate_command_start',time_s=[0,1,2],voltage_V=[1,2,1])
        audit = build_accuracy(dict(cases=[dict(id='high',voltage=442.,nominal_comparable=True,
                                    switching_stress=dict(rows=[row]))]))
        peaks = [item for item in audit['cases'][0]['quantities'] if item['group']=='换流尖峰']
        self.assertEqual([item['simulation'] for item in peaks],[450.,51.])
        self.assertTrue(all(item['status']=='符合 5%' for item in peaks))

    def test_dense_turnoff_peak_updates_voltage_limit_without_claiming_pair(self):
        from qr_stress_evidence import dense_observation_rows
        from spice_accuracy import build_accuracy

        measured = dict(peak_reverse_V=200.2,event='turn_off',cycle=1,at_gate_relative_ns=360.)
        row = comparison_row('D_O2','diode_reverse',dict(peak_V=80.),dict(peak_V=82.),
                             comparable=True,tolerance=5.,require_plateau=False,rating_V=200., limit_V=170.)
        row['dense_local_peak'] = measured
        replay = dict(dense_verified=True,peaks={'D_O2':measured},windows=[dict(cycle=1,event='turn_off',
            baseline={'D_O2':{'peak_reverse_V':68.}},max_sample_gap_s=.133e-9)])
        case=dict(id='Vinmin',voltage=252.,nominal_comparable=True,
                  switching_stress=dict(rows=[row]),qr_dense_replay=replay)
        observation = dense_observation_rows(case)[0]
        self.assertEqual((observation['original_V'],observation['peak_V']),(68.,200.2))
        self.assertEqual(observation['verdict'],'观察峰值超过额定')
        audit = build_accuracy(dict(cases=[case]))
        turnoff = next(item for item in audit['cases'][0]['quantities'] if '关断后' in item['metric'])
        self.assertEqual((turnoff['design'],turnoff['simulation'],turnoff['status']),(None,200.2,'待补证据'))

    def test_verified_dense_crests_audit_worst_amplitude_time_and_trend(self):
        from qr_stress_evidence import apply_dense_replay, peak_for_derating, trace_for_comparison
        from spice_accuracy import build_accuracy

        t = np.linspace(0.,100e-9,101)
        v = np.sin(2*np.pi*t/100e-9)
        prediction = dict(peak_V=400.,peak_delay_s=25e-9,
                          trace=dict(reference='design_gate_command_start',time_s=t,voltage_V=v))
        original = dict(peak_V=530.,first_crest_V=370.,first_crest_delay_s=24e-9,reference='gate_command_start')
        row = comparison_row('D_O1','diode_reverse',prediction,original,comparable=True,tolerance=5.)
        crests = [dict(first_crest_V=peak,first_crest_delay_s=delay,
                       trace=dict(reference='gate_command_start',time_s=t,voltage_V=shape))
                  for peak,delay,shape in [(405.,25e-9,v),(417.,25.1e-9,v),(407.,27e-9,-v)]]
        replay = dict(dense_verified=True,peaks={'D_O1':dict(peak_reverse_V=415.,event='turn_on')},
                      windows=[dict(event='turn_on',command_crests={'D_O1':crest}) for crest in crests])
        stress = dict(rows=[row])
        apply_dense_replay(stress,replay,5.)
        self.assertEqual(peak_for_comparison(row)[:2],('加密同命令首峰',417.))
        self.assertEqual(peak_for_derating(row),530.)
        self.assertIs(trace_for_comparison(row),crests[1]['trace'])
        audit = build_accuracy(dict(cases=[dict(id='Vinmax',voltage=442.,switching_stress=stress)]))
        case = audit['cases'][0]
        self.assertAlmostEqual(case['quantities'][1]['simulation'],27.)
        self.assertEqual(case['quantities'][1]['status'],'超出 5%')
        self.assertAlmostEqual(case['trends'][-1]['minimum_correlation'],-1.)
        self.assertEqual(case['trends'][-1]['cycles'],3)

    def test_plateau_and_overshoot_are_independent_comparison_metrics(self):
        from qr_stress_evidence import rating_observation_source, reverse_components
        from spice_accuracy import build_accuracy

        _, diode = self.analyze()
        self.assertEqual(diode['blocking_plateau']['cycles'],12)
        self.assertAlmostEqual(diode['blocking_plateau']['worst_V'],300.,delta=1.)
        diode.update(steady_peak_V=410.,dense_first_crests=[
            dict(first_crest_V=350.,plateau_V=295.,trace={}),dict(first_crest_V=348.,plateau_V=303.,trace={})])
        self.assertEqual(rating_observation_source(diode),'额定稳态完整窗')
        self.assertEqual([item['simulation'] for item in reverse_components(diode)][-1],55.)
        audit = build_accuracy(dict(cases=[dict(id='high',voltage=442.,switching_stress=dict(rows=[diode]))]))
        parts = [item for item in audit['cases'][0]['quantities'] if item['group']=='整流管反压']
        self.assertEqual([item['status'] for item in parts],['符合 5%','超出 5%'])
        diode['dense_first_crests'][1].pop('plateau_V')
        self.assertIsNone(list(reverse_components(diode))[-1]['simulation'])

    def test_startup_peak_sets_rating_but_not_steady_comparison(self):
        from qr_stress_evidence import peak_for_derating, rating_observation_source, stress_rows

        _, diode = self.analyze()
        diode.update(steady_peak_V=459.8,rating_V=600.,limit_V=510.)
        case = dict(complete=True,switching_stress={'rows':[diode]},white_box_startup=dict(
            complete_window=True,rows=[dict(ref='D_O1',channel='voltage',kind='diode',simulation=566.9,
                                             time_s=.40126e-3),
                                       dict(ref='D_O1',channel='current',kind='diode',simulation=7.)]))
        row, = stress_rows(case)
        self.assertEqual(peak_for_comparison(row),peak_for_comparison(diode))
        self.assertEqual(peak_for_derating(row,include_startup=False),459.8)
        self.assertEqual(peak_for_derating(row),566.9)
        self.assertEqual(rating_observation_source(row),'启动观察窗')
        self.assertEqual(row['startup_peak_time_s'],.40126e-3)
        self.assertEqual(voltage_limit_status(row),'观察峰值超过降额')
        self.assertNotIn('startup_peak_V',diode)
        case['white_box_startup']['complete_window'] = False
        self.assertEqual(peak_for_derating(stress_rows(case)[0]),459.8)


if __name__ == '__main__':
    unittest.main()
