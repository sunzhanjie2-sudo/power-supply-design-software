"""Checks for QR replay scope, original-circuit integrity and actual RAW peaks."""
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qr_dense_replay import MAX_SAMPLE_GAP_S, analyze_replay, prepare_replay, select_windows


_FIRST = 10e-6
_PERIOD = 20e-6
_TON = 7e-6
_STOP = 220e-6
_CYCLES = [dict(start_s=_FIRST+n*_PERIOD, ton_s=_TON, end_s=_FIRST+(n+1)*_PERIOD)
           for n in range(10)]
_PROBES = [dict(ref='D_O2', kind='diode', positive='cap2', negative='rect2', trace='i(xd_o2:vprobe)')]


class Raw:
    def __init__(self, windows, *, dense=True, drift=0., output=14., drain=300.):
        rising = np.array([row['start_s'] + drift for row in _CYCLES])
        falling = rising + _TON
        centers = falling + 360e-9
        time = np.arange(0, _STOP, 20e-9)
        for center in centers:
            time = time[np.abs(time-center) > 2e-9]
        knots = np.column_stack((rising-2e-9, rising+2e-9, falling-2e-9, falling+2e-9)).ravel()
        pieces = [time, knots, [_STOP]]
        if dense:
            for row in windows:
                low, high = row['grid_first_s'], row['grid_last_s']
                pieces.append(np.linspace(low, high, int(np.ceil((high-low)/.25e-9))+1))
            pieces.append(centers)
        self.time = np.unique(np.concatenate(pieces))
        sense = np.full(len(self.time), .2)
        v_gs = np.interp(self.time, knots, np.tile([0., 10., 10., 0.], len(rising)))
        reverse = self.time*0. + 125.
        for center in centers:
            reverse += 75.*np.maximum(0., 1.-np.abs(self.time-center)/.7e-9)
        self.traces = {'v(gate)':sense+v_gs, 'v(sense)':sense, 'v(drain)':sense+drain,
                       'i(lp)':np.full(len(self.time), 2.),
                       'i(ls1)':.75 + 1e4*self.time, 'i(ls2)':np.full(len(self.time), .125),
                       'v(cap2)':self.time*0.+output, 'v(rect2)':output-reverse,
                       'i(xd_o2:vprobe)':-(reverse-125.)*.01}

    def trace(self, name):
        return self.traces[name]


