"""The fixed accuracy gate is independent of report hints and FRA results."""

import unittest

import numpy as np

from spice_accuracy import build_accuracy, cycle_trends, edge_trend


class Trace:
    def __init__(self):
        self.time = np.linspace(0, 4, 4097)
        self.signal = np.sin(2*np.pi*self.time)
        self.names = ('current', 'constant', 'inverted', 'shifted')

    def trace(self, key):
        return {'current':self.signal+40, 'constant':np.zeros_like(self.signal),
                'inverted':-self.signal, 'shifted':np.cos(2*np.pi*self.time)}[key]


class AccuracyChecks(unittest.TestCase):
    def test_verified_power_stage_alias_uses_independent_evidence_once(self):
        from spice_white_box import apply_independent_rows

        legacy = dict(metric='Vcs 峰值',unit='V',design=.6,simulation=.49,delta_percent=None)
        sibling = dict(metric='MOS Vds 峰值',unit='V',design=60.,simulation=60.,delta_percent=0.)
        metered = dict(ref='CS',metric='稳态采样端电压正峰',unit='V',design=.5,simulation=.49,
                       replaces=[],replaces_power_stage=['Vcs 峰值'])
        steady = dict(available=True,method='串联采样电阻正峰',devices=[metered])
        record = dict(id='Vinmin',voltage=9.,nominal_comparable=True,rows=[legacy,sibling],
                      startup_accuracy=dict(steady_accuracy=steady))
        apply_independent_rows(record['rows'],steady,5.,'replaces_power_stage')
        self.assertEqual((legacy['design_configured'],legacy['design'],legacy['scope']),(.6,.5,'串联采样电阻正峰'))
        self.assertEqual(sibling['design'],60.)
        results = build_accuracy(dict(cases=[record]))['cases'][0]['quantities']
        self.assertFalse(any(item['metric']=='Vcs 峰值' for item in results))
        matched = [item for item in results if item['metric']=='CS 稳态采样端电压正峰']
        self.assertEqual([entry['status'] for entry in matched],['符合 5%'])

    def test_paired_waveform_accepts_roundoff_at_exported_endpoint(self):
        from types import SimpleNamespace
        from spice_black_box import paired_voltage

        t = np.linspace(0.,.045,500)
        raw = SimpleNamespace(time=t,trace={'v(out1)':t}.__getitem__)
        paired = paired_voltage(raw,raw,1,.035,.035+.010000000000000002)
        self.assertAlmostEqual(paired['correlation'],1.)
        self.assertEqual(paired['waveform']['simulation_voltage_V'][-1],.045)
        with self.assertRaises(ValueError):
            paired_voltage(raw,raw,1,.035,.046)

    def test_startup_current_uses_native_branch_sign_and_exact_linear_rms(self):
        from types import SimpleNamespace
        from spice_black_box import startup_current_rows

        t = np.linspace(0.,.004,41)
        calc = SimpleNamespace(time=t,trace={'i(source)':t*1000}.__getitem__)
        native = SimpleNamespace(time=t,trace={'i(vin_source)':-t*1000}.__getitem__)
        peak,rms = startup_current_rows(calc,native,[('输入源','i(source)','i(vin_source)',-1.)],
                                         end_s=.004,frequency_hz=1000.)
        self.assertEqual((peak['design'],peak['simulation']),(4.,4.))
        self.assertAlmostEqual(rms['simulation'],4./np.sqrt(3.))
        self.assertAlmostEqual(peak['correlation'],1.)
        self.assertEqual(peak['waveform']['simulation_current_A'],[1.,2.,3.,4.])

    def test_startup_port_pair_preserves_pending_device_stress(self):
        from spice_black_box import pair_startup

        class Raw:
            def __init__(self, factor):
                self.time = np.linspace(0.,.004,66001)
                self.voltage = 24.*np.minimum(1.,self.time/.001*factor)

            def trace(self, name):
                if name=='v(out1)':
                    return self.voltage
                raise KeyError(name)

        case = dict(id='Vinmin',voltage=10.,p=dict(V_out=24.,topology='BUCK'))
        case['startup_accuracy'] = pair_startup(Raw(1.),Raw(1.01),case,end_s=.004,frequency_hz=100_000.,
                                                native_return_node=None)
        audit = build_accuracy(dict(cases=[case]))
        port = audit['cases'][0]
        rows = [r for r in port['quantities'] if r['group']=='启动']
        self.assertEqual(len(rows),6)
        self.assertEqual([r['status'] for r in rows].count('符合 5%'),5)
        self.assertTrue(any('器件峰值' in r['metric'] and r['status']=='待补证据' for r in rows))
        self.assertTrue(any(r['metric']=='OUT1 启动 端口电压时域响应' and r['status']=='趋势一致'
                            for r in port['trends']))

    def test_partial_startup_keeps_full_window_settling_pending(self):
        metrics = dict(t10_s=.002,t90_s=.006,rise_s=.004,peak_v=30.5,in_band_s=.008)
        port = dict(rail=1,expected=metrics,observed=metrics,correlation=1.,waveform=dict(time_s=[0.,.01]))
        pair = dict(available=True,window_s=.010,full_window=False,ports=[port])
        audit = build_accuracy(dict(cases=[dict(id='Vinmin',voltage=20.,startup_accuracy=pair)]))['cases'][0]
        peaks = [row for row in audit['quantities'] if row['group']=='启动']
        peak = next(row for row in peaks if '前 10 ms 电压峰值' in row['metric'])
        settled = next(row for row in peaks if '完整窗持续入带' in row['metric'])
        self.assertEqual(peak['status'],'符合 5%')
        self.assertEqual(settled['status'],'待补证据')
        self.assertTrue(any(row['window_s']==.010 for row in audit['trends'] if row.get('window_s')))

    def test_each_cycle_uses_fixed_gate_reference_and_keeps_polarity(self):
        trace = Trace()
        t = np.linspace(0, 1, 257)
        ranges = [(0,1), (1,2), (2,3), (3,4)]
        channels = [(name,t,np.sin(2*np.pi*t),name,None) for name in trace.names]
        rows = cycle_trends(trace,ranges,channels,1.)
        self.assertEqual([row['status'] for row in rows],
            ['趋势一致','待补证据','趋势不一致','趋势不一致'])
        self.assertAlmostEqual(rows[2]['minimum_correlation'],-1.)
        self.assertTrue(all(row['cycles']==4 for row in rows))

    def test_edge_uses_shared_physical_time_not_peak_alignment(self):
        t = np.linspace(0, 1e-6, 1025)
        independent = dict(time_s=t,voltage_V=np.sin(2*np.pi*t/1e-6))
        lagged = dict(time_s=t,voltage_V=np.cos(2*np.pi*t/1e-6))
        self.assertEqual(edge_trend('edge',independent,independent)['status'],'趋势一致')
        self.assertEqual(edge_trend('edge',independent,lagged)['status'],'趋势不一致')
        calculated = dict(independent,reference='design_gate_command_start')
        command = dict(independent,reference='gate_command_start')
        terminal = dict(independent,reference='gate_terminal_edge')
        self.assertEqual(edge_trend('edge',calculated,command)['status'],'趋势一致')
        self.assertEqual(edge_trend('edge',calculated,terminal)['status'],'待补证据')

    def test_five_percent_and_missing_evidence_without_loop(self):
        metrics = [
            dict(metric='inclusive boundary', design=.1, simulation=.105, delta_percent=5),
            dict(metric='report hint is 20%', design=100, simulation=106, delta_percent=6),
            dict(metric='comparing different windows', design=7, simulation=7, delta_percent=None),
            dict(metric='zero with a nonzero result', design=0, simulation=.01, status='零基准，列绝对值'),
        ]
        request = dict(settings=dict(comparison_tolerance_pct=20, fra_enabled=True),
                       cases=[dict(id='Vinmin',voltage=252.,nominal_comparable=True,rows=metrics,
                                   loop=dict(phase=120.,delta_percent=80.))])
        audit = build_accuracy(request)
        self.assertEqual(audit['status'],'未达成')
        self.assertEqual([row['status'] for row in audit['cases'][0]['quantities'][:4]],
                         ['符合 5%','超出 5%','待补证据','待补证据'])
        self.assertEqual(audit['failed'],1)
        self.assertGreater(audit['pending'],0)

    def test_partial_corner_list_cannot_claim_complete_cross_coverage(self):
        request = dict(settings=dict(cross_enabled=True),
                       cases=[dict(id='Vinmin',voltage=252.,cross=dict(supported=True,complete=False,
                           records=[dict(id='rated',settled=True,design=[30.],simulation=[30.])]))])
        audit = build_accuracy(request)
        rows = audit['cases'][0]['quantities']
        self.assertTrue(any(row['metric']=='角点覆盖' and row['status']=='待补证据' for row in rows))
        self.assertTrue(any(row['metric']=='rated · OUT1 端口均值' and row['status']=='符合 5%' for row in rows))


if __name__ == '__main__':
    unittest.main()
