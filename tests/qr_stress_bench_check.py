"""QR diode comparison selects a complete natural valley independently of peak stress."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from qr_stress_bench import _find_valley, run_stress_bench


class FreeRing:
    def __init__(self, end=12e-6, *, current_continues=False):
        self.time = np.arange(1501)*10e-9
        self.time = self.time[self.time<=end+1e-15]
        t = self.time
        flux_transfer = (t>=2.1e-6) & (t<6e-6)
        gate = np.where((t>=.1e-6)&(t<2.1e-6),10.,0.)
        drain = np.where(gate>0,2.,370.)
        ring = t>=6e-6
        drain[ring] = 250+120*np.cos(np.pi*(t[ring]-6e-6)/1e-6)
        transfer_current = np.maximum(.5*(6e-6-t)/3.9e-6,0.)
        winding = np.where(flux_transfer,transfer_current,0.)
        if current_continues:
            winding[ring] = .1
        self.traces = {'v(drain)':drain,'v(sense)':np.zeros_like(t), 'v(gate)':gate,'i(ls1)':winding}

    def trace(self, name):
        return self.traces[name]


def _case(index=1, *, blanking=0.):
    return dict(id='Vinmin', voltage=250., p={}, result={'op':{'V_r':120.,
        'qr_coupled_model':{'valley_index':index, 'off_blanking_s':blanking}}})


def _setup(raw):
    return dict(end_s=float(raw.time[-1]), switch_on_s=.1e-6, scheduled_turn_on_s=8e-6,
                init_voltages_V={'vin_bus':250.})


META = {'resolved_controller':{'VG':10.}}


class QrStressBenchValleyCheck(unittest.TestCase):
    def test_auxiliary_terminal_and_snubber_follow_actual_diode(self):
        from tools.qualify_qr_startup import menu_spec, PUBLIC_QR
        from design_engine.service import prepare_endpoint_bundle
        from qr_stress_bench import _fixture
        from qr_spice_export import project_files
        from spice_boundary import endpoint_cases
        p = menu_spec(PUBLIC_QR)
        p['parasitic_config']['rails']['OUT2'] = dict(snub_r=22.,snub_c=100e-12,cw=10e-12)
        bundle = prepare_endpoint_bundle(p,include_loop=False,include_cross_regulation=False,include_efficiency=False)
        files = project_files(p,bundle=bundle)
        self.assertIn(b'XD_O2 rect2 vcc_rect ',files['power_stage.inc'])
        self.assertIn(b'C_PAR_S2 rect2 0 ',files['parasitics.inc'])
        self.assertIn(b'C_PAR_D2 par_D2 vcc_rect ',files['parasitics.inc'])
        self.assertIn(b'.include parasitics.inc',files['Flyback.asc'])
        deck,_,probes,_ = _fixture(files,endpoint_cases(p,bundle['cases'])[0])
        self.assertEqual(probes['D_O2']['positive'],'vcc_rect')
        self.assertIn(b'v(vcc_rect)',deck['analysis.inc'].lower())
        self.assertIn(b'v(cap2)',deck['analysis.inc'].lower())

    def test_requested_valley_can_move_earlier_or_later_than_schedule(self):
        raw = FreeRing()
        first = _find_valley(raw,_case(),_setup(raw),META)
        second = _find_valley(raw,_case(2),_setup(raw),META)
        self.assertAlmostEqual(first['valley_time_s'],7e-6,places=12)
        self.assertAlmostEqual(second['valley_time_s'],9e-6,places=12)
        self.assertAlmostEqual(first['valley_V'],130.)
        self.assertLess(first['delay_s'],0.)
        self.assertGreater(second['delay_s'],0.)
        self.assertLess(first['demagnetization_end_s'],first['valley_time_s'])

    def test_partial_trough_continuing_transfer_and_blanking_are_rejected(self):
        raw = FreeRing(end=7e-6)
        self.assertNotIn('valley_time_s',_find_valley(raw,_case(),_setup(raw),META))
        raw = FreeRing(current_continues=True)
        self.assertIn('退磁',_find_valley(raw,_case(),_setup(raw),META)['reason'])
        raw = FreeRing()
        self.assertIn('消隐',_find_valley(raw,_case(blanking=5e-6),_setup(raw),META)['reason'])

    def test_unverified_replay_preserves_separate_fixed_timing_observation(self):
        case = _case()
        data = {'base_spec':{'topology':'QR-FLYBACK','parasitic_config':{'vendor_models':{'Q1':{}}}},'cases':[case]}
        fixed_row = {'ref':'D_O1','observed':{'peak_V':566.75},
                     'comparison':{'status':'固定时序观察，谷底对照待确认'}}
        with tempfile.TemporaryDirectory() as temp, patch('qr_stress_bench.input_fingerprint',return_value='fixture'), \
             patch('qr_stress_bench.endpoint_cases',return_value=[case]), patch('qr_stress_bench.project_files'), \
             patch('qr_stress_bench._fixture',return_value=({}, {}, {}, {})), \
             patch('qr_stress_bench._run_deck',return_value=.1), \
             patch('qr_stress_bench._measure_deck',return_value=([fixed_row],{})), \
             patch('qr_stress_bench._valley_replay',side_effect=ValueError('谷底回放未确认')):
            result = run_stress_bench(data,Path(temp),executable='fixture')
        self.assertFalse(result['complete'])
        case = result['cases'][0]
        self.assertEqual(case['switching_stress']['rows'],[fixed_row])
        self.assertEqual(case['scheduled_switching_stress']['rows'],[fixed_row])
        self.assertEqual(case['relative_folder'],'Vinmin/scheduled')
        self.assertEqual(case['valley_alignment']['status'],'谷底待确认')


if __name__=='__main__':
    unittest.main()
