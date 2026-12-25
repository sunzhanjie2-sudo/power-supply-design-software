"""Small deterministic T1 meshes and real report writers, without a solver installation."""
from pathlib import Path
import hashlib
import itertools
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
import numpy as np
from calculation_scheduler import CalculationCancelled
import transformer_thermal as th
from transformer_thermal_report import summary, verified_image

def layer(name, number, radius):
    return dict(section_id=f'L{number}', layer_index_one_based=number, winding_id=name,
                turns=1,bundles=[dict(turn_id=str(number),center_rz_m=[radius,0])])


def cube():
    # Four adjacent cubes, split by the same six tetrahedra, m.
    pts = list(itertools.product(range(5),range(2),range(2)))
    cells, bodies = [], []
    for i in range(4):
        for order in itertools.permutations(range(3)):
            xyz = [i,0,0]
            conn = [pts.index(tuple(xyz))]
            for axis in order:
                xyz[axis] += 1
                conn.append(pts.index(tuple(xyz)))
            cells.append(conn)
            bodies.append(i+1)
    return (np.array(pts)*.01-[.03,.005,.005],np.array(cells),np.array(bodies))


def example(load=1.):
    tr=dict(core='PQ',Fr_p=1., R_dc_p=.05*load,I_rms_p=1.,
            windings=[dict(id=1,P_cu=.03*load)],P_core=.02*load,P_cu=.08*load,P_total=.1*load,
            dT=2.*load,Rth_transformer=20.)
    return dict(id='Vinmin',voltage=100.,result={'mag':{'transformer':tr}},p={'temp_rise_limit':40.})


def evidence(path):
    xyz,c,b=cube()
    (path/'mesh').mkdir()
    (path/'inputs').mkdir()
    (path/'report.html').write_text('fixture')
    (path/'results.json').write_bytes(b'{}')
    np.savetxt(path/'mesh/mesh.nodes', np.column_stack((np.arange(1,len(xyz)+1), -np.ones(len(xyz)), xyz)))
    np.savetxt(path/'mesh/mesh.elements', np.column_stack((np.arange(1,len(c)+1),b,np.repeat(504,len(c)),c+1)),fmt='%d')
    geom = dict(source_geometry_sha256='a'*64,effective_geometry=dict(
        physical_sections=[layer('P',1,.005),layer('OUT1',2,.01)]))
    (path/'inputs/resolved-geometry.json').write_text(json.dumps(geom))
    hashes = [dict(path=f.relative_to(path).as_posix(),sha256=hashlib.sha256(f.read_bytes()).hexdigest())
              for f in path.rglob('*') if f.is_file()]
    (path/'artifact-manifest.json').write_text(json.dumps(dict(files=hashes)))
    return dict(report_path=str(path/'report.html'),geometry_sha256='a'*64,
        field_result_sha256=hashlib.sha256(b'{}').hexdigest(),model_conditions=dict(layers=[['P',1],['OUT1',1]]))


class HeatChecks(unittest.TestCase):
    def test_parallel_turns_interleaving_and_balance(self):
        layers=[layer('P',1,.01),layer('OUT1',2,.02),layer('P',3,.03)]
        layers[0]['bundles']*=2
        np.testing.assert_allclose(th._heat_sources(example(),layers),[0,0,.02,.0125,.03,.0375])
        bad=example()
        bad['result']['mag']['transformer']['P_total']=.6
        with self.assertRaisesRegex(ValueError,'不平衡'):
            th._heat_sources(bad,layers)
        with self.assertRaisesRegex(ValueError,'端口'):
            th._heat_sources(example(),layers[:1])

    def test_boundary_area_and_conservation(self):
        xyz,c,b=cube()
        # Exposed box 30 x 10 x 10 mm without the one air cube.
        area=th._exposure(xyz,th._surface(c[b>=2],len(xyz)),resolution=150)
        self.assertAlmostEqual(area.sum(),.0014,places=10)
        rows,temps,_,_=th._solve(xyz,c,b,[layer('P',1,.01),layer('OUT1',2,.02)],
            [example(),dict(example(2.),id='Vinmax')],th.DEFAULTS,None,lambda msg:None)
        np.testing.assert_allclose(temps['Vinmax']-25,2*(temps['Vinmin']-25),atol=1e-8)
        for r in rows:
            self.assertLess(r['residual'],1e-8)
            self.assertAlmostEqual(r['removed_W'],r['total_W'],places=9)

    def test_materials_and_cancel(self):
        for key,v in [('ambient_C',-273.15),('h_W_m2K',0),('axial_W_mK',float('inf')),('other',1)]:
            with self.assertRaises(ValueError):
                th.parameters({key:v})
        with self.assertRaises(CalculationCancelled):
            th.run_thermal('.',{},[],cancelled=lambda:True)

    def test_tampering_cannot_return_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            field=evidence(root)
            (root/'mesh/mesh.nodes').write_bytes(b'changed')
            r=th.run_thermal(root,field,[example()])
            self.assertEqual(r['status'],'failed')
            self.assertIn('不一致',summary(r))
            self.assertNotIn('report_path',r)

    def test_export_and_fixed_input(self):
        from joint_simulation_report import write_joint_report
        from joint_simulation_html import write_joint_html
        from joint_simulation_xlsx import write_joint_xlsx
        from docx import Document
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            rec=evidence(root)
            r=th.run_thermal(root,rec,[example(),dict(example(),id='Vinmax')],
                             {'ambient_C':32.,'h_W_m2K':1.},cancelled=lambda:False)
            self.assertEqual(r['status'],'complete',r.get('error'))
            self.assertTrue(r['exceeded'])
            self.assertEqual(len(r['cases']),1)
            self.assertIn('超出限值',summary(r))
            self.assertTrue(Path(r['report_path']).is_file())
            self.assertEqual(set(r['documents']),{'Word','Excel'},r.get('export_errors'))
            for name in r['documents'].values():
                self.assertTrue((Path(r['report_path']).parent/name).is_file())
            data=dict(thermal=r,stages=[],status='partial')
            write_joint_report(root/'joint.docx',data)
            doc=Document(root/'joint.docx')
            self.assertTrue(any('变压器本体热仿真' in p.text for p in doc.paragraphs))
            self.assertTrue(doc.inline_shapes)
            write_joint_xlsx(root/'joint.xlsx',data)
            book=load_workbook(root/'joint.xlsx')
            self.assertIn('场解·变压器热仿真',book.sheetnames)
            self.assertTrue(book['场解·变压器热仿真']._images)
            book.close()
            write_joint_html(root/'joint.html',data)
            page=(root/'joint.html').read_text('utf8')
            self.assertIn('变压器本体热仿真',page)
            self.assertIn('data:image/png;base64,',page)
            img=root/'变压器热仿真'/r['cases'][0]['image']
            img.write_bytes(b'stale')
            self.assertIsNone(verified_image(r,r['cases'][0],root))


if __name__=='__main__':
    unittest.main(verbosity=2)
