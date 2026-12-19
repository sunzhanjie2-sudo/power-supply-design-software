"""Editable auxiliary-power network and static worst-case supply budgets.

Connections are first-class records. OR-ing chooses voltage, never assumes
current sharing. Each case selects one incoming branch per consumer.
"""
import copy
import itertools
import math
import re

SCHEMA = 'power.system-network/2'
COLLECTIONS = {'bus': 'sources', 'unit': 'units', 'junction': 'junctions', 'load': 'loads'}


def nodes(project):
    return [(kind, node) for kind, collection in COLLECTIONS.items() for node in project.get(collection, [])]


def incoming(project, identity, *, enabled=False):
    return [e for e in project.get('connections', []) if e['target'] == identity and (not enabled or e['enabled'])]


def migrate(project):
    p = copy.deepcopy(project)
    if p.get('schema_version') == SCHEMA:
        return p
    from pcs_workspace import SCHEMA as OLD
    if p.get('schema_version') != OLD:
        raise ValueError('需要系统工程或旧版 PCS 辅源工程 JSON。')
    p.update(schema_version=SCHEMA, loads=[], junctions=[], connections=[])
    for unit in p['units']:
        s = unit.get('source', {})
        if s.get('kind') != 'none':
            p['connections'].append(dict(id=f"LINK-{len(p['connections'])+1:03d}", source=s,
                                         target=unit['id'], mode='direct', vf=0.3, enabled=True))
    return p


