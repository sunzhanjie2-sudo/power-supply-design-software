"""Unit-level PCB link and the shared QR circuit, without an installed EDA tool."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import unittest
from unittest.mock import patch

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
import pcb_project as pc
from pcb_extraction import extract
from pcb_preview import make_html
import pcb_view_data as preview


class Bridge(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        self.board=self.folder/'qr.kicad_pcb'
        self.board.write_text('(kicad_pcb\n (footprint "D"\n (layer "B.Cu")\n (at 15 12 90)\n'
                              ' (property "Reference" "D2")\n (property "Value" "test</script>")\n (pad 1))\n)','utf8')
        (self.folder/'BOM.csv').write_text('ref,source_ref\nD2,D_SN1\n','utf8')
        self.loops=self.folder/'local-loops.json'
        self.record=dict(schema=pc.SCHEMA,board_sha256=pc.digest(self.board),groups={},
                         equivalents={k:dict(inductance_H=1.e-9*i,resistance_80_ohm=.001*i)
                         for i,k in enumerate(['P','MAIN','AUX','GATE','CLAMP','SRC'],1)},
                         foil_overlap={'SW_GND':{'capacitance_F':3e-12}})
        pc.write(self.loops,self.record)
        self.config=dict(topology='QR-FLYBACK',outputs=[{},{}],parasitic_config={'coss':80e-12,
                         'rails':{'OUT1':{'cj':5e-12}},'lp_pcb':.7e-9})

    def test_board_and_net_mapping_and_escaped_data(self):
        d=pc.scan(self.folder)
        self.assertEqual(d['parts'][0]['source'],'D_SN1')
        self.assertEqual(d['parts'][0]['at'],[15,12])
        self.assertEqual(d['parts'][0]['angle'],90)
        view=make_html(d,b'glTF'+bytes(20))
        self.assertNotIn('test</script>',view)
        self.assertIn('test\\u003c/script>',view)

    def test_refresh_required(self):
        d=pc.scan(self.folder)
        self.loops.write_text(self.loops.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'更改'):
            pc.propose(d,self.config)

    def test_preview_does_not_apply_or_display_changed_loops(self):
        link=pc.binding(pc.scan(self.board))
        before=deepcopy(link)
        self.loops.write_text(self.loops.read_text()+' ')
        two_d=preview.Geometry((),{'layers':['F.Cu','B.Cu']},b'',())
        with patch.object(preview,'geometry',return_value=two_d):
            html,_,data=preview.build(link,'',None)
        self.assertIsNone(data['loops'])
        self.assertIn('重新关联前不展示旧值',html)
        self.assertEqual(link,before)
        for mode in ('3d','2d','layers','loops'):
            self.assertIn('data-mode="'+mode+'"',html)
        self.assertNotIn('@@DATA@@',html)
        self.assertNotIn('/*STYLE*/',html)
        self.assertNotIn('/*VIEWER*/',html)

    def test_preview_stale_board_or_cancel_never_starts_export(self):
        link=pc.binding(pc.scan(self.board))
        with patch.object(preview,'geometry') as geometry:
            def cancel():
                raise InterruptedError
            with self.assertRaises(InterruptedError):
                preview.build(link,'',None,check=cancel)
            self.board.write_text(self.board.read_text(encoding='utf8')+' ',encoding='utf8')
            with self.assertRaisesRegex(ValueError,'图板已改变'):
                preview.build(link,'',None)
            geometry.assert_not_called()

    def test_unchanged_copper_skips_kicad(self):
        data=pc.scan(self.board)
        cli=self.folder/'kicad-cli.exe'
        cli.write_bytes(b'')
        copper=preview.Geometry((data['board'],data['sha'],str(cli),cli.stat().st_mtime_ns),{},b'',())
        with patch.object(pc,'run_tool') as launch:
            self.assertIs(preview.geometry(data,cli,copper),copper)
            launch.assert_not_called()
        self.board.write_text('(kicad_pcb)')
        d=pc.scan(self.board)
        self.assertIsNone(d['loops'])
        self.assertTrue(d['warnings'])
        with self.assertRaisesRegex(ValueError,'缺少'):
            pc.propose(d,self.config)
        with self.assertRaisesRegex(ValueError,'同一版本'):
            pc.validate_loops(self.record,'0'*64)

    def test_overwrite_and_restore(self):
        d=pc.scan(self.board)
        cfg=pc.propose(d,self.config)
        self.assertEqual(cfg,pc.propose(d,cfg))
        self.assertEqual(cfg[pc.LINK]['before'],self.config['parasitic_config'])
        raw=cfg['parasitic_config']
        self.assertEqual((raw['coss'],raw['lp_pcb'],raw['mode']),(80e-12,1e-9,'fast'))
        self.assertEqual(raw['rails']['OUT1']['cj'],5e-12)
        self.assertNotIn('SRC',raw['pcb_network'])
        self.assertEqual(pc.circuit_values(cfg,'SW_GND'),(3e-12,None))
        tr=dict(I_rms_p=2,windings=[dict(id=1,I_rms=1.)])
        self.assertAlmostEqual(sum(pc.copper_estimates({'mag':{'transformer':tr}},cfg).values()),.006)
        other=pc.propose(d,dict(self.config,topology='FLYBACK'))['parasitic_config']
        self.assertEqual(other['mode'],'transient')
        self.assertNotIn('pcb_network',other)
        with self.assertRaisesRegex(ValueError,'路数'):
            pc.propose(d,dict(self.config,outputs=[{}]))
        with self.assertRaisesRegex(ValueError,'SSR'):
            pc.propose(d,dict(self.config,feedback_mode='PSR'))
        self.assertEqual(self.config['parasitic_config']['lp_pcb'],.7e-9)

    def test_no_duplicate_and_physical_network(self):
        for bad in [float('nan'),float('inf'),-1,True]:
            with self.assertRaises(ValueError):
                pc.network(dict(board_sha256='a'*64,GATE={'L':bad,'R':0.}))
        with self.assertRaises(ValueError):
            pc.network(dict(board_sha256='a'*64,FEED={'L':1e-9,'R':0.}))
        with self.assertRaises(ValueError):
            pc.validate_loops(dict(self.record,group_order=['P','A'],partial_H=[[1e-9,2e-9],[2e-9,1e-9]]),
                              self.record['board_sha256'])
        self.record['equivalents']['OUT2']=self.record['equivalents']['AUX']
        pc.write(self.loops,self.record)
        with self.assertRaisesRegex(ValueError,'重复'):
            pc.propose(pc.scan(self.folder),self.config)

    def test_tracks_resistance_overlap_and_step(self):
        rect=[[0,0],[10,0],[10,2],[0,2]]
        pads=[dict(ref='X.'+str(i+1),at=[x,1],size=[1.,1.],net='n',drill_mm=0.,
                   layers={'F':[dict(circle=[x,1],radius=.5)]}) for i,x in enumerate([0,10])]
        pads.append(dict(pads[0],ref='G.1',net='g'))
        board=dict(ports=pads,board_sha256='2'*64,layers=['F','B'],vias=[],
                   tracks=[dict(id='x',net='n',a=[0,1],b=[10,1],layer='F',width=1.)],
                   shapes=[dict(net=n,layer=l,shell=rect) for n,l in [('n','F'),('g','B')]])
        spec=dict(stack=dict(z_mm={'F':0.,'B':-.55},thickness_mm={'F':.05,'B':.05},
                             er=4.,via_plating_mm=.025),groups={'primary':[['X.1','X.2']]},
                  equivalents={'P':dict(magnetic_loop=['primary'],resistive_groups=['primary'])},
                  capacitance={'SW_GND':['X.1','G.1']})
        r=extract(board,spec)
        pc.validate_loops(r,board['board_sha256'])
        self.assertAlmostEqual(r['equivalents']['P']['resistance_20_ohm'],1.724e-5*10/.05)
        self.assertAlmostEqual(r['foil_overlap']['SW_GND']['capacitance_F']*1e12,8.8541878128e-3*4*20/.5)
        self.assertGreater(r['partial_H'][0][0],0.)
        broken=deepcopy(board)
        broken['ports'][0]['net']='x'
        with self.assertRaisesRegex(ValueError,'网络'):
            extract(broken,spec)

    def test_native_schematic_and_cir_use_shared_copper(self):
        from design_engine.specification import load_spec
        from design_engine.service import calculate_parameters
        from qr_spice_export import project_files
        from pcb_spice import insert_network
        p=load_spec(pc.load(root/'examples/90W_QR_L6565_300V_TUNED.json'))
        p['parasitic_config']={'mode':'fast','lp_pcb':11e-9}
        bundle=calculate_parameters(p,analysis='endpoints',include_loop=False,include_cross_regulation=False).runtime_bundle()
        files=project_files(p,bundle=bundle)
        net=dict(board_sha256='3'*64,**{k:{'L':3.6e-9,'R':.001} for k in pc.EXTENDED},
                 SW_GND=11e-12,RECT_GND=7e-12,bypass_F=22e-9)
        import re
        files['support.inc']=re.sub(rb'(?m)^XC_IN\d+ [^\n]+\n',b'',files['support.inc'])
        files['support.inc']+=b'\nXC_IN3 vin_bus 0 GPWR_CAP C=2.2e-8 ESR=0.026 ESL=1e-9 ACT=1\n'
        meta=json.loads(files['manifest.json'])
        insert_network(files,meta,net)
        self.assertEqual(meta['pcb_bypass'],'XC_IN3')
        self.assertNotIn(b'C_PCB_HF ',files['parasitics.inc'])
        self.assertIn(b'XC_IN3 vin_bus 0',files['support.inc'])
        for node in (b'pcb_cs',b'pcb_drv',b'pcb_bulk',b'pcb_sn'):
            for key in ('Flyback.asc','power_stage.inc','parasitics.inc'):
                self.assertIn(node,files[key])
        self.assertIn(b'vcs_peak MAX V(pcb_cs)',files['analysis.inc'])
        self.assertEqual(files['analysis.inc'].count(b'.tran '),1)
        self.assertFalse(b' uic startup' in files['analysis.inc'])
        self.assertEqual(files['parasitics.inc'].count(b'L_PCB_'),4)


if __name__=='__main__':
    unittest.main(verbosity=2)
