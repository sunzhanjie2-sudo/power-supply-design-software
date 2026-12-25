"""Oriented copper paths, partial inductance and adjacent foil overlap.

Compatible with the local pcb-loop-peec.v1 port convention. Geometry in mm,
electrical results in SI. Never infer the return conductor from a net name.
"""
from collections import defaultdict
from itertools import combinations
import heapq
import math
import numpy as np


def _area(shapes):
    import shapely as sh
    def polygon(s):
        if 'shell' in s:
            return sh.make_valid(sh.Polygon(s['shell'],s.get('holes',[])))
        if 'circle' in s:
            return sh.Point(s['circle']).buffer(s['radius'])
        return sh.LineString((s['a'],s['b'])).buffer(s['width']/2)
    return sh.union_all([polygon(s) for s in shapes])


def _route(board, stack, pair, check):
    import shapely as sh
    term = [[p for p in board['ports'] if p['ref']==name] for name in pair]
    nets = {p['net'] for pads in term for p in pads}
    if len(pair)!=2 or not all(term) or len(nets)!=1 or pair[0]==pair[1]:
        raise ValueError(f'请核对同一网络上的起止焊盘 {pair}')
    net = nets.pop()
    z = stack['z_mm']
    copper = stack['thickness_mm']
    plating = stack['via_plating_mm']
    links = defaultdict(dict)

    def node(at,layer):
        return (round(at[0],5),round(at[1],5),z[layer])

    def connect(x,y,kind,ref,w=None,layer=None,hole=None):
        if x==y:
            return
        if hole:
            radius=(hole+plating)/2
            area=2*math.pi*radius*plating
        else:
            radius=(w+copper[layer])*math.exp(-1.5)
            area=w*copper[layer]
        if area<=0:
            raise ValueError('无效的铜截面')
        if y not in links[x] or links[x][y]['area_mm2'] < area:
            links[x][y]=links[y][x]=dict(id=ref,source=kind,area_mm2=area,gmr_mm=radius)

    for wire in board['tracks']:
        if wire['net']==net:
            layer=wire['layer']
            connect(node(wire['a'],layer),node(wire['b'],layer),'track',wire['id'],wire['width'],layer)
    for item in board['vias']+board['ports']:
        if item['net']!=net or not item['drill_mm']:
            continue
        through=[node(item['at'],l) for l in board['layers'] if l in item['layers']]
        for x,y in zip(through,through[1:]):
            connect(x,y,'via' if 'id' in item else 'plated_pad',item.get('id') or item['ref'],hole=item['drill_mm'])

    def contacts(pads):
        points=set()
        for pad in pads:
            for layer,outlines in pad['layers'].items():
                origin=node(pad['at'],layer)
                points.add(origin)
                surface=_area(outlines).buffer(.00006)
                for p in list(links):
                    if p[2]==origin[2] and surface.covers(sh.Point(p[:2])):
                        connect(origin,p,'pad',pad['ref'],min(pad['size']),layer)
        return points
    start,end=map(contacts,term)

    def search():
        distances={x:0. for x in start}
        queue=[(0.,x) for x in sorted(start)]
        previous={}
        while queue:
            cost,here=heapq.heappop(queue)
            if distances[here]!=cost:
                continue
            if here in end:
                path=[]
                while here in previous:
                    prev=previous[here]
                    path.append(dict(links[prev][here],a=prev,b=here))
                    here=prev
                return path[::-1]
            for to,edge in links[here].items():
                nxt=cost+math.dist(here,to)/max(.0005,edge['area_mm2'])**.2
                if nxt < distances.get(to,math.inf):
                    distances[to],previous[to]=nxt,here
                    heapq.heappush(queue,(nxt,to))
        return None

    path=search()
    if path is None:
        # Only connect inside the actual continuous fill, never cross a slot.
        for layer in board['layers']:
            check()
            fill=_area(s for s in board['shapes'] if s['net']==net and s['layer']==layer and 'shell' in s).buffer(.00006)
            if fill.is_empty:
                continue
            sh.prepare(fill)
            candidates=sorted(x for x in (set(links)|start|end) if x[2]==z[layer] and fill.covers(sh.Point(x[:2])))
            if len(candidates)>600:
                raise ValueError(f'{net} 铺铜分支过多，请细分端口或导入场提取值')
            for i,(x,y) in enumerate(combinations(candidates,2)):
                if i%500==0:
                    check()
                if y in links[x] or math.dist(x,y)>38:
                    continue
                line=sh.LineString([x[:2],y[:2]])
                if fill.covers(line):
                    width=2*line.interpolate(.5,normalized=True).distance(fill.boundary)
                    connect(x,y,'filled_copper_strip',net+'/'+layer,max(.12,min(width,5.)),layer)
        path=search()
    if not path:
        raise ValueError(f'{pair} 没有可核实的铜路，检查走线、过孔、铺铜与端口定义')
    ohm=1.724e-5*sum(math.dist(e['a'],e['b'])/e['area_mm2'] for e in path)
    return dict(ports=pair,resistance_20_ohm=ohm,edges=path)


def _mesh(edges, step):
    pts=np.array([e['a'] for e in edges])
    delta=np.array([e['b'] for e in edges])-pts
    n=np.maximum(1,np.ceil(np.linalg.norm(delta,axis=1)/step)).astype(int)
    if n.sum()>8000:
        raise ValueError('提取路径超出本地计算规模，请细分端口')
    idx=np.repeat(np.arange(len(edges)),n)
    dl=delta[idx]/n[idx,None]
    t=np.arange(len(idx))-np.repeat(n.cumsum()-n,n)+.5
    mid=pts[idx]+dl*t[:,None]
    r2=np.array([e['gmr_mm']**2/2 for e in edges])[idx]
    return mid,dl,r2


