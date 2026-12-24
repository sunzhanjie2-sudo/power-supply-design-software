"""LLC two-port reduction, physical hardware, and optional switched endpoint comparison."""
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

from design_engine.specification import load_spec
from llc_magnetic_model import field_config, magnetic_model, read_field_matrix


def example(name='HALF_HHC'):
    p = load_spec(json.loads((ROOT/'examples'/f'300W_LLC_{name}.json').read_bytes()))
    return dict(p,llc_magnetic_config={'mode':'integrated','source':'target'})


class MagneticTests(unittest.TestCase):
    def test_window_energy_against_uniform_opposed_sheets(self):
        from llc_magnetic_model import window_energy
        width,height,mlt=.02,.006,.05
        w=dict(config=dict(window_width=width,window_height=height),windings=[],cross_sections=[])
        for key,y in (('P',0),('OUT1',height/2)):
            w['windings'].append(dict(id=key,parallel_bundles=1))
            w['cross_sections'].append(dict(winding_id=key,x=0,y=y,width=width,height=height/2))
        exact=4e-7*math.pi*mlt*height/(3*width)
        self.assertAlmostEqual(window_energy(w,1.,mlt)/exact,1.,places=5)

    def test_integrated_windings_have_real_geometry_and_preserve_turns(self):
        from copy import deepcopy
        from llc_winding import proposed_layout
        from llc_magnetic_model import window_energy
        from winding_layout import assess_winding_window, build_automatic_layer_plan
        from transformer_preview_scene import build_scene
        from transformer_geometry_contract import validate_profile
        p=example(); initial=p['winding_config']; original=deepcopy(initial)
        wires=[dict(id=key,name=key,turns=p[n],strands=p['n_strand_'+s],bare_diameter=p['d_wire_'+s])
               for key,n,s in (('P','Np','p'),('OUT1','Ns','s'))]
        energies={}
        for style in ('sandwich','concentric','split','partial'):
            spec=dict(style=style)
            if style in ('split','partial'): spec.update(left_fraction=.5,divider_m=.0008)
            if style=='partial': spec['primary_right_turns']=4
            cfg,preview=proposed_layout(wires,initial,spec)
            actual=assess_winding_window(wires,cfg)
            self.assertEqual(actual['cross_sections'],preview['cross_sections'])
            self.assertTrue(actual['fits'])
            self.assertEqual(cfg['layer_plan'],build_automatic_layer_plan(wires,cfg))
            validate_profile(cfg['model_3d'])
            scene=build_scene('PQ35-35',wires,cfg)
            self.assertEqual([w['turns'] for w in scene['windings']],[24,6])
            energies[style]=window_energy(actual,4.,.065)
            if not actual.get('compartments'): continue
            zones=actual['compartments']
            self.assertAlmostEqual(zones['right'][0]-zones['left'][1],.0008)
            self.assertAlmostEqual(scene['divider']['upper_mm']-scene['divider']['lower_mm'],.8)
            if style=='partial':
                self.assertEqual(sum(c['kind']=='chamber_bridge' for c in scene['windings'][0]['crossovers']),1)
            layers={l['section_id']:l for l in actual['physical_layers']}
            for point in actual['cross_sections']:
                bounds=zones[layers[point['section_id']]['zone']]
                self.assertGreaterEqual(point['x']+1e-12,bounds[0]); self.assertLessEqual(point['x']+point['width'],bounds[1]+1e-12)
            moved=deepcopy(cfg); moved['turn_positions']={'P_A':{'1:1':zones['right'][0]}}
            self.assertFalse(assess_winding_window(wires,moved)['fits'])
            cfg['window_height']=.002
            self.assertFalse(assess_winding_window(wires,cfg)['fits'])
        self.assertEqual(initial,original)
        self.assertLess(energies['sandwich'],energies['concentric'])
        self.assertLess(energies['partial'],energies['split'])
        self.assertGreater(energies['split'],energies['concentric'])
        with self.assertRaises(ValueError):
            proposed_layout(wires,initial,dict(style='partial',divider_m=.0008,left_fraction=.5,primary_right_turns=24))
        protected=deepcopy(initial)
        protected['model_3d']['terminals'][1].update(external_connection='net',net='TAP')
        with self.assertRaisesRegex(ValueError,'抽头|引线'):
            proposed_layout(wires,protected,dict(style='split',divider_m=.0008,left_fraction=.5))

    def test_equivalent_ports_for_loaded_transformer(self):
        for name in ('HALF_HHC','FULL_VCO'):
            p = example(name)
            m = magnetic_model(p)
            lp, ls, mutual = m['lp_H'], m['ls_H'], m['mutual_H']
            self.assertAlmostEqual(m['turns_ratio'], p['Np']/p['Ns'])
            self.assertLess(m['n'],m['turns_ratio'])
            matrix = field_config(dict(port_order=['OUT1','P'], L_ports_H=[[ls,mutual],[mutual,lp]]))
            lcr = dict(mode='integrated',source='lcr',lp_H=lp,ls_H=ls,short_H=p['llc_lr'])
            for data in (matrix,lcr):
                actual = magnetic_model(dict(p,llc_magnetic_config=data))
                for key in ('n','k','lr','lm','core_L'):
                    self.assertAlmostEqual(actual[key],m[key],places=12)
            for hz in (50e3,100e3,170e3):
                s = 2j*math.pi*hz
                for load in (2.,17.,100.):
                    zin = s*lp-(s*mutual)**2/(load+s*ls)
                    self.assertAlmostEqual(zin,s*m['lr']+1/(1/(s*m['lm'])+1/(m['n']**2*load)))
                    self.assertAlmostEqual(s*mutual*load/(load+s*ls), (zin-s*m['lr'])/m['n'])

    def test_import_and_reject_unphysical_values(self):
        with tempfile.TemporaryDirectory() as d:
            csv_file=Path(d)/'L_ports_H.csv'
            csv_file.write_text('port,P,OUT1\nP,.0003,.00007\nOUT1,.00007,.00002\n')
            self.assertAlmostEqual(read_field_matrix(csv_file)['lp_H'],.0003)
            k_file=csv_file.rename(Path(d)/'k_ports.csv')
            with self.assertRaises(ValueError):
                read_field_matrix(k_file)
        for matrix in ([[1.,1.],[1.,1.]], [[1.,-.2],[-.2,1.]], [[1.,.4],[.5,1.]]):
            with self.assertRaises(ValueError):
                field_config(dict(port_order=['P','OUT1'], L_ports_H=matrix))

    def test_field_adoption_and_tolerance(self):
        from transformer_simulation import _proposal
        from tolerance_analysis import _set_path, available_variables
        p=example()
        m=magnetic_model(p)
        lp,ls,mutual=m['lp_H'],m['ls_H'],m['mutual_H']
        field=dict(port_order=['P','OUT1'],L_ports_H=[[lp,mutual],[mutual,ls]],
                   k_ports=[[1,m['k']],[m['k'],1]],primary_self_H=lp,primary_short_H=m['lr'])
        q=_proposal(p,p,field,[])
        self.assertEqual(q['llc_magnetic_config']['source'],'matrix')
        for key in ('Np','Ns','llc_lr','llc_lm','K'):
            self.assertEqual(q[key],p[key])
        _set_path(q,'llc_lr',40e-6)
        _set_path(q,'llc_lm',260e-6)
        varied=magnetic_model(q)
        self.assertAlmostEqual(varied['n'],m['n'])
        self.assertAlmostEqual(varied['lr'],40e-6)
        self.assertAlmostEqual(varied['lm'],260e-6)
        items={x['path']:x['nominal'] for x in available_variables(q)}
        self.assertAlmostEqual(items['llc_lr'],40e-6)
        self.assertAlmostEqual(items['llc_lm'],260e-6)

    def test_design_bom_and_netlist(self):
        from component_management import component_registry
        from llc_spice import project_files
        from input_voltage_range import calculate_input_endpoints
        from llc_report import _hardware_rows,_magnetic_rows
        from magnetic_report_view import build_report
        for name in ('HALF_HHC','FULL_VCO'):
            p=example(name)
            results=calculate_input_endpoints(p,include_cross_regulation=False)
            self.assertNotIn('L_R',{x['ref'] for x in component_registry(p)})
            self.assertNotIn('Lr',{r[0] for r in _magnetic_rows(results['cases'])})
            for case in results['cases']:
                self.assertIsNone(case.get('error'),case.get('error'))
                res=case['result']
                self.assertTrue(res['mag']['transformer']['ok'])
                self.assertNotIn('inductor',res['mag'])
                self.assertTrue(all(len(row)==2 for row in _hardware_rows(res)))
                self.assertTrue(any('集成' in s['title'] for s in build_report(case['p'],res)['sections']))
                exported=project_files(case['p'],res['op'])
                net=exported['llc_stage.inc']+exported['llc_power.inc']
                self.assertIn(b'KT1W LR LST1 {KT1}',net)
                self.assertNotIn(b'{LMVAL}',net)
                self.assertIn(b'!KT1W LR LST1 {KT1}',exported['LLC.asc'])
                self.assertEqual(exported['LLC.asc'].count(b'SYMBOL ind2 '),2)
                self.assertNotIn('LLC_IdealT1.asy',exported)
                self.assertNotIn(b'{LRVAL}',exported['LLC.asc'])

    def test_field_export_and_winding_stack(self):
        from design_engine.service import calculate
        from transformer_geometry import export_geometry_package, read_geometry_package
        from llc_magnetic_model import layer_estimate
        from copy import deepcopy
        p=example()
        run=calculate(p,analysis='endpoints',include_loop=False,include_cross_regulation=False)
        result=run.runtime_bundle()
        with tempfile.TemporaryDirectory() as directory:
            package=Path(directory)/'transformer.zip'
            export_geometry_package(run,package,p)
            geometry=read_geometry_package(package)
        self.assertAlmostEqual(geometry['design_targets']['primary_self_inductance_H'],300e-6)
        tr=result['cases'][0]['result']['mag']['transformer']
        m=magnetic_model(p)
        baseline=layer_estimate(p,tr,m)
        self.assertGreater(baseline['matrix_energy_H'],baseline['energy_H'])
        self.assertEqual(baseline['sequence'],'P12 / S6 / P12')
        spaced=deepcopy(p)
        spaced['winding_config']['interwinding_insulation']+=.03e-3
        self.assertGreater(layer_estimate(spaced,tr,m)['energy_H'],baseline['energy_H'])


