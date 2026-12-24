"""Device table contract, solver integration and origin tracking. No vendor files needed."""
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import io
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
import numpy as np
import device_lut as lut
from device_lut_models import _energy, active
from design_engine.specification import load_spec
from loss_model import compute_design

META=dict(model='SAMPLE',manufacturer='Test',source='合成示例',version='1')
ROWS=[[25,8,1,110],[25,8,3,130],[25,10,1,90],[25,10,3,110],
      [125,8,1,180],[125,8,3,200],[125,10,1,150],[125,10,3,170]]


def table(kind,rows,**kw):
    return lut.build(kind,rows,**dict(META,evidence='test fixture',**kw))


def fixed(kind,value,**kwargs):
    span={'Tj_C':[75],'T_C':[75],'f_Hz':[1,1e7]}
    rows=[(*p,value) for p in product(*(span.get(a,[0,2000]) for a in lut.PROPS[kind].axes))]
    return lut.bind(table(kind,rows),75,**kwargs)


def example(name='24W_BUCK_VM_TPS40200'):
    p=load_spec(json.loads((ROOT/'examples'/(name+'.json')).read_bytes()))
    p['component_management']={}
    return p


class Grid(unittest.TestCase):
    def test_grid_units_and_singletons(self):
        sample=table('rds',reversed(ROWS))
        for backend in [True,False]:
            self.assertAlmostEqual(lut.lookup(sample,75,9,2,python=backend),.1425)
            self.assertAlmostEqual(lut.lookup(sample,25,10,3,python=backend),.110)
            single=table('vf',[[25,.1,.42]])
            self.assertAlmostEqual(lut.lookup(single,25,.1,python=backend),.42)
            with self.assertRaisesRegex(ValueError,'Tj_C'):
                lut.lookup(single,26,.1,python=backend)
            with self.assertRaisesRegex(ValueError,'Id_A'):
                lut.lookup(sample,75,9,3.01,python=backend)

    def test_irregular_spacing_and_batch_boundary(self):
        rng=np.random.default_rng(20261222)
        axes=[[-20,25,80],[6,9,13],[1,3,14],[0,100,350],[0,.1,5]]
        e=table('eon',[(*point,rng.uniform(0,60)) for point in product(*axes)])
        query=[rng.uniform(min(a),max(a),65543) for a in axes]
        np.testing.assert_allclose(lut.lookup(e,*query),lut.lookup(e,*query,python=True),rtol=1e-13,atol=1e-19)

    def test_missing_duplicate_nonfinite_nonmonotonic(self):
        for rows in [ROWS[:-1],ROWS+[ROWS[-1]],[[25,10,1,float('inf')]],[[25,10,1,-1]]]:
            with self.assertRaises(ValueError):
                table('rds',rows)
        with self.assertRaisesRegex(ValueError,'回退'):
            table('vf',[[25,1,.7],[25,2,.5]])
        with self.assertRaises(ValueError):
            lut.validate_bank({'D1:vf':fixed('rds',10)})

    def test_csv_excel_grouped_curves_and_library(self):
        import openpyxl
        with TemporaryDirectory() as tmp:
            sample=table('rds',ROWS)
            file=Path(tmp)/'a.csv'
            lut.write_csv(file,sample)
            self.assertEqual(lut.read_table(file,'rds',**META)['values'],sample['values'])
            book=openpyxl.Workbook()
            book.active.append(lut.PROPS['rds'].header[::-1])
            for row in ROWS:
                book.active.append(row[::-1])
            path=file.with_suffix('.xlsx')
            book.save(path)
            book.close()
            self.assertEqual(lut.read_table(path,'rds',**META)['axes'],sample['axes'])
            file.write_text('Id_A,Rds_on_mOhm\n1,110\n3,130\n')
            rows=list(lut.read_rows(file,'rds',dict(Tj_C=25,Vgs_V=8)))
            self.assertEqual(table('rds',rows)['values'],sample['values'][:2])
            with self.assertRaises(ValueError):
                lut.read_table(file,'rds',**META)
            path=lut.store(sample,tmp)
            self.assertEqual(list(lut.library('rds','sample',tmp)),[sample])
            path.write_text(json.dumps(dict(sample,version='2')))
            with self.assertRaisesRegex(ValueError,'已变更'):
                list(lut.library('rds',directory=tmp))

    def test_voltage_slice(self):
        from optocoupler import read_curve,_voltage_slice
        s='temp_C,vce_V,if_mA,ctr_ratio,vf_V\n'
        s+=''.join(f'25,{v},{i},{ctr},1.1\n' for v,ctr in ((2,1),(4,1.2)) for i in (1,2,3))
        data=read_curve(io.StringIO(s))
        self.assertAlmostEqual(_voltage_slice(data,3)[0][2][0],1.1)
        with self.assertRaisesRegex(ValueError,'VCE'):
            _voltage_slice(data,5)

    def test_spice_deck_and_cancellation(self):
        from device_lut_spice import _deck,extract
        from calculation_scheduler import CalculationCancelled
        from unittest.mock import patch
        deck=_deck('MODEL',75,'pmos',[(10.,2.)])
        self.assertIn('I=-2',deck)
        self.assertIn('V=-10',deck)
        self.assertIn('.temp 75',deck)
        with patch('device_lut_spice.prepare_models',return_value=({'D1':{}},{})):
            with self.assertRaises(CalculationCancelled):
                extract({},'diode',[25],[1],executable='test',cancelled=lambda:True)


