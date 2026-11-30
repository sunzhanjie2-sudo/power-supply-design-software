"""Actual native canvas gestures, at different zoom levels, and saved layout."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import system_workspace as model
from network_layout import NetworkGeometry, WIDTH, diode_point


class CanvasChecks(unittest.TestCase):
    def test_load_or_bus_and_diode_drag_with_zoom_keep_electrical_results(self):
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        import tkinter as tk
        from system_workspace_ui import SystemWorkspace
        root=tk.Tk();errors=[];root.report_callback_exception=lambda *e:errors.append(str(e[1]))
        app=None
        try:
            app=SystemWorkspace(root,recovery=False);app.initialize();app.load_example();root.update()
            original=model.checks(app.project)
            connections=copy.deepcopy(app.project['connections'])
            def drag(world,dx,dy):
                # Bring the chosen world point into view without altering it.
                app.canvas.xview_moveto(0);app.canvas.yview_moveto(0);root.update()
                region=app.canvas.cget('scrollregion').split()
                app.canvas.xview_moveto(max(0,(world['x']*app.zoom-160)/float(region[2])))
                app.canvas.yview_moveto(max(0,(world['y']*app.zoom-180)/float(region[3])))
                app.draw();root.update()
                x=round(world['x']*app.zoom-app.canvas.canvasx(0));y=round(world['y']*app.zoom-app.canvas.canvasy(0))
                retained_wires = dict(app._edge_items)
                app.canvas.event_generate('<ButtonPress-1>',x=x,y=y)
                app.canvas.event_generate('<B1-Motion>',x=round(x+dx*app.zoom),y=round(y+dy*app.zoom))
                app.flush_draw()
                root.update()
                self.assertEqual(app._edge_items, retained_wires)
                app.canvas.event_generate('<ButtonRelease-1>',x=round(x+dx*app.zoom),y=round(y+dy*app.zoom));root.update()
            for zoom in (.75,1.35):
                app.set_zoom(zoom);root.update()
                for key in ('load:LOAD-01','junction:OR-01'):
                    before=dict(app.project['layout']['nodes'][key])
                    drag(dict(x=before['x']+120,y=before['y']+54),45,28)
                    after=app.project['layout']['nodes'][key]
                    self.assertAlmostEqual(after['x']-before['x'],45,delta=2)
                    self.assertAlmostEqual(after['y']-before['y'],28,delta=2)
                for key, (_, _, point) in app.nodes.items():
                    x1, y1, x2, y2 = app.canvas.bbox('preview:'+key)
                    self.assertGreaterEqual(x1, (point['x']+190)*zoom-2)
                    self.assertLessEqual(x2, (point['x']+292)*zoom+2)
                    self.assertGreaterEqual(y1, (point['y']+26)*zoom-2)
                    self.assertLessEqual(y2, (point['y']+84)*zoom+2)
                edge=next(e for e in app.project['connections'] if e['mode']=='diode')
                before=diode_point(app.project,edge)
                drag(before,40,36)
                after=app.project['layout']['diodes'][edge['id']]
                self.assertAlmostEqual(after['x']-before['x'],40,delta=2)
                self.assertAlmostEqual(after['y']-before['y'],36,delta=2)
            self.assertEqual(app.project['connections'],connections)
            self.assertEqual(model.checks(app.project),original)
            with tempfile.TemporaryDirectory() as d:
                path=Path(d)/'自由画布.json';model.save_project(app.project,path)
                self.assertEqual(model.load_project(path)['layout'],app.project['layout'])
            self.assertFalse(errors,errors)
            app.fit_canvas();root.update()
            from PIL import ImageGrab
            out=ROOT/'artifacts/qa/canvas_studio_20261031';out.mkdir(parents=True,exist_ok=True)
            ImageGrab.grab(bbox=(root.winfo_rootx(),root.winfo_rooty(),root.winfo_rootx()+root.winfo_width(),root.winfo_rooty()+root.winfo_height())).save(out/'desktop.png')
        finally:
            if app and app._draw_job is not None:root.after_cancel(app._draw_job)
            root.destroy()

    def test_layout_prunes_stale_diodes_and_rejects_invalid_coordinates(self):
        p=model.load_project(ROOT/'examples/SYSTEM_AUX_ORING.json')
        e=p['connections'][0];p['layout']['diodes']={e['id']:dict(x=385,y=210),'removed':dict(x=30,y=40)}
        result=model.normalize_project(p)
        self.assertEqual(result['layout']['diodes'],{e['id']:dict(x=385.,y=210.)})
        result['layout']['diodes'][e['id']]['x']=float('nan')
        with self.assertRaises(ValueError):model.normalize_project(result)

    def test_compact_arrangement_preserves_ports_and_uses_rectilinear_routes(self):
        project = model.load_project(ROOT/'examples/SYSTEM_STAGED_STARTUP.json')
        evidence = model.checks(project)
        previous_width = NetworkGeometry(project).bounds()[2]
        model.auto_layout(project)
        geometry = NetworkGeometry(project)
        self.assertLess(geometry.bounds()[2], previous_width * .6)
        self.assertEqual(model.checks(project), evidence)
        for edge in project['connections']:
            start, end = geometry.endpoints(edge)
            routes = geometry.routes(edge, geometry.boxes())
            self.assertEqual(routes[0][0], start)
            self.assertEqual(routes[-1][-1], end)
            self.assertEqual(start[0], project['layout']['nodes'][edge['source']['kind']+':'+edge['source']['id']]['x']+WIDTH)
            for path in routes:
                self.assertTrue(all(a[0] == b[0] or a[1] == b[1] for a, b in zip(path, path[1:])))

    def test_independent_outputs_have_distinct_elbows(self):
        loads = [{'id': f'LD{i}'} for i in range(1, 7)]
        converter = {'id': 'PSU', 'rails': [{} for _ in loads]}
        points = {'unit:PSU': dict(x=36, y=34)}
        points.update((f"load:{node['id']}", dict(x=410, y=180+140*i)) for i, node in enumerate(loads))
        edges = [dict(id=f'L{i}', source=dict(id='PSU', kind='unit', output=i), target=node['id'], mode='direct')
                 for i, node in enumerate(loads, 1)]
        geometry = NetworkGeometry(dict(units=[converter], loads=loads, connections=edges,
                                         layout=dict(nodes=points)))
        lead_tracks = []
        for edge in edges:
            path, = geometry.routes(edge, geometry.boxes())
            lead_tracks.append(path[1][0])
            self.assertGreater(path[1][0], path[0][0])
        self.assertEqual(len(set(lead_tracks)), len(edges))


if __name__=='__main__':unittest.main(verbosity=2)