class QRDenseReplay(unittest.TestCase):
    def setUp(self):
        self.windows = select_windows(_CYCLES)
        self.plan = dict(stop_s=_STOP, windows=self.windows)
        self.baseline = Raw(self.windows, dense=False)

    def analyze(self, raw):
        return analyze_replay(self.baseline, raw, self.plan, probes=_PROBES, gate_voltage=10.)

    def test_observer_changes_only_top_deck_include(self):
        self.assertEqual(len(self.windows), 6)
        self.assertLess(self.windows[-1]['baseline_edge_s'], _CYCLES[-2]['start_s'])
        with TemporaryDirectory() as temporary:
            source = Path(temporary)
            original = b'QR Example\r\n.include hardware.inc\r\n.end\r\n'
            hardware = b'.param TSTOP=220u\r\n'
            (source/'Flyback.cir').write_bytes(original)
            (source/'hardware.inc').write_bytes(hardware)
            target = source/'dense-replay'
            plan = prepare_replay(source, target, _CYCLES, stop_s=_STOP)
            replay = (target/'Flyback.cir').read_bytes()
            self.assertEqual(replay.replace(b'.include qr_dense_observer.inc\r\n', b''), original)
            self.assertEqual((source/'Flyback.cir').read_bytes(), original)
            self.assertEqual((target/'hardware.inc').read_bytes(), hardware)
            self.assertEqual(plan['original_include_hashes']['hardware.inc'], sha256(hardware).hexdigest())
            observer = (target/'qr_dense_observer.inc').read_text(encoding='ascii')
            self.assertTrue(all(line.split()[1:3] == ['PD_DENSE_REPLAY_MARK','0']
                                for line in observer.splitlines()))
            data = np.loadtxt(target/'qr_dense_timegrid.pwl')
            for row in plan['windows']:
                selected = data[(row['grid_first_s']-1e-18 <= data[:,0]) &
                                (row['grid_last_s']+1e-18 >= data[:,0])]
                self.assertGreater(len(selected), 1000)
                self.assertLessEqual(float(max(np.diff(selected[:,0]))), .251e-9)

    def test_capture_uses_original_samples_and_keeps_baseline(self):
        raw = Raw(self.windows, drift=100e-9)
        result = self.analyze(raw)
        self.assertTrue(result['dense_verified'])
        self.assertNotIn('whole_cycle', result)
        peak = result['peaks']['D_O2']
        self.assertEqual(peak['event'], 'turn_off')
        self.assertAlmostEqual(peak['peak_reverse_V'], 200.)
        self.assertAlmostEqual(peak['at_gate_relative_ns'], 360., places=5)
        self.assertAlmostEqual(peak['terminal_current_at_peak_A'], -.75)
        index = int(np.searchsorted(raw.time, peak['peak_time_s']))
        self.assertEqual(raw.time[index], peak['peak_time_s'])
        self.assertTrue(all(w['baseline']['D_O2']['peak_reverse_V'] == 125. for w in result['windows']))
        self.assertTrue(all(w['max_sample_gap_s'] <= MAX_SAMPLE_GAP_S for w in result['windows']))

    def test_unverified_windows_publish_no_top_level_peak(self):
        for raw, reason in (
            (Raw(self.windows, dense=False), '分辨率'),
            (Raw(self.windows, drift=450e-9), '时序'),
            (Raw(self.windows, output=35.), '运行状态'),
            (Raw(self.windows, drain=390.), '运行状态'),
        ):
            with self.subTest(reason=reason):
                result = self.analyze(raw)
                self.assertFalse(result['dense_verified'])
                self.assertIn(reason, result['reason'])
                self.assertEqual(result['peaks'], {})
        raw = Raw(self.windows)
        raw.time[-1] -= 2e-6
        with self.assertRaisesRegex(ValueError, '结束时刻'):
            self.analyze(raw)

    def test_opt_in_whole_cycle_uses_same_gate_and_exact_rms(self):
        with TemporaryDirectory() as temporary:
            source = Path(temporary)
            (source/'Flyback.cir').write_text('QR Example\n.end\n', encoding='ascii')
            replay = source/'replay'
            plan = prepare_replay(source, replay, _CYCLES, stop_s=_STOP, whole_cycle=True)
            routine = plan['whole_cycle']
            self.assertEqual(plan['windows'],self.windows)
            marker = np.loadtxt(replay/'qr_dense_timegrid.pwl')[:,0]
            span = marker[(marker>=routine['baseline_start_s'])&(marker<=routine['baseline_stop_s'])]
            self.assertGreater(len(span), 75000)
            self.assertLess(max(np.diff(span)), .251e-9)
            raw = Raw(self.windows+[routine],drift=100e-9)
            result = analyze_replay(self.baseline,raw,plan,probes=_PROBES,gate_voltage=10.,output_count=2)
            self.assertTrue(result['dense_verified'])
            whole = result['whole_cycle']
            self.assertTrue(whole['dense_verified'])
            self.assertEqual(len(whole['pre_edge_states']),3)
            dense = whole['replay']
            self.assertAlmostEqual(dense['start_s'],routine['baseline_start_s']+100e-9,places=13)
            self.assertAlmostEqual(dense['period_s'],_PERIOD,places=13)
            self.assertAlmostEqual(dense['ton_s'],_TON,places=13)
            beginning = .75 + 1e4*dense['start_s']
            ending = .75 + 1e4*dense['stop_s']
            expected = np.sqrt((beginning**2+beginning*ending+ending**2)/3.)
            self.assertAlmostEqual(dense['winding_rms_A']['LS1'],expected,places=12)
            self.assertAlmostEqual(dense['winding_rms_A']['LP'],2.)
            self.assertAlmostEqual(dense['winding_rms_A']['LS2'],.125)
            self.assertGreater(whole['baseline']['max_sample_gap_s'],MAX_SAMPLE_GAP_S)
            original,observation=whole['rectifiers'][0]['baseline'],whole['rectifiers'][0]['replay']
            self.assertAlmostEqual(original['peak_V'],125.)
            self.assertAlmostEqual(observation['peak_V'],200.)
            self.assertAlmostEqual(observation['late_mean_V'],125.)
            self.assertEqual(observation['late_ringing_Vpp'],0.)
            self.assertAlmostEqual(max(observation['waveform']['reverse_V']),200.)

            from qr_stress_evidence import apply_dense_replay, rating_observation_source
            from spice_accuracy import build_accuracy
            row=dict(ref='D_O2',event='diode_reverse',prediction={},observed={},comparison=dict(status='待复核'))
            result['peaks']={}
            stress=dict(rows=[row])
            apply_dense_replay(stress,result,5.)
            self.assertEqual(rating_observation_source(row),'整周期加密窗')
            audit=build_accuracy(dict(cases=[dict(id='Vinmin',voltage=252.,switching_stress=stress,qr_dense_replay=result)]))
            amounts=[item for item in audit['cases'][0]['quantities'] if item['group']=='整周期整流管反压']
            self.assertEqual(len(amounts),2)
            self.assertTrue(all(item['status']=='待补证据' for item in amounts))

            sparse = Raw(self.windows,drift=100e-9)
            bad_pulse = (raw.time>dense['fall_s']+4e-6)&(raw.time<dense['fall_s']+4.5e-6)
            raw.traces['v(gate)'][bad_pulse] += 10.
            for rejected, reason in ((sparse,'RAW 点间隔'),(raw,'无法唯一定位')):
                status = analyze_replay(self.baseline,rejected,plan,probes=_PROBES,gate_voltage=10.,output_count=2)
                self.assertTrue(status['dense_verified'])
                self.assertFalse(status['whole_cycle']['dense_verified'])
                self.assertIn(reason,status['whole_cycle']['reason'])
                self.assertNotIn('replay',status['whole_cycle'])


if __name__ == '__main__':
    unittest.main()