class Application(unittest.TestCase):
    def test_disabled_exact_and_conflicts(self):
        p=example()
        r=compute_design(p)
        entry=fixed('rds',20)
        entry['enabled']=False
        p['device_luts']={'Q1:rds':entry}
        self.assertEqual(compute_design(p)['eta'],r['eta'])
        entry['enabled']=True
        p['component_management']={'items':{'Q1':{'model':'other'}}}
        with self.assertRaisesRegex(ValueError,'BOM'):
            active(p)
        p['component_management']={}
        p['device_luts']={'Q1:eon':fixed('eon',1),'Q1:coss':fixed('coss',100)}
        with self.assertRaisesRegex(ValueError,'Eoss'):
            active(p)

    def test_conduction_and_total_power(self):
        p=example()
        base=compute_design(p)
        p['device_luts']={'Q1:rds':fixed('rds',p['Rds_on']*1000),'D1:vf':fixed('vf',.8)}
        r=compute_design(p)
        self.assertAlmostEqual(r['semi']['switch']['P_cond'],base['semi']['switch']['P_cond'])
        expected=.8*np.mean(np.maximum(r['wf']['i_d'],0.))
        self.assertAlmostEqual(r['semi']['diode']['P_cond'],expected)
        self.assertAlmostEqual(r['P_total']-base['P_total'],expected-base['semi']['diode']['P_cond'])
        self.assertAlmostEqual(r['P_in']*r['eta'],r['P_out'])
        self.assertEqual(len(r['device_lut_usage']),2)
        from model_credibility import _curve_sources,_grade
        self.assertEqual(_grade('Q1',{},_curve_sources(p)['Q1'],{},None)['level'],1)

    def test_switching_loss_and_reverse_recovery(self):
        p=example()
        p['device_luts']={'Q1:eon':fixed('eon',3),'Q1:eoff':fixed('eoff',2),
                          'Q1:ciss':fixed('ciss',80),'Q1:crss':fixed('crss',5),
                          'D1:qrr':lut.bind(table('qrr',[[75,v,10,i,30] for v,i in product([0,100],[0,10])]),75,slope=10)}
        r=compute_design(p)
        row=r['semi']['switch']
        self.assertEqual(row['P_coss'],0.)
        self.assertAlmostEqual(row['P_sw_on']+row['P_sw_off'],5e-6*r['op']['f_sw'])
        self.assertAlmostEqual(row['ciss_off_F']*1e12,80)
        self.assertGreater(r['semi']['diode']['P_rr'],0)
        self.assertAlmostEqual(row['P_total'],sum(row[k] for k in ['P_cond','P_sw_on','P_sw_off','P_gate']))

    def test_qr_residual_energy(self):
        from qr_spice_analysis import turn_on_energy_comparison
        item=lut.bind(table('coss',[[75,0,v,2000-v] for v in (0,10,1000)]),75)
        def integral(v):
            return (1000*v*v-v**3/3)*1e-12
        self.assertAlmostEqual(_energy('Q1:coss',item,150),integral(150),places=17)
        p=example('90W_QR_L6565_252_442V_REFERENCE')
        p['device_luts']={'Q1:coss':item}
        r=compute_design(p)
        row=r['semi']['switch']
        self.assertAlmostEqual(row['P_coss'],integral(row['qr_turn_on']['valley_V'])*r['op']['f_sw'])
        obs=turn_on_energy_comparison(row,dict(cycles=[dict(turnon_vds_v=120,period_s=1e-5)]))
        self.assertAlmostEqual(obs['observation']['energy_J'],integral(120),places=17)

    def test_passives_recompute_and_preserve_nominal(self):
        from design_engine.calculation import build_snapshot
        p=example()
        before=p['output_capacitors'][0].copy()
        p['device_luts']={'C_O1:cap':fixed('cap',140),'C_O1:esr':fixed('esr',7),'L1:ind':fixed('ind',55)}
        run=build_snapshot(p)
        self.assertIsNone(run['loop_error'])
        self.assertAlmostEqual(run['p']['output_capacitors'][0]['C'],140e-6)
        self.assertAlmostEqual(run['p']['output_capacitors'][0]['ESR'],.007)
        self.assertAlmostEqual(run['p']['L'],55e-6)
        self.assertEqual(len(run['res']['device_lut_usage']),3)
        self.assertEqual(p['output_capacitors'][0],before)
        self.assertNotEqual(p['L'],run['p']['L'])

    def test_multi_output_separate_nodes(self):
        p=example('40W_CCM_3OUT_FLYBACK')
        p['device_luts']={'D_B2:vf':fixed('vf',.55),'D_O2:vf':fixed('vf',.65),
                          'C_O2A:esr':fixed('esr',8)}
        r=compute_design(p)
        second=r['outputs'][1]
        self.assertAlmostEqual(second['P_dout'],second['op']['I_out']*.55)
        self.assertAlmostEqual(second['diode']['P_cond'],.65*np.mean(np.maximum(r['wf']['outputs'][1]['i_d'],0.)))
        self.assertIn(f"{second['op']['V_out_cap']:.5g} V",r['device_lut_usage'][-1]['condition'])


if __name__=='__main__':
    unittest.main(verbosity=2)
