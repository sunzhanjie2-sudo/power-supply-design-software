"""Read-only desktop PCB inspection. Exports stay separate from the parasitic solver."""
import base64
from dataclasses import dataclass
from pathlib import Path
import re
import tempfile

from app_resources import resource_path
import pcb_project as pcb
from pcb_preview import make_html, winding_scene


@dataclass(frozen=True)
class Geometry:
    key: tuple
    copper: dict | None
    glb: bytes
    notes: tuple


def _silkscreen(cli, board, folder, copper, check):
    pcb.run_tool([cli,'pcb','export','svg','--mode-multi','--page-size-mode','1',
                  '--layers','F.Silkscreen,B.Silkscreen','--drill-shape-opt','0',
                  '--exclude-drawing-sheet','--black-and-white','-o',str(folder)+'/',board],check)
    # KiCad page mode 1 uses the same absolute mm coordinates as pcbnew.
    # Limit the raster area to the board, including drawings outside the sheet.
    x,y,u,v=copper['bounds']
    w,h=u-x,v-y
    scale=min(32,4096/max(w,h,.01))
    silk={}
    for side in ('F','B'):
        file=next(folder.glob('*-'+side+'_Silkscreen.svg'),None)
        if not file:
            continue
        text=file.read_text('utf8')
        text=text[text.index('<svg'):]
        attrs=f'width="{max(1,round(scale*w))}" height="{max(1,round(scale*h))}" viewBox="{x} {y} {w} {h}"'
        text,n=re.subn(r'width="[^"]+"\s+height="[^"]+"\s+viewBox="[^"]+"',attrs,text,count=1)
        if not n:
            raise ValueError('无法确认丝印的页面坐标')
        # Always drawn as a data image. Never insert a KiCad SVG into the document.
        silk[side]=base64.b64encode(text.replace('#000000','#ffffff').encode()).decode('ascii')
    copper['silk']=silk


def geometry(data,cli,cached=None,check=lambda:None,progress=lambda text:None):
    cli=Path(cli)
    if cli.name.lower()!='kicad-cli.exe' or not cli.is_file():
        raise ValueError('未找到 KiCad。请在「PCB 工程」选择 kicad-cli.exe，再刷新预览。')
    board=Path(data['board'])
    key=(str(board),data['sha'],str(cli),cli.stat().st_mtime_ns)
    if cached and cached.key==key:
        return cached
    copper,glb,notes=None,b'',[]
    with tempfile.TemporaryDirectory(prefix='pcb-export-') as tmp:
        folder=Path(tmp)
        target=folder/'board.glb'
        native=folder/'copper.json'
        progress('读取铜层、焊盘和过孔')
        try:
            pcb.run_tool([cli.with_name('python.exe'),'-I','-X','utf8',
                          resource_path('resources/pcb_preview/read_board.py'),board,native,'--preview'],check)
            raw=pcb.load(native)
            if raw['board_sha256']!=data['sha']:
                raise ValueError('图板已变化')
            copper=raw
        except (OSError,ValueError,KeyError) as exc:
            notes.append('2D 不可用，请检查 KiCad 自带的 Python。'+str(exc)[-180:])
        check()
        if copper:
            try:
                _silkscreen(cli,board,folder,copper,check)
            except (OSError,ValueError):
                notes.append('未能读取丝印。')
            if not copper['outline']:
                notes.append('板框未闭合，虚线仅标示外接范围。')
        check()
        progress('生成 KiCad 3D 装配')
        try:
            pcb.run_tool([cli,'pcb','export','glb','--include-tracks','--include-pads','--include-zones',
                          '--user-origin','0x0mm','-o',target,board],check)
            raw=target.read_bytes()
            if raw[:4]!=b'glTF' or len(raw)<20:
                raise ValueError('GLB 文件无效')
            glb=raw
        except (OSError,ValueError) as exc:
            notes.append('3D 不可用。'+str(exc)[-180:])
        if not glb and not copper:
            raise ValueError(' '.join(notes))
        check()
        if pcb.digest(board)!=data['sha']:
            raise ValueError('导出时图板已变化，请刷新预览')
        return Geometry(key,copper,glb,tuple(notes))


_METRICS={'voltage':('电压应力','V'),'peak_regular':('尖峰','V'),'peak':('尖峰','V'),
          'current_peak':('峰值电流','A'),'current_rms':('电流 RMS','A'),
          'current_avg':('平均电流','A'),'power':('耗散','W'),'ripple':('纹波 RMS','A')}


def operating_values(p,result):
    """Use the active case and the BOM's device identities, never replicate aggregate loss per part."""
    from component_management import stress_map
    rows={}
    for (ref,metric),(value,note) in stress_map(p,result).items():
        if value is not None and metric in _METRICS:
            label,unit=_METRICS[metric]
            rows.setdefault(ref,[]).append([label,f'{value:.4g} {unit}',note])
    if p.get('topology') in ('QR-FLYBACK','FLYBACK','FLYBACK-QR'):
        losses={'Q1':result['semi']['switch'].get('P_total'),'D_IN':result.get('P_din'),
                'T1':result.get('P_mag')}
        multi=bool(p.get('outputs') or p.get('feedback_mode')=='PSR-MP6005')
        for rail in result.get('outputs') or [dict(id=1,diode=result['semi'].get('diode'),P_dout=result.get('P_dout'))]:
            i=rail['id']
            losses[f'D_O{i}' if multi else 'D1']=(rail.get('diode') or {}).get('P_total')
            losses[f'D_B{i}' if multi else 'D_OUT']=rail.get('P_dout')
        for ref,value in losses.items():
            if value is not None and value>0:
                rows.setdefault(ref,[]).append(['损耗',f'{value:.4g} W','电路损耗模型'])
    return dict(vin=f"{result['op']['V_in']:g} V",rows=rows)


def build(link,cli,snapshot,focus='',cached=None,check=lambda:None,progress=lambda text:None):
    check()
    data=pcb.scan(link['board'],link.get('loop_file'))
    if data['sha']!=link.get('board_sha256'):
        raise ValueError('图板已改变，请在「PCB 工程」复核版本后重新关联。')
    notes=list(data['warnings'])
    if link.get('loop_sha256') and link['loop_sha256']!=data.get('loop_sha'):
        data['loops']=None
        notes.append('回路文件已更新或缺失，重新关联前不展示旧值。')
    cached=geometry(data,cli,cached,check,progress)
    progress('匹配位号、绕组和工况')
    scene,values=None,None
    if snapshot:
        p,result=snapshot
        try:
            scene=winding_scene(p,result)
        except (ValueError,TypeError,KeyError,OSError,AttributeError,IndexError):
            notes.append('绕组几何无法匹配，保留板上原模型。')
        try:
            values=operating_values(p,result)
        except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,IndexError):
            notes.append('本工况无可用的器件应力数据。')
    check()
    html=make_html(data,cached.glb,scene,focus,copper=cached.copper,values=values,
                   notes=notes+list(cached.notes))
    if (pcb.digest(data['board'])!=data['sha'] or
            data.get('loop_file') and pcb.digest(data['loop_file'])!=data['loop_sha']):
        raise ValueError('读取期间图板或回路文件已变化，请刷新预览。')
    check()
    return html,cached,data
