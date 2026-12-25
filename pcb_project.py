"""Read-only association of one power unit with a revision of a KiCad board."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from datetime import datetime
from uuid import uuid4
import csv
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time

from app_resources import resource_path

LINK='__pcb_link'
LOOPS={'P':'原边铜路','SRC':'公共源极','MAIN':'主整流','AUX':'辅助整流',
       'GATE':'栅极驱动','CLAMP':'RCD 充电','FEED':'输入旁路'}
CAPS={'SW_GND':'开关节点对原边地','RECT_GND':'整流节点对副边地'}
EXTENDED={'GATE','SRC','CLAMP','FEED'}
RAILS={'MAIN':'OUT1','AUX':'OUT2'}
SCHEMA='pcb-loop-peec.v1'


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def load(path):
    return json.loads(Path(path).read_bytes())


def write(path,data):
    Path(path).write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2),encoding='utf-8')


def find_cli():
    from shutil import which
    candidates=[]
    for drive in ('C:','D:','E:'):
        root=Path(drive+'/Program Files/KiCad')
        if root.is_dir():
            candidates.extend(sorted(root.glob('*/bin/kicad-cli.exe'),reverse=True))
        candidates.append(Path(drive+'/KiCad/bin/kicad-cli.exe'))
    candidates.extend(Path(s) for s in [which('kicad-cli')] if s)
    return next((str(x) for x in candidates if x.is_file()),'')


def find_board(path):
    path=Path(path).expanduser().resolve(strict=True)
    if path.is_dir():
        for where in (path,path/'KiCad'):
            candidates=list(where.glob('*.kicad_pcb'))
            if len(candidates)==1:
                return candidates[0]
            if candidates:
                raise ValueError('此目录有多块板，请直接选择对应的 .kicad_pro 或 .kicad_pcb')
        landing=path/'开始查看.md'
        if landing.is_file():
            links=re.findall(r'\]\(<?([^\)\n<>]+\.kicad_pro)>?\)',landing.read_text('utf-8-sig'))
            if len(links)==1:
                selected=(path/links[0]).resolve()
                if selected.is_relative_to(path) and selected.is_file():
                    return find_board(selected)
        raise ValueError('目录没有唯一图板，请选择 KiCad 工程文件')
    if path.suffix.lower() not in ('.kicad_pcb','.kicad_pro','.kicad_sch'):
        raise ValueError('需要 KiCad 的工程、图板或同名原理图')
    return path.with_suffix('.kicad_pcb').resolve(strict=True)


def _positive(v, label, *, zero=False):
    if isinstance(v,bool) or not isinstance(v,(float,int)) or not math.isfinite(v) or v<0 or (not zero and not v):
        raise ValueError(label+' 不是有效的 SI 数值')
    return float(v)


def _hex(s):
    return isinstance(s,str) and bool(re.fullmatch('[a-f0-9]{64}',s))


def validate_loops(data,sha):
    if not isinstance(data,dict) or data.get('schema')!=SCHEMA:
        raise ValueError('需要 pcb-loop-peec.v1 回路提取 JSON')
    if not _hex(sha) or data.get('board_sha256')!=sha:
        raise ValueError('图板与提取记录不属于同一版本。请用本版端口重新提取')
    if not data.get('equivalents'):
        raise ValueError('提取记录没有等效回路')
    for key,row in data['equivalents'].items():
        _positive(row['inductance_H'],key)
        _positive(row['resistance_80_ohm'],key,zero=True)
    for key,row in data.get('foil_overlap',{}).items():
        _positive(row['capacitance_F'],key,zero=True)
    if 'partial_H' in data:
        import numpy as np
        order=data['group_order']
        matrix=np.asarray(data['partial_H'],dtype=float)
        if (len(order)>128 or not order or len(set(order))!=len(order) or
                matrix.shape!=(len(order),len(order)) or not np.isfinite(matrix).all() or
                not np.allclose(matrix,matrix.T,rtol=1e-8,atol=1e-16) or np.linalg.eigvalsh(matrix).min() < -1e-15):
            raise ValueError('铜路电感矩阵未通过对称性或能量检查')
        for key,row in data['equivalents'].items():
            if 'magnetic_loop' in row:
                idx=[order.index(g) for g in row['magnetic_loop']]
                value=matrix[np.ix_(idx,idx)].sum()-sum(matrix[order.index(g),order.index(g)] for g in row.get('subtract_self',[]))
                if not math.isclose(value,row['inductance_H'],rel_tol=1e-6,abs_tol=1e-16):
                    raise ValueError(key+' 等效电感与矩阵不一致')
    return data


def network(raw):
    """Allow only numeric rail-independent elements in the QR circuit extension."""
    allowed=EXTENDED | set(CAPS) | {'board_sha256','bypass_F'}
    if not isinstance(raw,dict) or set(raw)-allowed or not _hex(raw.get('board_sha256')):
        raise ValueError('PCB 网络标识或字段错误')
    result={'board_sha256':raw['board_sha256']}
    for key in EXTENDED.intersection(raw):
        row=raw[key]
        if not isinstance(row,dict) or set(row)!={'L','R'}:
            raise ValueError(key+' 铜路须含 L 与 R')
        result[key]=dict(L=_positive(row['L'],key),R=_positive(row['R'],key,zero=True))
    for key in (set(CAPS)|{'bypass_F'}).intersection(raw):
        result[key]=_positive(raw[key],key,zero=key!='bypass_F')
    if ('FEED' in result)!=('bypass_F' in result):
        raise ValueError('输入旁路必须同时具备馈线和局部电容')
    return result


def _bom(board):
    path=board.parent/'BOM.csv'
    if not path.is_file():
        return {}
    with path.open('r',encoding='utf-8-sig',newline='') as f:
        return {r['ref']:r for r in csv.DictReader(f) if r.get('ref')}


def footprint_rows(board):
    # This small read-only index works even without a KiCad installation.
    text=Path(board).read_text('utf-8-sig')
    rows=[]
    bom=_bom(board)
    for part in re.split(r'(?m)^\s*\(footprint\s+',text)[1:]:
        part=part.split('(pad ',1)[0]
        def token(pattern,default=''):
            hit=re.search(pattern,part)
            return hit[1] if hit else default
        ref=token(r'\(property\s+"Reference"\s+"([^"]+)"') or token(r'\(fp_text\s+reference\s+"?([^\s")]+)')
        if not ref:
            continue
        pos=re.search(r'\(at\s+([-+.\d]+)\s+([-+.\d]+)(?:\s+([-+.\d]+))?',part)
        item=bom.get(ref,{})
        rows.append(dict(ref=ref,source=item.get('source_ref') or ref,
                         value=token(r'\(property\s+"Value"\s+"([^"]*)"') or item.get('value',''),
                         layer=token(r'\(layer\s+"([^"]+)"'),angle=float(pos[3] or 0) if pos else 0.,
                         at=[float(pos[1]),float(pos[2])] if pos else None))
    return sorted(rows,key=lambda r:re.sub(r'\d+',lambda x:x[0].zfill(7),r['ref']))


def _near(board):
    root=board.parent.parent if board.parent.name.lower()=='kicad' else board.parent
    return root,root/'图板复核'


def thermal_evidence(board,sha):
    area=_near(board)[0]/'核查'
    heat=area/'Elmer热核查.json'
    csv_path=area/'全器件与磁件热裕量.csv'
    if not (heat.is_file() and csv_path.is_file()):
        return {}
    field=load(heat)
    if field.get('board_sha256')!=sha:
        return {}
    cases={}
    with csv_path.open(encoding='utf-8-sig',newline='') as f:
        for r in csv.DictReader(f):
            ref=r['对象'].split()[0]
            row=dict(name=r['对象'],rise=float(r['温升_K']),limit=float(r['限值_K']),
                     temp=float(r['温度_C']),basis=r['口径'],power=float(r['功耗_W']))
            hottest=cases.setdefault(r['工况'],{})
            if ref not in hottest or hottest[ref]['rise']<row['rise']:
                hottest[ref]=row
    return dict(cases=cases,file=str(csv_path),sha256=digest(csv_path),source='同目录 Elmer 核查与热裕量表 · 归档结果')


def scan(path,loop_file=None):
    board=find_board(path)
    root,review=_near(board)
    sha=digest(board)
    data=dict(board=str(board),sha=sha,revision=root.name,parts=footprint_rows(board),loops=None,
              thermal={},warnings=[],ports='',loop_file='',input='',tools={})
    for key,kind in [('工程','.kicad_pro'),('原理图','.kicad_sch')]:
        file=board.with_suffix(kind)
        if file.is_file():
            data['tools'][key]=str(file)
    choices=[f for f in (root/'设计计算').glob('*.json') if not f.name.startswith('02-')
             and f.stat().st_size<5_000_000]
    def design_file(file):
        try:
            obj=load(file)
            return isinstance(obj,dict) and 'topology' in obj and 'V_out' in obj and 'parasitic_config' in obj
        except (OSError,ValueError):
            return False
    choices=[f for f in choices if design_file(f)]
    if len(choices)==1:
        data['input']=str(choices[0])
    for file in [review/'提取端口.json',board.parent/'ports.json',root/'ports.json']:
        if file.is_file():
            data['ports']=str(file)
            break
    candidates=[Path(loop_file)] if loop_file else [review/'local-loops.json',board.parent/'local-loops.json',root/'local-loops.json']
    for file in candidates:
        if file.is_file():
            try:
                data['loops']=validate_loops(load(file),sha)
                data['loop_file']=str(file.resolve())
                data['loop_sha']=digest(file)
            except (KeyError,ValueError,TypeError,AttributeError) as exc:
                data['warnings'].append('回填已停用。'+str(exc))
            break
    try:
        data['thermal']=thermal_evidence(board,sha)
    except (ValueError,KeyError,OSError,IndexError,TypeError):
        data['warnings'].append('热记录不完整，已跳过')
    return data


def binding(data,applied=None):
    link=dict(board=data['board'],board_sha256=data['sha'],loop_file=data['loop_file'],
              loop_sha256=data.get('loop_sha',''),ports=data['ports'])
    if applied:
        link['applied']=deepcopy(applied)
    return link


def _check_inputs(data,config):
    if config.get('topology') not in ('QR-FLYBACK','FLYBACK','ACF-FORWARD'):
        raise ValueError('此拓扑仅支持关联和预览。回填支持 QR、定频反激和有源钳位正激')
    if config.get('feedback_mode','SSR')!='SSR':
        raise ValueError('当前瞬态入口仅支持 SSR')
    if config['topology']=='ACF-FORWARD' and not config.get('coupling_config',{}).get('enabled'):
        raise ValueError('正激须先启用两两耦合物理模型')
    count=len(config.get('outputs') or [None])
    loops=data.get('loops')
    if not loops:
        raise ValueError('缺少当前图板的有效提取记录')
    for file,val in [(data['board'],data['sha']),(data['loop_file'],data['loop_sha'])]:
        if digest(file)!=val:
            raise ValueError('图板或寄生文件已更改。请刷新后重新核对')
    eq=validate_loops(loops,data['sha'])['equivalents']
    rails={}
    for key,row in eq.items():
        dest=RAILS.get(key,key)
        if re.fullmatch('OUT[1-6]',dest):
            if dest in rails:
                raise ValueError(dest+' 存在重复回填端口')
            rails[dest]=row
    if 'P' not in eq or set(rails)!={f'OUT{i+1}' for i in range(count)}:
        raise ValueError('回路与当前输出路数不一致。需要 P 和逐路 OUT1…OUTn，MAIN 对应 OUT1，AUX 对应 OUT2')
    if data.get('input'):
        spec=load(data['input'])
        for key in ('topology','core_choice','Np'):
            if spec.get(key) and config.get(key) and spec[key]!=config[key]:
                raise ValueError('与同版设计输入的 '+key+' 不一致，请先打开该板的计算器 JSON')
        if spec.get('outputs') and config.get('outputs'):
            if [w.get('Ns') for w in spec['outputs']]!=[w.get('Ns') for w in config['outputs']]:
                raise ValueError('输出顺序或副边匝数不匹配，请先打开同版设计输入')
    return eq,rails


def propose(data,config):
    """Return an independent copy. Overwrite copper terms, preserve all device terms."""
    from parasitics import normalize
    eq,rails=_check_inputs(data,config)
    updated=deepcopy(config)
    raw=updated.setdefault('parasitic_config',{})
    # Materialising the old optional parasitics must not change a legacy
    # user-specified diode capacitance.
    raw.setdefault('cj_default',float((config.get('spice_config') or {}).get('diode_cj_pf',20))*1e-12)
    multi_qr=config['topology']=='QR-FLYBACK' and len(rails)>1
    raw.update(mode='fast' if multi_qr else 'transient',
               lp_pcb=eq['P']['inductance_H'],rp_pcb=eq['P']['resistance_80_ohm'])
    for name,row in rails.items():
        raw.setdefault('rails',{}).setdefault(name,{}).update(l_pcb=row['inductance_H'],r_pcb=row['resistance_80_ohm'])
    raw.pop('pcb_network',None)
    if config['topology']=='QR-FLYBACK':
        extra={'board_sha256':data['sha']}
        for key in EXTENDED.intersection(eq):
            if key=='SRC' and 'common_source' not in eq['P'].get('subtract_self',[]):
                continue
            if key=='FEED':
                # A feed only exists with a separate, locally populated bypass.
                bypass=next((r for r in data['parts'] if r['source']=='C_HF'),None)
                cap=re.match(r'^([0-9]+(?:\.\d+)?)\s*([pnumµ])(?:F|/|$)',bypass['value']) if bypass else None
                if not cap:
                    continue
                endpoints={p for pair in data['loops']['groups'].get('feed',[]) for p in pair['ports']}
                if not {bypass['ref']+'.1',bypass['ref']+'.2'}.issubset(endpoints):
                    continue
                extra['bypass_F']=float(cap[1])*{'p':1e-12,'n':1e-9,'u':1e-6,'µ':1e-6,'m':1e-3}[cap[2]]
                from capacitor_banks import bank
                caps=bank(config,'input')
                matches=[i for i,r in enumerate(caps) if math.isclose(r['C'],extra['bypass_F'],rel_tol=1e-8)]
                if (matches and (len(matches)>1 or matches[0]<2)) or (len(caps)>2 and not matches):
                    raise ValueError('局部旁路与输入电容表无法一一对应。请将该电容单独列为第 3 颗或之后的支路。')
            extra[key]=dict(L=eq[key]['inductance_H'],R=eq[key]['resistance_80_ohm'])
        for key,row in data['loops'].get('foil_overlap',{}).items():
            if key in CAPS:
                extra[key]=row['capacitance_F']
        raw['pcb_network']=network(extra)
    updated['parasitic_config']=normalize(raw)
    updated[LINK]=binding(data,updated['parasitic_config'])
    old=config.get(LINK) or {}
    previous=config.get('parasitic_config') or {}
    if old.get('applied')==previous and 'before' in old:
        previous=old['before']
    updated[LINK]['before']=deepcopy(previous)
    return updated


def circuit_values(config,key):
    """Selected board contributions only. Device parameters never enter this table."""
    raw=config.get('parasitic_config') or {}
    if key=='P':
        return raw.get('lp_pcb'),raw.get('rp_pcb')
    if re.fullmatch('OUT[1-6]',RAILS.get(key,key)):
        rail=raw.get('rails',{}).get(RAILS.get(key,key),{})
        return rail.get('l_pcb'),rail.get('r_pcb')
    pcb=raw.get('pcb_network',{})
    if key in EXTENDED:
        row=pcb.get(key,{})
        return row.get('L'),row.get('R')
    return pcb.get(key),None


def copper_estimates(result,config):
    """Separate I²R diagnostic at the winding RMS operating point. Never add twice to efficiency."""
    t=(result.get('mag') or {}).get('transformer') or {}
    if t.get('I_rms_p') is None or not config.get('parasitic_config'):
        return {}
    currents={'P':t['I_rms_p'],'SRC':t['I_rms_p']}
    currents.update({'OUT'+str(w['id']):w['I_rms'] for w in t.get('windings',[]) if w.get('I_rms') is not None})
    values={}
    for key,rms in currents.items():
        _,r=circuit_values(config,key)
        if r is not None:
            values[key]=float(rms)**2*r
    return values


def run_tool(args,check,timeout=180):
    with tempfile.TemporaryFile() as log:
        proc=subprocess.Popen(list(map(str,args)),stdout=log,stderr=subprocess.STDOUT,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        start=time.monotonic()
        try:
            while proc.poll() is None:
                check()
                if time.monotonic()-start>timeout:
                    raise ValueError('KiCad 运行超时')
                time.sleep(.1)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        if proc.returncode:
            log.seek(max(0,log.tell()-1000))
            raise ValueError('KiCad 未完成。'+log.read().decode('utf-8','replace').strip())


def task_folder(base):
    path=Path(base).expanduser().resolve()/('PCB-'+datetime.now().strftime('%Y%m%d-%H%M%S-')+uuid4().hex[:6])
    path.mkdir(parents=True,exist_ok=False)
    return path


def reextract(data,cli,folder,check=lambda:None,progress=lambda msg:None):
    from pcb_extraction import extract
    py=Path(cli).with_name('python.exe')
    if not py.is_file():
        raise ValueError('提取需要 KiCad 安装目录中的 Python 与 pcbnew')
    if not data['ports']:
        raise ValueError('请先选择提取端口 JSON，明确各支路去、回程焊盘')
    spec=load(data['ports'])
    progress('读取 KiCad 原生焊盘、孔桶和已填充铜皮')
    native=folder/'native-copper.json'
    run_tool([py,'-I','-X','utf8',resource_path('resources/pcb_preview/read_board.py'),data['board'],native],check)
    copper=load(native)
    if copper['board_sha256']!=data['sha']:
        raise ValueError('图板已更改，请刷新后再提取')
    loops=extract(copper,spec,check,progress)
    check()
    if digest(data['board'])!=data['sha'] or spec!=load(data['ports']):
        raise ValueError('提取过程中输入已变化，请重新提取')
    validate_loops(loops,data['sha'])
    file=folder/'local-loops.json'
    write(file,loops)
    write(folder/'ports.json',spec)
    return dict(data,loops=loops,loop_file=str(file),loop_sha=digest(file),warnings=[])