def switched(directory):
    from concurrent.futures import ThreadPoolExecutor
    from llc_model import solve
    from llc_spice import write_project,measure_raw
    from spice_runtime import find_ltspice,_run
    directory.mkdir(parents=True,exist_ok=True)
    executable=find_ltspice()
    if not executable:
        raise RuntimeError('LTspice executable required for --spice')
    def run(v):
        p=dict(example(),V_in=v)
        op=solve(p)
        with tempfile.TemporaryDirectory(prefix='switch-',dir=directory) as tmp:
            folder=Path(tmp)
            # Nominal-load only, 8 ms soft start followed by 6 ms of settling.
            project=write_project(folder,p,op,tstop=.014)
            _run(executable,folder,600,lambda:False,simulation_end=project['manifest']['schedule']['stop_s'])
            sim=measure_raw(folder/'Flyback.raw',p,op)
            row=dict(vin=v,calc_frequency_Hz=op['frequency_Hz'],calc_current_A=op['ir_rms_A'],
                     calc_V=op['output_voltage_V'],magnetic=op['magnetic'])
            row.update({k:sim.get(k) for k in ('ready','settled','regulation_in_band','reason','fault',
                       'frequency_Hz','I_res_rms_A','I_mag_rms_A','V_out_V','frequency_spread')})
            (directory/f'switch-{v}.json').write_text(json.dumps(row,indent=2,ensure_ascii=False),encoding='utf-8')
            print(v,row,flush=True)
            return sim['ready']
    with ThreadPoolExecutor(2) as pool:
        return all(list(pool.map(run,(360,420))))


if __name__=='__main__':
    if sys.argv[1:2] == ['--spice']:
        sys.exit(0 if switched(Path(sys.argv[2]).resolve()) else 1)
    unittest.main()
