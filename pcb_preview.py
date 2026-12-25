"""Export a local, self-contained PCB inspection view. No web server or CDN."""
import base64
import json
from pathlib import Path
import re

from app_resources import resource_path
from pcb_project import LOOPS, CAPS, digest, run_tool


def winding_scene(parameters,result):
    """Use the published solve even when the magnetic tab has never been drawn."""
    from transformer_preview_scene import build_scene
    from winding_layout import transformer_windings
    tr=(result.get('mag') or {}).get('transformer') or {}
    if not tr or not parameters.get('winding_config'):
        return None
    return build_scene(tr.get('core') or parameters.get('core_choice'),
                       transformer_windings(result),parameters['winding_config'],gap=tr.get('gap_design'))


def _payload(data,scene,focus):
    loops=data.get('loops') or {}
    groups=loops.get('groups',{})
    paths={}
    for key,row in loops.get('equivalents',{}).items():
        sections=[section for name in row.get('magnetic_loop',[]) for section in groups.get(name,[])]
        edges=[(edge['a'],edge['b']) for section in sections for edge in section.get('edges',[])]
        paths[key]=dict(name=LOOPS.get(key,key),nH=row['inductance_H']*1e9,
                        mOhm=row['resistance_80_ohm']*1e3,edges=edges,
                        ports=[section.get('ports',[]) for section in sections])
    caps=[dict(name=CAPS.get(k,k),pF=v['capacitance_F']*1e12) for k,v in loops.get('foil_overlap',{}).items()]
    thermal=data.get('thermal') or {}
    cases=thermal.get('cases') or {}
    if cases and digest(thermal['file'])!=thermal['sha256']:
        raise ValueError('热记录有变化，请刷新工程')
    part=next((r for r in data['parts'] if r['ref']=='T1' and r['at']),None)
    # Only substitute an identified core and turn set. Missing geometry stays missing.
    if scene:
        model=(scene.get('core') or {}).get('model')
        ratio=':'.join(str(w['turns']) for w in scene['windings'])
        if (not part or not model or not scene.get('core_mesh') or scene.get('stale') or
                model not in part['value'] or not re.search(r'(?<!\d)'+re.escape(ratio)+r'(?!\d)',part['value'])):
            scene=None
    return dict(name=Path(data['board']).stem,revision=data['revision'],sha=data['sha'],
                parts=data['parts'],paths=paths,caps=caps,thermal=cases,transformer=scene,focus=focus)


def make_html(data,glb,scene=None,focus='',*,copper=None,values=None,notes=()):
    if (glb or not copper) and (glb[:4]!=b'glTF' or len(glb)<20):
        raise ValueError('KiCad 未输出有效的 GLB 模型')
    root=resource_path('resources/pcb_preview')
    html=(root/'index.html').read_text('utf-8')
    model=_payload(data,scene,focus)
    model.update(copper=copper, values=values or {}, notes=list(notes))
    payload=json.dumps(model,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    js=(root/'viewer.bundle.js').read_text('utf-8')
    return (html.replace('/*STYLE*/',(root/'inspector.css').read_text('utf-8'))
            .replace('/*VIEWER*/',js.replace('</script','<\\/script'))
            .replace('@@GLB@@',base64.b64encode(glb).decode('ascii'))
            .replace('@@DATA@@',payload.replace('<','\\u003c').replace('&','\\u0026')))


def write_preview(data,cli,folder,scene=None,focus='',check=lambda:None):
    folder=Path(folder)
    folder.mkdir(parents=True,exist_ok=True)
    target=folder/'PCB-3D.glb'
    if target.exists():
        raise ValueError('请使用新的预览目录')
    def verify():
        check()
        if digest(data['board'])!=data['sha'] or (data.get('loop_file') and digest(data['loop_file'])!=data['loop_sha']):
            raise ValueError('图板或提取结果已变化，请刷新工程')
    verify()
    run_tool([cli,'pcb','export','glb','--include-tracks','--include-pads','--include-zones',
              '--user-origin','0x0mm','-o',target,data['board']],check)
    verify()
    html=make_html(data,target.read_bytes(),scene,focus)
    verify()
    output=folder/'PCB-3D.html'
    output.write_text(html,encoding='utf-8')
    return output
