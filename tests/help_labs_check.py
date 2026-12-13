"""Cross-check the teaching controls against physical limits and the archived worked example."""
from math import atan, degrees, isfinite, pi, sqrt
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app_resources import resource_path
from help_lab_html import LESSONS
from help_lab_models import CROSS_EXAMPLE


def state(experiment, *settings):
    index = 0
    for control, label in zip(experiment.controls, settings, strict=True):
        index = index * len(control.choices) + control.choices.index(label)
    return experiment.frames[index]


def milliwatts(display):
    number, unit = display.split()
    return float(number) * {'mW': 1, 'µW': .001}[unit]


class HelpExperiments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.experiments = {lesson.key: lesson.calculate() for lesson in LESSONS}

    def test_sampled_psr_feedback_and_actual_crossover_are_separate(self):
        experiment = self.experiments['psrloop']
        at_1k = state(experiment,'1000.0 Hz')
        self.assertEqual(at_1k.values, ('-25.27 dB','25.93 dB','0.66 dB','-68.40 °','-29.37 °','-97.77 °'))
        at_fc = state(experiment,'1079.5 Hz · 交越')
        self.assertEqual(at_fc.values[2], '0.00 dB')
        self.assertIn('83.39°', at_fc.calculation)
        for frame in experiment.frames:
            values = [float(v.split()[0]) for v in frame.values]
            for offset in (0,3):
                self.assertAlmostEqual(sum(values[offset:offset+2]),values[offset+2],delta=.011)

    def test_buck_charge_balance_and_transition_in_both_controls(self):
        experiment = self.experiments['buck']
        heavy = state(experiment, '20 µH', '2 A')
        self.assertEqual(heavy.values, ('CCM', '3.000 A', '0.500 A', '0.000 µs'))
        light = state(experiment, '20 µH', '0.375 A')
        self.assertEqual(light.values, ('DCM', '1.500 A', '0.000 A', '5.000 µs'))
        self.assertEqual(state(experiment, '20 µH', '1.5 A').values[0], '临界导电')
        self.assertEqual(state(experiment, '80 µH', '0.375 A').values[0], '临界导电')
        self.assertEqual(state(experiment, '100 µH', '0.375 A').values[0], 'CCM')
        for frame in experiment.frames:
            (_, curve), (_, load) = frame.plots[0].lines
            area = sum((x2-x1)*(y1+y2)/2 for (x1,y1),(x2,y2) in zip(curve,curve[1:]))
            self.assertAlmostEqual(area / 10, load[0][1], places=10)

    def test_qr_first_valley_and_energy_per_cycle(self):
        experiment = self.experiments['qr']
        base = state(experiment, '100 pF', '100 W')
        high_c = state(experiment, '400 pF', '100 W')
        self.assertEqual(base.values, ('2.425 A', '0.889 µs', '23.52 µs', '42.51 kHz'))
        for capacitance, frame in [(100, base), (400, high_c)]:
            current, drain = frame.plots
            _, primary = current.lines[0]
            energy = .5 * 800e-6 * primary[1][1]**2
            self.assertAlmostEqual(energy / (primary[-1][0]*1e-6), 100., places=8)
            self.assertAlmostEqual(drain.cursor*1e-6, pi*sqrt(800e-6*capacitance*1e-12), places=12)
            self.assertAlmostEqual(current.cursor + drain.cursor, primary[-1][0])
            self.assertEqual(drain.lines[0][1][-1][1], 180.)
        self.assertAlmostEqual(high_c.plots[1].cursor / base.plots[1].cursor, 2.)

    def test_capacitor_phasors_and_joule_loss(self):
        experiment = self.experiments['capacitors']
        w = 2*pi*1e6
        z1 = .060 + 1j*(w*8e-9 - 1/(w*100e-6))
        z2 = .010 + 1j*(w*1e-9 - 1/(w*1e-6))
        ratios = z2/(z1+z2), z1/(z1+z2)
        self.assertAlmostEqual(abs(sum(ratios)), 1.)
        for current in (1, 2, 3):
            frame = state(experiment, '1 MHz', f'{current} A')
            for i, (ratio, esr) in enumerate(zip(ratios, (.060, .010))):
                self.assertAlmostEqual(frame.plots[0].points[i][2], abs(ratio))
                self.assertAlmostEqual(float(frame.values[i].split()[0]), current*abs(ratio), delta=.00051)
                self.assertAlmostEqual(milliwatts(frame.values[i+2]), (current*abs(ratio))**2*esr*1000, delta=.0051)
        self.assertGreater(max(p[1] for _, line in experiment.plots[0].static for p in line), 1.5)

    def test_bode_zero_db_and_phase_margin(self):
        experiment = self.experiments['bode']
        self.assertEqual(state(experiment, '1 倍').values, ('1.000 kHz', '-120.0°', '60.0°', '达标'))
        self.assertEqual(state(experiment, '2.5 倍').values, ('1.929 kHz', '-138.1°', '41.9°', '未达标'))
        tau = 1 / (2*pi*1000*sqrt(3))
        for label, frame in zip(experiment.controls[0].choices, experiment.frames, strict=True):
            fc = frame.plots[0].cursor
            self.assertEqual(frame.plots[1].cursor, fc)
            omega = 2*pi*fc
            gain = float(label.split()[0]) * 2*pi*1000*sqrt(4/3)
            self.assertAlmostEqual(gain/(omega*sqrt(1+(omega*tau)**2)), 1., places=5)
            self.assertAlmostEqual(90-degrees(atan(omega*tau)), frame.plots[1].points[0][2]+180, places=4)

    def test_all_four_plotted_cross_regulation_points_are_the_selected_cases(self):
        experiment = self.experiments['cross']
        run = json.loads(resource_path(CROSS_EXAMPLE).read_bytes())['result']
        self.assertEqual(state(experiment, 'OUT2', '20 V', '轻载').values,
                         ('12.288–13.563 V', '10.91%', '10.91%', '15.53%'))
        for rail in (1, 2):
            info = run['summary'][rail]
            for vin in run['voltages']:
                for key, load in [('P_min','轻载'), ('P_max','重载')]:
                    group = state(experiment, f'OUT{rail+1}', f'{vin:g} V', load)
                    cases = sorted((c for c in run['cases'] if c['V_in']==vin and c['powers'][rail]==info[key]),
                                   key=lambda c: (c['powers'][0], c['powers'][3-rail]))
                    self.assertEqual(len(cases), 4)
                    for mark, case in zip(group.plots[0].points, cases, strict=True):
                        self.assertIn(case['id'], mark[3])
                        self.assertAlmostEqual(mark[2], (case['voltages'][rail]/info['V_reference']-1)*100)
                    self.assertEqual(group.values[2:], (f'{info["cross_only_pct"]:.2f}%', f'{info["span_pct"]:.2f}%'))

    def test_all_control_combinations_are_finite_and_fit_their_axes(self):
        for experiment in self.experiments.values():
            combinations = 1
            for control in experiment.controls:
                self.assertIn(control.initial, range(len(control.choices)))
                combinations *= len(control.choices)
            self.assertEqual(len(experiment.frames), combinations)
            for index, plot in enumerate(experiment.plots):
                fixed = [p for _, curve in plot.static for p in curve]
                for frame in experiment.frames:
                    marks = frame.plots[index]
                    xs, ys = marks.ticks or (plot.xticks,plot.yticks)
                    self.assertEqual((len(xs),len(ys)), (len(plot.xticks),len(plot.yticks)))
                    xmin, xmax = plot.xlim or (xs[0],xs[-1])
                    ymin, ymax = ys[0],ys[-1]
                    points = fixed.copy()
                    if marks.cursor is not None:
                        self.assertTrue(xmin <= marks.cursor <= xmax)
                    points.extend(p for _, curve in marks.lines for p in curve)
                    points.extend((x,y) for _,x,y,_ in marks.points)
                    for _, x, y, w, h in marks.bundles:
                        self.assertGreater(min(w,h), 0)
                        points.extend(((x-w/2, y-h/2), (x+w/2, y+h/2)))
                    for x, y in points:
                        self.assertTrue(isfinite(x) and xmin-1e-8 <= x <= xmax+1e-8)
                        self.assertTrue(isfinite(y) and ymin-1e-8 <= y <= ymax+1e-8)

    def test_flux_offset_volt_seconds_and_air_gap_round_trip(self):
        from transformer_gap import estimate
        flux = self.experiments['flux']
        for valley in (.8, 1.2):
            f = state(flux, f'{valley} A', '240 V')
            points = f.plots[1].lines[0][1]
            self.assertAlmostEqual(points[0][1], 800e-6*valley/(60*120e-6)*1000)
            self.assertAlmostEqual(points[1][1]-points[0][1], 240*4e-6/(60*120e-6)*1000)
            self.assertEqual(points[0][1], points[-1][1])
            self.assertEqual(f.values[-1], '+17.8 mT' if valley == .8 else '-26.7 mT')
        for frame in self.experiments['gap'].frames:
            _, g_mm, l_uH, _ = frame.plots[0].points[0]
            mu = 75 / (4e-7*pi*120e-6*60**2/(l_uH*1e-6)*1000 - g_mm)
            self.assertTrue(any(abs(mu-target) < 1e-6 for target in (1800,2400,3000)))
            reverse = estimate({'topology':'FLYBACK','L':l_uH*1e-6,'mu_r':round(mu)},
                               {'Ae':120e-6,'Ve':9000e-9}, 60)
            self.assertAlmostEqual(reverse['gap_m']*1000, g_mm)

    def test_winding_cross_section_preserves_turns_and_interface_tape(self):
        from collections import Counter
        experiment = self.experiments['winding']
        for stack, order, margin in [('连续排层',[0,0,0,1,1,2],'+0.10 mm'),('交错排层',[0,1,1,2,0,0],'-0.14 mm')]:
            frame = state(experiment, stack, '0.3 mm')
            bundles = frame.plots[0].bundles
            self.assertEqual(Counter(b[0] for b in bundles), {0:54,1:28,2:8})
            self.assertEqual([s for y, s in sorted({(y,s) for s,x,y,w,h in bundles})], order)
            self.assertEqual(frame.values[2], margin)
            self.assertTrue(all(abs(w-h) < 1e-8 for s,x,y,w,h in bundles))

    def test_only_secondary_mutual_changes_and_all_corners_close(self):
        from hashlib import sha256
        from docs.examples.coupling_cross_data import group_span, light_load_group, load_group, print_variants, read_example
        archive = resource_path(CROSS_EXAMPLE).read_bytes()
        original = json.loads(archive)
        book = read_example()
        self.assertEqual(book['source_sha256'], sha256(archive).hexdigest())
        self.assertEqual([v['k12'] for v in book['variants']], [i/4000 for i in range(3968,3993)])
        experiment = self.experiments['couplingcross']
        self.assertEqual(len(experiment.frames),400)
        original_cases = {c['id']:c for c in original['result']['cases']}
        for v in book['variants']:
            k = v['k12']
            self.assertAlmostEqual(v['short2_by1_nH'], 8000*(5/6)**2*(1-k*k), places=6)
            self.assertAlmostEqual(v['shortP_by2_nH'], 79.8, places=6)
            self.assertEqual({c['id'] for c in v['cases']}, original_cases.keys())
            for c in v['cases']:
                archived = original_cases[c['id']]
                self.assertEqual((c['V_in'],c['powers']),(archived['V_in'],archived['powers']))
                self.assertAlmostEqual(c['voltages'][0],30.,places=6)
                self.assertAlmostEqual(c['charge2_nC']*1e-9/book['Ts_s'] *
                                       book['Vref2']**2/c['powers'][1], c['voltages'][1],delta=2e-5)
                if k == book['baseline_k']:
                    for value, expected in zip(c['voltages'],archived['voltages'],strict=True):
                        self.assertAlmostEqual(value,expected,delta=2e-6)
            group = light_load_group(v)
            self.assertEqual([c['id'] for c in group],['X008','X007','X004','X003'])
            spans = [group_span([c for c in v['cases'] if (c['V_in'], c['powers'][1]) == corner],book['Vref2'])
                     for corner in {(c['V_in'],c['powers'][1]) for c in v['cases']}]
            self.assertAlmostEqual(max(spans),v['cross2_pct'],places=7)
            for vin in (20,30):
                for level, load in enumerate((.05,.5)):
                    group = load_group(v,vin,load)
                    self.assertEqual(len(group),4)
                    for i,c in enumerate(group):
                        frame = state(experiment, f'{k:.5f}', f'{vin} V', experiment.controls[2].choices[level],
                                      experiment.controls[3].choices[i])
                        curve = frame.plots[0].lines[0][1]
                        integrated = sum((right[0]-left[0])*(left[1]+right[1])/2 for left,right in zip(curve,curve[1:]))
                        self.assertAlmostEqual(integrated,c['charge2_nC'],delta=.001*c['charge2_nC'])
                        self.assertAlmostEqual(frame.plots[2].points[0][2],group_span(group,book['Vref2']))
                        self.assertEqual(frame.values[2:4],(f"{c['voltages'][1]:.4f} V", f"{group_span(group,book['Vref2']):.2f}%"))
                        self.assertIn(c['id'], frame.calculation)
        self.assertEqual([round(v['cross2_pct'],2) for v in print_variants(book)], [17.15,10.91,4.45])
        self.assertEqual([round(v['waves']['X004']['fixed_net_nC'],2) for v in print_variants(book)], [84.71,0.,-19.87])

    def test_shorted_windings_satisfy_individual_voltage_constraints(self):
        import numpy as np
        rig = self.experiments['leakage']
        matrix = np.array([[100,48,28],[48,25,14],[28,14,9]])
        for mode, pins, expected in zip(rig.controls[0].choices, [[],[1],[2],[1,2]],
                                        [100,7.84,12.88888889,6.75862069], strict=True):
            frame = state(rig, mode, '100%')
            currents = [1., *(c[-1][1] for _, c in frame.plots[1].lines)]
            linkage = matrix @ currents
            self.assertAlmostEqual(linkage[0], expected, places=6)
            self.assertAlmostEqual(frame.plots[0].points[0][2], linkage[0])
            for pin in (1,2):
                self.assertAlmostEqual(linkage[pin] if pin in pins else currents[pin], 0.)

    def test_core_loss_scales_with_swing_and_temperature_with_thermal_resistance(self):
        lab = self.experiments['heating']
        def point(db, thermal):
            return [float(s.split()[0]) for s in state(lab,'100 kHz',f'{db} mT',f'{thermal} K/W').values]
        nominal, larger, cooled = point(120,20), point(240,20), point(120,12)
        self.assertAlmostEqual(larger[0]/nominal[0], 2**2.246, delta=.01)
        self.assertEqual(nominal[:2], cooled[:2])
        self.assertAlmostEqual(nominal[2]*.6, cooled[2], delta=.06)
        self.assertAlmostEqual(nominal[2], nominal[1]*20, delta=.06)
        self.assertAlmostEqual(nominal[3], nominal[2]+25)

    def test_control_poles_phase_and_component_values(self):
        lab = self.experiments['type2']
        for fz in (100,300,1000,1500):
            f = state(lab,f'{fz} Hz','4 kHz')
            self.assertAlmostEqual(f.plots[0].cursor,1000.,places=2)
            phi = degrees(atan(1000/fz)-atan(.25))
            self.assertAlmostEqual(f.plots[1].points[0][2]+180,phi,places=3)
            r = float(f.values[2].split()[0])*1000
            ca, cb = [float(v)*1e-9 for v in f.values[3].removesuffix(' nF').split(' / ')]
            self.assertAlmostEqual(1/(2*pi*r*ca)/fz,1.,delta=.002)
            self.assertAlmostEqual((ca+cb)/(2*pi*r*ca*cb)/4000.,1.,delta=.005)
        for pf in (0,900,2200):
            frame = state(self.experiments['opto'],f'{pf} pF','10 kΩ')
            f_khz = 1./(2*pi*1e4*(100+pf)*1e-12)/1000
            self.assertAlmostEqual(frame.plots[1].cursor,f_khz)
            self.assertAlmostEqual(frame.plots[0].points[0][2],-3.01030,places=5)
            self.assertEqual(frame.values[-1], f'{-degrees(atan(10/f_khz)):.1f}°')

    def test_peak_current_boundaries_and_boost_inverse_response(self):
        for ramp, endpoint in [(0,160.),(.5,10.),(1,.625),(2,0.)]:
            f = state(self.experiments['slope'],f'{ramp:g} A/µs','2 A/µs')
            self.assertAlmostEqual(f.plots[1].points[-1][2],endpoint)
            self.assertAlmostEqual(f.plots[0].lines[0][1][-1][1],f.plots[1].points[1][2])
        for frame in self.experiments['rhp'].frames:
            pt = frame.plots[1].points[0]
            self.assertLess(pt[2],0)
            self.assertIn((pt[1],pt[2]),frame.plots[1].lines[0][1])
            self.assertTrue(any(abs(t*1000-pt[1]) < 1e-7 and v == pt[2] for t,v in frame.plots[0].lines[0][1]))
            self.assertEqual(frame.values[-1],'+480 mV')
        self.assertEqual(state(self.experiments['rhp'],'100 µH','12 Ω').values[0],f'{12*.5**2/(2*pi*.0001)/1000:.3f} kHz')

    def test_two_directions_of_load_step_match_edges_and_reported_extrema(self):
        lab = self.experiments['loadstep']
        for milliohms in (0,20,60):
            frame = state(lab,'1 倍',f'{milliohms} mΩ')
            loaded, unloaded = (v for _,v in frame.plots[1].lines)
            self.assertEqual(loaded[0][1],0.)
            self.assertAlmostEqual(loaded[2][1],-1.6*milliohms)
            self.assertTrue(all(abs(a+b)<1e-7 and t==u for (t,a),(u,b) in zip(loaded,unloaded,strict=True)))
            self.assertEqual(frame.values[0],f'−{abs(min(v for t,v in loaded)):.1f} mV')
            self.assertEqual(frame.values[1],f'+{max(v for t,v in unloaded):.1f} mV')


if __name__ == '__main__':
    unittest.main(verbosity=2)
