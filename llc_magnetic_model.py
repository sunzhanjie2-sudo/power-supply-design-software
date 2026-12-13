"""Terminal-equivalent model of one two-winding LLC transformer (SI units)."""
import csv
import json
import math
from pathlib import Path


SOURCES = {'target': '设计目标（对称漏感初估）', 'lcr': 'LCR 开路与短路测量', 'matrix': '双绕组电感矩阵'}
LIMITS = ('在原副边安匝抵消的激励下比较绕组漏场能量。常规全宽叠层用一维电流片，集成绕法用二维窗口初估。'
          '电路采用副边短接时的原边电感 Lsc。磁芯气隙、端部漏场与绕组热点由同结构场解或样机核对。')


def integrated(p):
    return (p.get('llc_magnetic_config') or {}).get('mode', 'external') == 'integrated'


def _positive(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f'{label}须为有限正数')
    return float(value)


def magnetic_model(p):
    """Reduce a symmetric L matrix to primary series Lr, shunt Lm and n=M/Lss."""
    cfg = p.get('llc_magnetic_config', {})
    if not isinstance(cfg, dict) or cfg.get('mode', 'external') not in ('external', 'integrated'):
        raise ValueError('请选择外置谐振电感或 T1 磁集成')
    nt = (_positive(p['Np'], '原边匝数')/_positive(p['Ns'], '副边匝数')
          if p.get('Np') and p.get('Ns') else _positive(p.get('N'), '物理匝比'))
    nominal_lr = _positive(p.get('llc_lr'), '目标谐振电感 Lr')
    nominal_lm = _positive(p.get('llc_lm'), '目标励磁电感 Lm')
    if not integrated(p):
        leak = p.get('llc_lr_leakage_H', 0.)
        if not 0 <= leak < nominal_lr:
            raise ValueError('外置方案计入的漏感须小于总 Lr。由 T1 承担全部 Lr 时请选择磁集成。')
        return dict(integrated=False, source='external', lr=nominal_lr, lm=nominal_lm,
                    external_H=nominal_lr-leak, leakage_H=leak, turns_ratio=nt, n=nt,
                    core_L=nominal_lm)
    source = cfg.get('source', 'target')
    if source not in SOURCES:
        raise ValueError('未知的 LLC 集成磁件参数来源')
    if source == 'target':
        # Symmetric leakage referred to the physical turns, as in ST AN2450 §5.
        lp = nominal_lr + nominal_lm
        ls = lp/nt**2
        mutual = math.sqrt(nominal_lm*ls)
        lr, lm = nominal_lr, nominal_lm
    else:
        lp = _positive(cfg.get('lp_H'), '副边开路时的原边自感 Lpp')
        ls = _positive(cfg.get('ls_H'), '原边开路时的副边自感 Lss')
        if source == 'lcr':
            lr = _positive(cfg.get('short_H'), '副边短路时的原边电感 Lsc')
            if lr >= lp:
                raise ValueError('副边短路时的原边电感须小于原边开路自感')
            lm = lp-lr
            mutual = math.sqrt(lm*ls)
        else:
            mutual = _positive(cfg.get('mutual_H'), '按同名端取正的互感 M')
            lm = mutual**2/ls
            lr = lp-lm
            if lr <= 0:
                raise ValueError('电感矩阵须正定，互感平方须小于两绕组自感乘积')
    return dict(integrated=True, source=source, origin=str(cfg.get('origin', '')) if source=='matrix' else '',
                lp_H=lp, ls_H=ls, mutual_H=mutual, k=mutual/math.sqrt(lp*ls),
                turns_ratio=nt, n=mutual/ls, core_L=nt*mutual, lr=lr, lm=lm,
                target_lr=nominal_lr, target_lm=nominal_lm, external_H=0., leakage_H=lr)


def core_linkage(model, primary_current, apr_excitation):
    """Common-core linkage in the physical-turns T model, not total terminal linkage."""
    if model['integrated']:
        secondary_delivered = model['n']*(primary_current-apr_excitation)
        return model['core_L']*(primary_current-secondary_delivered/model['turns_ratio'])
    return model['lm']*apr_excitation