def _matrix(routes, step, check):
    # Two-point Gauss integration on each line segment. mm -> H factor 1e-10.
    from scipy.spatial.distance import cdist
    samples=[_mesh(route,step) for route in routes]
    m=np.zeros((len(routes),len(routes)))
    for i,(a,u,ra) in enumerate(samples):
        for j,(b,v,rb) in enumerate(samples[:i+1]):
            for k in range(0,len(a),128):
                check()
                sl=slice(k,k+128)
                dot=u[sl]@v.T
                radii=ra[sl,None]+rb[None,:]
                for x in (-1/math.sqrt(12),1/math.sqrt(12)):
                    for y in (-1/math.sqrt(12),1/math.sqrt(12)):
                        dist=cdist(a[sl]+u[sl]*x,b+v*y,'sqeuclidean')
                        m[i,j]+=2.5e-11*np.sum(dot/np.sqrt(dist+radii))
            m[j,i]=m[i,j]
    return m


def _overlap(board, stack, pairs, check):
    nets={pad['ref']:pad['net'] for pad in board['ports']}
    areas={}
    def foil(net,layer):
        if (net,layer) not in areas:
            areas[net,layer]=_area(s for s in board['shapes'] if s['net']==net and s['layer']==layer)
        return areas[net,layer]
    result={}
    for key,(left,right) in pairs.items():
        if left not in nets or right not in nets:
            raise ValueError(f'{key} 缺少指定焊盘，请核实 {left} 与 {right}')
        a,b=nets[left],nets[right]
        if a==b:
            raise ValueError(f'{key} 电容需指定两个不同网络')
        rows=[]
        for x,y in zip(board['layers'],board['layers'][1:]):
            check()
            gap=abs(stack['z_mm'][x]-stack['z_mm'][y])-(stack['thickness_mm'][x]+stack['thickness_mm'][y])/2
            if gap<=0:
                raise ValueError('介质厚度须大于零')
            area=sum(foil(n,x).intersection(foil(m,y)).area for n,m in [(a,b),(b,a)])
            rows.append(dict(layers=[x,y],area_mm2=area,parallel_plate_F=8.8541878128e-15*stack['er']*area/gap))
        result[key]=dict(from_net=a,to_net=b,per_layer=rows,capacitance_F=sum(q['parallel_plate_F'] for q in rows))
    return result


def extract(board,spec,check=lambda:None,progress=lambda msg:None):
    stack=spec['stack']
    names=list(spec['groups'])
    layers=board['layers']
    if not 1<=len(names)<=32 or any(set(stack[k])!=set(layers) for k in ('thickness_mm','z_mm')):
        raise ValueError('提取端口或叠层与当前 PCB 不匹配')
    if any(not math.isfinite(x) or x<=0 for x in [*stack['thickness_mm'].values(),stack['er'],stack['via_plating_mm']]):
        raise ValueError('铜厚、介电常数与孔铜厚度须为有限正数')
    if not np.all(np.diff([stack['z_mm'][k] for k in layers])<0):
        raise ValueError('铜层中心坐标须从顶层向下递减')
    groups={}
    for key,pairs in spec['groups'].items():
        check()
        progress(f'追踪焊盘与铜路 · {key}')
        if not pairs:
            raise ValueError('缺少端口对 '+key)
        groups[key]=[_route(board,stack,pair,check) for pair in pairs]
    routes=[[e for pair in group for e in pair['edges']] for group in groups.values()]
    progress('计算铜路自感、互感及离散步长对照')
    m=_matrix(routes,.18,check)
    coarse=_matrix(routes,.36,check)
    equivalents={}
    for key,conf in spec['equivalents'].items():
        for field in ('magnetic_loop','resistive_groups','subtract_self'):
            group_names=conf.get(field,[])
            if (len(set(group_names))!=len(group_names) or set(group_names)-set(names)
                    or (field!='subtract_self' and not group_names)):
                raise ValueError(f'{key} 组合含缺失或重复的回路')
        if set(conf.get('subtract_self',[]))-set(conf['magnetic_loop']):
            raise ValueError(f'{key} 只能扣除已计入的自感')
        selector=np.array([1. if n in conf['magnetic_loop'] else 0. for n in names])
        h=selector@m@selector-sum(m[names.index(n),names.index(n)] for n in conf.get('subtract_self',[]))
        r=sum(p['resistance_20_ohm'] for group in conf['resistive_groups'] for p in groups[group])
        if min(r,h)<=0:
            raise ValueError('端口等效参数无效 '+key)
        equivalents[key]=dict(conf,inductance_H=float(h),resistance_20_ohm=r,resistance_80_ohm=r*(1+.00393*60))
    progress('核算相邻铜层重叠面积')
    caps=_overlap(board,stack,spec.get('capacitance',{}),check)
    return dict(schema='pcb-loop-peec.v1',board_sha256=board['board_sha256'],groups=groups,stack=stack,
                group_order=names,partial_H=m.tolist(),coarser_partial_H=coarse.tolist(),
                eigenvalues_H=np.linalg.eigvalsh(m).tolist(),equivalents=equivalents,foil_overlap=caps,
                scope='铜路中心线准静态积分，孔桶按镀铜截面，铺铜直连按等效带。未计封装、绕组、交流重分布及边缘场。')