def normalize(project):
    from pcs_workspace import validate_project, SCHEMA as OLD
    raw = migrate(project)
    # The existing specification loader remains authoritative for converters.
    base = copy.deepcopy(raw)
    base['schema_version'] = OLD
    for u in base['units']:
        u['source'] = dict(kind='none', id='', output=1)
    base['layout'] = dict(nodes={})
    out = validate_project(base)
    out.update(schema_version=SCHEMA, workspace_kind='power-system', loads=[], junctions=[], connections=[])
    for u, original in zip(out['units'], raw['units']):
        u['spec'].update({k: copy.deepcopy(v) for k, v in original['spec'].items() if k.startswith('__')})
        u['enabled'] = original.get('enabled', True)
    for b, original in zip(out['sources'], raw['sources']):
        b['enabled'] = original.get('enabled', True)
    used = {n['id'] for _, n in nodes(out)}
    def number(v, label, minimum=0):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < minimum:
            raise ValueError(label + '必须为有限数值且不小于' + str(minimum))
        return float(v)
    def identity(v):
        if not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', v):
            raise ValueError('节点/连线 ID 仅允许英文字母、数字、下划线、短横线。')
        return v
    for kind in ('junction', 'load'):
        values = raw.get(COLLECTIONS[kind], [])
        if not isinstance(values, list) or len(values) > 48:
            raise ValueError('每类最多48个汇流节点或负载。')
        for value in values:
            i = identity(value.get('id'))
            if i in used:
                raise ValueError('所有节点 ID 必须唯一。')
            used.add(i)
            name = value.get('name')
            if not isinstance(name, str) or not name.strip() or len(name) > 120:
                raise ValueError('负载/汇流节点名称须为1～120字。')
            n = dict(id=i, name=name.strip(), enabled=value.get('enabled', True))
            if kind == 'junction':
                n['capacity'] = number(value.get('capacity', 100), '汇流容量', 1e-9)
            else:
                n.update(power=number(value.get('power', 1), '负载功率'),
                         min=number(value.get('min', 0), '负载最小电压'), max=number(value.get('max', 0), '负载最大电压'))
                if n['max'] and n['max'] < n['min']:
                    raise ValueError('负载电压范围上限不得小于下限；均填0表示不检查电压。')
            out[COLLECTIONS[kind]].append(n)
    by_id = {n['id']: (kind, n) for kind, n in nodes(out)}
    for _, n in nodes(out):
        if not isinstance(n['enabled'], bool):
            raise ValueError('节点启用状态必须是布尔值。')
    edges = raw.get('connections', [])
    if not isinstance(edges, list) or len(edges) > 256:
        raise ValueError('最多256条供电连接。')
    edge_ids, pairs = set(), set()
    for e in edges:
        i = identity(e.get('id'))
        s, t = e.get('source', {}), e.get('target')
        kind, sid, port = s.get('kind'), s.get('id'), s.get('output', 1)
        if i in edge_ids or i in used:
            raise ValueError('连线 ID 重复或与节点相同。')
        edge_ids.add(i)
        if kind not in ('bus', 'unit', 'junction') or sid not in by_id or by_id[sid][0] != kind:
            raise ValueError('上游输入源/模块/汇流节点不存在；负载不能作为供电输出。')
        if t not in by_id or by_id[t][0] == 'bus':
            raise ValueError('下游必须是电源模块、汇流节点或负载。')
        count = len(by_id[sid][1]['rails']) if kind == 'unit' else 1
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= count:
            raise ValueError('上游输出端口不存在。')
        from qr_bias import internal_port
        if kind=='unit' and internal_port(by_id[sid][1]['spec'],port):
            raise ValueError(sid+' / OUT2 专用于原边控制芯片 VCC，请移除其对外供电连线。')
        pair = (sid, port, t)
        if pair in pairs:
            raise ValueError('此端口到目标的连接已存在。')
        pairs.add(pair)
        mode = e.get('mode', 'diode' if by_id[t][0] == 'junction' else 'direct')
        if mode not in ('diode', 'direct') or not isinstance(e.get('enabled', True), bool):
            raise ValueError('连线方式须为直连或二极管隔离。')
        out['connections'].append(dict(id=i, source=dict(kind=kind, id=sid, output=port), target=t,
                                       mode=mode, vf=number(e.get('vf', .3), '二极管正向压降'), enabled=e.get('enabled', True)))
    for kind, n in nodes(out):
        ins = incoming(out, n['id'], enabled=True)
        if (len(ins) > 1 or kind == 'junction') and any(e['mode'] != 'diode' for e in ins):
            raise ValueError(n['id'] + ' 多源竞争供电必须逐支路二极管隔离，不能直接并联电源。')
    topological_order(out)  # check all edges, including disabled ones
    positions = raw.get('layout', {}).get('nodes', {})
    if not isinstance(positions, dict):
        raise ValueError('布局必须为节点坐标映射。')
    valid = {kind + ':' + n['id'] for kind, n in nodes(out)}
    out['layout'] = dict(nodes={})
    for key, point in positions.items():
        if key in valid:
            out['layout']['nodes'][key] = {axis: number(point.get(axis), '节点坐标') for axis in ('x', 'y')}
            if max(out['layout']['nodes'][key].values()) > 10000:
                raise ValueError('节点坐标不得超过10000。')
    diode_positions=raw.get('layout',{}).get('diodes',{})
    if not isinstance(diode_positions,dict):
        raise ValueError('二极管布局需为连接ID与坐标的映射。')
    valid_diodes={e['id'] for e in out['connections'] if e['mode']=='diode'}
    out['layout']['diodes']={}
    for identity,point in diode_positions.items():
        if identity not in valid_diodes:
            continue
        if not isinstance(point,dict):raise ValueError('二极管坐标无效。')
        xy={axis:number(point.get(axis),'二极管坐标') for axis in ('x','y')}
        if max(xy.values())>10000:raise ValueError('二极管坐标不得超过10000。')
        out['layout']['diodes'][identity]=xy
    if 'sequence_config' in raw:
        from system_sequence_config import normalize as normalize_sequence
        out['sequence_config']=normalize_sequence(out,raw['sequence_config'])
    return out


def topological_order(project):
    ids = [n['id'] for _, n in nodes(project)]
    parents = {i: [] for i in ids}
    for e in project['connections']:
        parents[e['target']].append(e['source']['id'])
    order, seen, stack = [], set(), set()
    def visit(i):
        if i in stack:
            raise ValueError('此连接会形成循环供电，不能连接。')
        if i in seen:
            return
        stack.add(i)
        for parent in parents[i]:
            visit(parent)
        stack.remove(i)
        seen.add(i)
        order.append(i)
    for i in ids:
        visit(i)
    return order