def integration_rows(model):
    """Named result rows for the desktop and report, with explicitly stated units."""
    rows = [
        ('参数来源', SOURCES[model['source']] + (' · '+model['origin'] if model['origin'] else '')),
        ('原边开路自感 Lpp / µH', model['lp_H']*1e6),
        ('副边开路自感 Lss / µH', model['ls_H']*1e6),
        ('同名端互感 M / µH', model['mutual_H']*1e6),
        ('耦合系数 k', model['k']),
        ('物理匝比 Np/Ns', model['turns_ratio']),
        ('电路等效变比 M/Lss', model['n']),
        ('T1 短路漏感（全部 Lr）/ µH', model['lr']*1e6),
        ('等效并联励磁电感 Lm / µH', model['lm']*1e6),
        ('主磁路折算电感（气隙估算）/ µH', model['core_L']*1e6),
    ]
    if model['source']!='target' and model.get('target_lr'):
        rows.extend([('谐振电感设计目标 / µH',model['target_lr']*1e6),
                     ('短路电感相对设计目标的偏差 / %',100*(model['lr']/model['target_lr']-1))])
    if layout := model.get('layer_estimate'):
        if layout.get('style'):
            rows.append(('绕制结构',layout['style']))
        if layout.get('dimensions'):
            rows.append(('左右槽与隔板',layout['dimensions']))
        rows.extend([('实际排布（各槽从内向外）',layout['sequence']),
                     ('等安匝反接电感 · '+layout['method']+' / µH',layout['energy_H']*1e6),
                     ('等安匝反接电感 · 当前矩阵 / µH',layout['matrix_energy_H']*1e6)])
    return rows


def window_energy(window, nt, mean_length, modes=40):
    """Opposed-ampere-turn energy in a planar, high-permeability-bounded window.

    Rectangular sources uniformly fill each actual bundle envelope. The nonzero
    Neumann cosine modes solve -laplacian(A) = mu0 J. Normalize to Ip = 1 A.
    """
    import numpy as np
    cfg=window['config']
    width,height=cfg['window_width'],cfg['window_height']
    index=np.arange(modes+1,dtype=float)[:,None]
    norm=np.where(index==0,1.,math.sqrt(2.))
    weights={r['id']:(1. if r['id']=='P' else -nt)/r['parallel_bundles'] for r in window['windings']}
    points=window['cross_sections']
    coeff=np.zeros((modes+1,modes+1))
    def projection(start,extent,span):
        return norm*np.cos(math.pi*index*(start+extent/2)/span)*np.sinc(index*extent/(2*span))
    for start in range(0,len(points),256):
        batch=points[start:start+256]
        x,y,w,h,current=np.asarray([(p['x'],p['y'],p['width'],p['height'],weights[p['winding_id']]) for p in batch]).T
        coeff+=(projection(x,w,width)*current) @ projection(y,h,height).T
    eigenvalue=(math.pi*index/width)**2+(math.pi*index.T/height)**2
    eigenvalue[0,0]=math.inf
    return float(4e-7*math.pi*mean_length/(width*height)*np.sum(coeff**2/eigenvalue))


