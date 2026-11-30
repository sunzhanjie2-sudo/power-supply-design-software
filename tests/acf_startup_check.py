"""Test the continuous gate event rules at startup boundaries."""
import math
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from acf_startup import _crossing, _main_gate


class StartupTimingChecks(unittest.TestCase):
    def test_asserted_pwm_resets_at_minimum_on_time(self):
        minimum, h = 250e-9, 4e-9
        self.assertEqual(_crossing(253e-9,h,.1,.12,minimum),minimum)
        self.assertAlmostEqual(_crossing(257e-9,h,-.1,.1,minimum),255e-9,places=18)

    def test_gate_ramp_solution_is_invariant_to_partition(self):
        tau = 3e-9
        v = 10.
        initial, final = 0.,37e-9
        rise, fall = 5e-9,22e-9
        partition = (initial,6e-9,13e-9,25e-9,final)
        whole = _main_gate(0.,initial,final,rise,fall,v,tau,math.exp(-final/tau))
        part = 0.
        for a,b in zip(partition[:-1],partition[1:]):
            part = _main_gate(part,a,b,rise,fall,v,tau,math.exp(-(b-a)/tau))
        self.assertAlmostEqual(whole,part,places=11)

    def test_steady_capacitor_voltage_and_forward_conduction_share_the_window(self):
        from acf_port_evidence import compare_steady_ports
        from design_engine.specification import load_spec
        from isolated_outputs import output_specs
        from spice_accuracy import build_accuracy

        case_file = Path(__file__).resolve().parents[1]/'examples/33W_3OUT_ACF_MP6005_COMPACT.json'
        p = load_spec(json.loads(case_file.read_bytes()))
        rails = output_specs(p)
        t = np.linspace(0.,.035,7001)
        ripple = .005*np.sin(2.*np.pi*1500.*t)
        data = {'v(vin_bus)':p['V_in']-.8+ripple,'v(input)':t*0.+p['V_in'],'v(sgnd)':np.zeros_like(t)}
        voltages = [data['v(vin_bus)']]
        for i,rail in enumerate(rails,1):
            out = rail['V_out']+ripple
            cap = out+.8
            data.update({f'v(out{i})':out,f'v(cap{i})':cap,
                         f'i(xd_out{i}:dmain)':out*rail['P_out']/rail['V_out']**2})
            voltages.append(cap)
        native = SimpleNamespace(time=t,trace=data.__getitem__)
        calculated = SimpleNamespace(time=t,steady_time=t,steady_buses=np.stack(voltages),trace=data.__getitem__)
        comparison = compare_steady_ports({'p':p},calculated,native,.035,p['f_sw'])
        self.assertTrue(comparison['available'],comparison.get('reason'))
        aliases = {name for row in comparison['devices'] for name in row['replaces']}
        self.assertIn('C_O1A 端电压绝对峰值',aliases)
        self.assertIn('C_O1B 端电压绝对峰值',aliases)
        audit = build_accuracy(dict(cases=[dict(id='Vinmin',voltage=p['V_in'],nominal_comparable=True,
                                                startup_accuracy=dict(steady_accuracy=comparison))]))
        self.assertEqual(audit['failed'],0)
        self.assertTrue(any(row['status']=='两侧均为零' for row in audit['cases'][0]['quantities']))
        self.assertTrue(any(row['status']=='趋势一致' for row in audit['cases'][0]['trends']))
        calculated.steady_time = t[t>.0345]
        self.assertFalse(compare_steady_ports({'p':p},calculated,native,.035,p['f_sw'])['available'])


if __name__=='__main__':
    unittest.main()