def port_key(source):
    return source['id'] + ('/OUT' + str(source['output']) if source['kind'] == 'unit' else '')


def _within(value, low, high):
    return (not low or value >= low-1e-8) and (not high or value <= high+1e-8)


def _switching_ports(unit, voltage, allocated, external, fixed, points):
    """Resolve only a routed non-feedback winding at the matching load."""
    from calculation_scheduler import CalculationCancelled, check_calculation_cancelled
    from qr_bias import internal_port
    from power_stage import compute_operating_point
    from input_voltage_range import _prepare_reference

    identity, spec, rails = unit['id'], unit['spec'], unit['rails']
    feedback = int(spec.get('feedback_output', 1))
    outputs = {}
    port_keys = [f'{identity}/OUT{i}' for i in range(1, len(rails)+1)]
    eligible = {key for i, key in enumerate(port_keys, 1) if not internal_port(spec, i)}
    needs_coupled = any(key in external for i, key in enumerate(port_keys,1)
                        if key in eligible and i != feedback)
    fb = port_keys[feedback-1]
    requested = tuple(allocated.get(key, 0.) if key in external else rail['P_out']
                      for key,rail in zip(port_keys,rails))
    overloaded = any(power>rail['P_out']+1e-8 for power,rail in zip(requested,rails))
    if overloaded:
        return {}, {key:'上游单元端口超出额定容量，实际电压待确认' for key in eligible}
    outputs[fb] = rails[feedback-1]['V_out']
    if not needs_coupled:
        return outputs, {}
    auxiliary = [key for key in port_keys if key in external and key in eligible and key!=fb]
    if not (spec.get('coupling_config') or {}).get('enabled'):
        return outputs, {key:'非反馈端口缺少已启用的耦合模型' for key in auxiliary}
    key = identity, voltage, requested
    if key not in points:
        check_calculation_cancelled()
        try:
            if identity not in fixed:
                try:
                    fixed[identity], _, _ = _prepare_reference(spec)
                except (ValueError, ArithmeticError) as error:
                    fixed[identity] = str(error)
            if isinstance(fixed[identity], str):
                raise ValueError(fixed[identity])
            q=dict(fixed[identity],V_in=voltage)
            q['outputs']=[dict(rail,P_out=power,P_out_min=min(rail['P_out_min'],power))
                          for rail,power in zip(q['outputs'],requested)]
            q['P_out']=sum(requested)
            op=compute_operating_point(q)
            if not (op.get('coupled_model') or op.get('acf_model') or {}).get('converged'):
                raise ValueError('未取得独立绕组工作点')
            values=tuple(float(rail['V_out']) for rail in op['output_ops'])
            if len(values)!=len(rails) or any(not math.isfinite(value) or value<=0 for value in values):
                raise ValueError('工作点没有有效的完整端口电压')
            points[key]=values
        except CalculationCancelled:
            raise
        except (ValueError, ArithmeticError) as error:
            points[key]=str(error)
    point=points[key]
    if isinstance(point,str):
        return outputs, {key:'非反馈端口工作点待确认：'+point for key in auxiliary}
    return {key:value for key,value in zip(port_keys,point) if key in eligible}, {}


def rated_switching_input(unit):
    """Declared port demand referred to a direct supply, excluding internal VCC."""
    from qr_bias import internal_port
    return sum(r['P_out'] for i,r in enumerate(unit['rails'],1)
               if not internal_port(unit['spec'],i))/unit['spec']['eta_guess']