def describe_layout(window, nt, mean_length):
    from llc_winding import STYLES
    layers=window['physical_layers']
    def names(entries):
        return ' / '.join(('P' if l['winding_id']=='P' else 'S')+str(l['turns']) for l in entries)
    spec=window['config'].get('llc_winding')
    if spec:
        if not window.get('cross_sections'):
            return None
        result=dict(sequence=names(layers),method='二维窗口初估',style=STYLES[spec['style']],
                    energy_H=window_energy(window,nt,mean_length))
        if zones:=window.get('compartments'):
            result['sequence']='  ｜  '.join(label+' '+names(l for l in layers if l['zone']==zone)
                                           for zone,label in (('left','左槽'),('right','右槽')))
            l,r=zones['left'],zones['right']
            result['dimensions']=f"左槽 {(l[1]-l[0])*1e3:.3g} mm · 隔板 {(r[0]-l[1])*1e3:.3g} mm · 右槽 {(r[1]-r[0])*1e3:.3g} mm"
        return result
    ampere_turns,integral=0.,0.
    for layer in layers:
        end=ampere_turns+layer['turns']*(1. if layer['winding_id']=='P' else -nt)
        integral+=layer['insulation_before']*ampere_turns**2
        integral+=layer['height']*(ampere_turns**2+ampere_turns*end+end**2)/3
        ampere_turns=end
    return dict(sequence=names(layers),method='一维层序初估',
                energy_H=4e-7*math.pi*mean_length/window['usable_width']*integral)


def layer_estimate(p, transformer, model):
    """Use identical current excitation for the geometric estimate and matrix energy."""
    from winding_layout import assess_winding_window, transformer_windings
    if not transformer.get('ok') or not p.get('winding_config'):
        return None
    wires = transformer_windings({'mag':{'transformer':transformer}})
    window = assess_winding_window(wires,p['winding_config'])
    layers = window.get('physical_layers')
    if not layers or not window['fits'] or any(l['winding_id'] not in ('P','OUT1') for l in layers):
        return None
    nt = transformer['Np']/transformer['Ns']
    estimate=describe_layout(window,nt,(transformer['MLT']+transformer['MLT_s'])/2)
    if estimate is not None:
        estimate['matrix_energy_H']=model['lp_H']+nt**2*model['ls_H']-2*nt*model['mutual_H']
    return estimate


def field_config(data, origin=''):
    """Read the field solver's named, henry-valued two-port result, in either order."""
    ports, rows = data.get('port_order'), data.get('L_ports_H')
    if not isinstance(ports, list) or len(ports) != 2 or not all(isinstance(s,str) for s in ports) or set(ports) not in ({'P','OUT1'}, {'P','S'}):
        raise ValueError('需要单副边 LLC 的两个端口 P 和 OUT1（或 S），请核对绕组连接')
    if not isinstance(rows, list) or len(rows) != 2 or any(not isinstance(r, list) or len(r) != 2 for r in rows):
        raise ValueError('需要以 H 为单位的 2 × 2 电感矩阵 L_ports_H')
    i = ports.index('P')
    j = 1-i
    lp, ls = _positive(rows[i][i], 'Lpp'), _positive(rows[j][j], 'Lss')
    m, mr = _positive(rows[i][j], '同名端互感 M'), _positive(rows[j][i], '同名端互感 M')
    if not math.isclose(m, mr, rel_tol=1e-8) or m*m >= lp*ls:
        raise ValueError('电感矩阵必须对称正定，请核对单位、端口和绕组同名端')
    return dict(mode='integrated', source='matrix', lp_H=lp, ls_H=ls, mutual_H=m, origin=origin)


def read_field_matrix(path):
    path = Path(path)
    with path.open(encoding='utf-8-sig', newline='') as stream:
        if path.suffix.lower() == '.json':
            data = json.load(stream)
            if not isinstance(data, dict):
                raise ValueError('场解 JSON 需要包含 port_order 和 L_ports_H')
        elif path.name.casefold() == 'l_ports_h.csv':
            rows = list(csv.reader(stream))
            if (len(rows) != 3 or any(len(row) != 3 for row in rows)
                    or rows[0][0].strip().lower() != 'port' or
                    [row[0] for row in rows[1:]] != rows[0][1:]):
                raise ValueError('请导入 L_ports_H.csv，表头和行名须逐项对应')
            data = dict(port_order=rows[0][1:], L_ports_H=[[float(v) for v in row[1:]] for row in rows[1:]])
        else:
            raise ValueError('请选择含 L_ports_H 的 JSON 或求解器导出的 L_ports_H.csv（单位 H）')
    return field_config(data, path.name)