def _allocate(order, by_id, voltages, picked):
    """Rate the hardware for the declared capacity along these selected paths."""
    from ldo import is_ldo, input_power

    demand, port_load, losses, routes = {}, {}, {}, {}
    for identity in reversed(order):
        if identity not in picked or identity not in voltages:
            continue
        kind, n = by_id[identity]
        if kind == 'unit':
            if is_ldo(n['spec']):
                watts = input_power(n['spec'],voltages[identity])
            else:
                watts = rated_switching_input(n)
        elif kind == 'load':
            watts = n['power']
        else:
            watts = demand.get(identity, 0.)
        edge, delivered, upstream = picked[identity]
        pin = watts*upstream/delivered
        adapter=port_key(edge['source'])
        port_load[adapter]=port_load.get(adapter,0.)+pin
        parent=edge['source']['id']
        demand[parent]=demand.get(parent,0.)+pin
        losses[edge['id']]=max(0.,pin-watts)
        routes[identity]=edge['id']
    return port_load, losses, routes


def analyze(project):
    """Evaluate endpoint and source-outage cases; report ties conservatively.

    Fixed-Vf, constant-power static budget. A converter input reserves its
    configured full output rating / eta; loads reserve output-port capacity.
    """
    from ldo import is_ldo, operating_point
    from qr_bias import internal_port
    from calculation_scheduler import check_calculation_cancelled
    p = normalize(project)
    by_id = {n['id']: (kind, n) for kind, n in nodes(p)}
    order = topological_order(p)
    roots = [b['id'] for b in p['sources'] if b['enabled']]
    all_roots = frozenset(roots)
    availabilities = [('全部输入源', all_roots)]
    if len(roots) > 1:
        availabilities += [(r + ' 掉电', all_roots - {r}) for r in roots]
        availabilities += [(r + ' 单独供电', frozenset([r])) for r in roots]
    unique={}
    for name, available in availabilities:
        unique.setdefault(available,[]).append(name)
    availabilities=[(' / '.join(names),available) for available,names in unique.items()]
    capacity, iface, diode = {}, {}, {}
    for kind, n in nodes(p):
        if kind == 'unit':
            for i, r in enumerate(n['rails'], 1):
                if not internal_port(n['spec'],i):
                    capacity[n['id'] + '/OUT' + str(i)] = dict(capacity=r['P_out'])
        elif kind in ('bus', 'junction'):
            capacity[n['id']] = dict(capacity=n['capacity'])
        if kind != 'bus':
            spec = n.get('spec', {})
            lo = spec.get('V_in_min', spec.get('V_in', 0)) if kind == 'unit' else n.get('min', 0)
            hi = spec.get('V_in_max', spec.get('V_in', 0)) if kind == 'unit' else n.get('max', 0)
            if is_ldo(spec) and spec['follow_input']:
                lo,hi=spec['input_rating_min'] or 0,spec['input_rating_max'] or 0
            iface[n['id']] = dict(unit=n['id'], name=n['name'], kind=kind, design_min=lo, design_max=hi,
                                  source_min=None, source_max=None, ok=True, normal_available=True, unavailable=0,
                                  enabled=n['enabled'],unverified=0,voltage_violations=0,reasons=[])
    for key, r in capacity.items():
        r.update(port=key, allocated=0., normal=0., worst_case='无供电需求', remaining=r['capacity'], ok=True)
    inputs = {i: incoming(p, i, enabled=True) for i in by_id}
    external = {port_key(edge['source']) for edges in inputs.values() for edge in edges if edge['source']['kind']=='unit'}
    fixed, points = {}, {}
    cases, coverage_complete = [], True
    linear = {}
    def walk(available, high, allocated=None):
        verify=allocated is not None
        voltages, choices, outputs, ldo_cases, uncertain = {}, {}, {}, {}, {}
        for identity in order:
            kind,n=by_id[identity]
            if not n['enabled']:
                continue
            if kind=='bus':
                if identity in available:
                    voltages[identity]=n['max'] if high.get(identity) else n['min']
                continue
            candidates, unknown = [], []
            for edge in inputs[identity]:
                source=edge['source']
                source_key=port_key(source)
                vin=outputs.get(source_key) if source['kind']=='unit' else voltages.get(source_key)
                if source_key in uncertain:
                    unknown.append(f"{source_key}：{uncertain[source_key]}")
                if vin is not None:
                    delivered=vin-(edge['vf'] if edge['mode']=='diode' else 0.)
                    if delivered>0:
                        candidates.append((edge,delivered,vin))
            if verify and unknown:
                uncertain[identity]='；'.join(unknown)
            if candidates:
                winning=max(v for _,v,_ in candidates)
                voltages[identity]=winning
                choices[identity]=[(edge,v,vin) for edge,v,vin in candidates if abs(v-winning)<=1e-8*max(1.,winning)]
            if kind!='unit':
                continue
            spec=n['spec']
            # If a source is out of the declared regulation range or a live
            # OR contender is unverified, downstream gets no rated voltage.
            if verify and (unknown or (candidates and not _within(winning,iface[identity]['design_min'],iface[identity]['design_max']))):
                reason='上游竞争支路待确认' if unknown else '单元输入超出设计范围'
                uncertain.update({f'{identity}/OUT{i}':reason for i in range(1,len(n['rails'])+1)})
                continue
            if not candidates:
                continue
            if is_ldo(spec):
                c=operating_point(spec,winning,spec['I_out_max'])
                ldo_cases[identity]=c
                if c['regulated']:
                    outputs[identity+'/OUT1']=spec['V_out']
                elif verify:
                    uncertain[identity+'/OUT1']='LDO 压差不足'
            elif verify:
                values, unavailable=_switching_ports(n,winning,allocated,external,fixed,points)
                outputs.update(values)
                uncertain.update(unavailable)
            else:
                outputs.update({f'{identity}/OUT{i}':rail['V_out'] for i,rail in enumerate(n['rails'],1)})
        return voltages, choices, ldo_cases, uncertain
    # All-low/all-high plus one independently high source covers voltage
    # competition reversals without exponential endpoint enumeration.
    variable=[b['id'] for b in p['sources'] if b['enabled'] and b['max']>b['min']]
    voltage_cases = [('Vinmin', {})]
    if variable:voltage_cases.append(('Vinmax', {r: True for r in variable}))
    voltage_cases += [(r + ' 高压', {r: True}) for r in variable] if len(variable) > 1 else []
    for available_name, available in availabilities:
        for voltage_name, high in voltage_cases:
            check_calculation_cancelled()
            nominal, choices, _, _=walk(available,high)
            is_normal = available == all_roots
            keys = list(choices)
            combinations = math.prod(len(choices[k]) for k in keys)
            if combinations > 128:
                coverage_complete = False
            for selection in itertools.islice(itertools.product(*(choices[k] for k in keys)), 128):
                if len(cases) >= 2048:
                    coverage_complete = False
                    break
                picked = dict(zip(keys, selection))
                port_load,losses,routes=_allocate(order,by_id,nominal,picked)
                estimate=port_load
                for _ in range(3):
                    voltages,verified,ldo_cases,uncertain=walk(available,high,estimate)
                    winners={i:next((c for c in candidates if c[0]['id']==routes.get(i)),candidates[0])
                             for i,candidates in verified.items()}
                    revised,_,voltage_routes=_allocate(order,by_id,voltages,winners)
                    if all(math.isclose(estimate.get(key,0.),revised.get(key,0.),rel_tol=1e-5,abs_tol=1e-7)
                           for key in external):
                        break
                    estimate=revised
                else:
                    for identity in iface:
                        if routes.get(identity)!=voltage_routes.get(identity) and identity in nominal:
                            uncertain.setdefault(identity,'竞争路径与负载工作点未收敛')
                for identity,r in iface.items():
                    if not r['enabled']:
                        continue
                    if identity in uncertain:
                        r['ok']=False
                        r['unverified']+=1
                        reason=uncertain[identity]
                        if reason not in r['reasons']:
                            r['reasons'].append(reason)
                    value=voltages.get(identity)
                    if value is None:
                        r['unavailable']+=1
                        if is_normal:
                            r['normal_available']=False
                        continue
                    r['source_min']=value if r['source_min'] is None else min(r['source_min'],value)
                    r['source_max']=value if r['source_max'] is None else max(r['source_max'],value)
                    if not _within(value,r['design_min'],r['design_max']):
                        r['ok']=False
                        r['voltage_violations']+=1
                for identity,c in ldo_cases.items():
                    item=linear.setdefault(identity,dict(unit=identity,name=by_id[identity][1]['name'],
                        dropout_ok=True,max_loss=None,max_Tj=None,current_ok=True))
                    item['dropout_ok'] &= c['regulated']
                    item['current_ok'] &= c['within_current_rating'] is not False
                    for field,source in [('max_loss','P_chip'),('max_Tj','T_j')]:
                        if c[source] is not None:
                            item[field]=max(item[field] if item[field] is not None else c[source],c[source])
                name = available_name + ' · ' + voltage_name
                unavailable = [i for i, r in iface.items() if r['enabled'] and i not in voltages]
                case=dict(name=name, normal=is_normal, allocated=port_load, routes=routes, unavailable=unavailable,
                          voltages=voltages,voltage_routes=voltage_routes,unverified=uncertain)
                if ldo_cases:case['ldo']=ldo_cases
                cases.append(case)
                for key, watts in port_load.items():
                    r = capacity[key]
                    if watts > r['allocated']:
                        r.update(allocated=watts, worst_case=name)
                    if is_normal:
                        r['normal'] = max(r['normal'], watts)
                for e, watts in losses.items():
                    diode[e] = max(diode.get(e, 0.), watts)
    for r in capacity.values():
        r.update(remaining=r['capacity'] - r['allocated'], ok=r['allocated'] <= r['capacity'] + 1e-8 and coverage_complete)
    for r in iface.values():
        r['ok'] &= r['normal_available'] and r['source_min'] is not None
        r['note'] = ('未启用' if not r['enabled'] else '电压越限' if r['voltage_violations'] else
                     r['reasons'][0] if r['unverified'] else '正常供电缺失' if not r['normal_available'] else
                     '存在掉电/独供工况失电' if r['unavailable'] else '已覆盖已评估工况')
        if r['kind']=='unit' and r['enabled'] and r['source_min'] is not None and r['unit'] not in linear:
            from operating_checks import controller_check
            spec=by_id[r['unit']][1]['spec']
            for voltage in dict.fromkeys((r['source_min'],r['source_max'])):
                for problem in controller_check(spec,voltage)['issues']:
                    r['ok']=False
                    if r['note']=='已覆盖已评估工况':
                        r['note']='控制器条件待复核'
                    r['note']+='。'+problem['detail']+'。'+problem['action']
        if r['unit'] in linear:
            item=linear[r['unit']];spec=by_id[r['unit']][1]['spec']
            item['thermal_ok']=item['max_Tj'] is not None and item['max_Tj']<=spec['junction_limit']
            if not item['dropout_ok'] or not item['current_ok'] or not item['thermal_ok']:
                r['ok']=False;r['note']+='；LDO 压差/电流/热设计需核对'
            if any(spec[k] is None for k in ('input_rating_min','input_rating_max','current_rating')) or not spec['thermal_verified']:
                r['ok']=False;r['note']+='；LDO 额定资料或有效热阻待核对'
    return dict(capacity=list(capacity.values()), interfaces=list(iface.values()), cases=cases,
                diode_losses=[dict(connection=e['id'], source=port_key(e['source']), target=e['target'],
                                   vf=e['vf'] if e['mode'] == 'diode' else 0., loss=diode.get(e['id'], 0.)) for e in p['connections']],
                coverage_complete=coverage_complete,ldo=list(linear.values()),
                method='容量按配置额定值与固定 Vf 预算。接口按供电场景检查，反馈端口取设计设定值，非反馈端口按同一硬件及场景负载解算。上游越界、压差不足或模型缺失时，下游电压待确认。OR 高电压支路优先，同压分别检查独占供电。此表为静态检查，启停与接替时间由联合开关仿真核对。')
