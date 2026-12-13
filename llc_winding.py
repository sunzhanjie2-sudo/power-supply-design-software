"""Physical winding prescriptions for a two-winding, same-limb LLC transformer."""
from copy import deepcopy
import math


STYLES = {'concentric': '同心分层 P / S', 'sandwich': '夹层交错 P / S / P',
          'split': '双槽分绕 P ｜ S', 'partial': '原边分段 P ｜ P + S'}
SLOTTED = ('split', 'partial')


def validate_structure(raw):
    if not isinstance(raw, dict) or raw.get('style') not in STYLES:
        raise ValueError('请选择有效的 LLC 绕制结构')
    style = raw['style']
    keys = {'style'}
    if style in SLOTTED:
        keys.update(('divider_m', 'left_fraction'))
    if style == 'partial':
        keys.add('primary_right_turns')
    if set(raw) != keys:
        raise ValueError('绕制结构的参数与所选绕法不符')
    for key in keys - {'style'}:
        value = raw[key]
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ValueError('隔板厚度、槽宽比例和分段匝数须为正数')
    if raw.get('left_fraction', .5) >= 1:
        raise ValueError('左槽占比须在 0% 与 100% 之间')
    if int(raw.get('primary_right_turns', 1)) != raw.get('primary_right_turns', 1):
        raise ValueError('与副边同槽的原边匝数须为整数')
    return dict(raw)


def compartments(cfg):
    spec = cfg.get('llc_winding') or {}
    if spec.get('style') not in SLOTTED:
        return {}
    left = cfg['margin_x']
    right = cfg['window_width'] - left
    free = right - left - spec['divider_m']
    if free <= 0:
        raise ValueError('隔板厚度已占满有效轴向窗口')
    boundary = left + free*spec['left_fraction']
    return {'left': (left, boundary), 'right': (boundary+spec['divider_m'], right)}


def blocks(spec, rows):
    if set(rows) != {'P', 'OUT1'}:
        raise ValueError('LLC 集成绕法需要原边 P 和一个副边 OUT1')
    np, ns = int(rows['P']['turns']), int(rows['OUT1']['turns'])
    style = spec['style']
    if style == 'concentric':
        return [('P', np, None), ('OUT1', ns, None)]
    if style == 'sandwich':
        if np < 2:
            raise ValueError('夹层交错至少需要 2 匝原边')
        return [('P', (np+1)//2, None), ('OUT1', ns, None), ('P', np//2, None)]
    shared = int(spec.get('primary_right_turns', 0))
    if shared >= np:
        raise ValueError('与副边同槽的原边匝数须小于原边总匝数')
    result = [('P', np-shared, 'left')]
    if shared:
        result.append(('P', shared, 'right'))
    return result + [('OUT1', ns, 'right')]


def layer_capacity(row, cfg, bounds):
    width = bounds[1] - bounds[0]
    gap = cfg['wire_gap']
    capacity = math.floor((width+gap)/(row['turn_width']+gap)+1e-10)
    requested = cfg['overrides'].get(row['id'], {}).get('turns_per_layer', 0)
    if capacity < 1 or requested > capacity:
        raise ValueError(f"{row['id']} 在 {width*1e3:.3g} mm 净宽中每层可绕 {capacity} 匝，请调整槽宽或线束设置")
    return requested or capacity


def make_plan(spec, rows, cfg, zones):
    from winding_layout import MAX_MANUAL_LAYERS, identify_layers
    plan = []
    for winding, count, zone in blocks(spec, rows):
        row = rows[winding]
        capacity = layer_capacity(row, cfg, zones[zone]) if zone else row['turns_per_layer']
        if capacity < 1:
            raise ValueError(f'{winding} 单匝线束超出有效窗口')
        layers = math.ceil(count/capacity)
        if len(plan)+layers > MAX_MANUAL_LAYERS:
            raise ValueError('绕组所需层数超出逐层编辑范围，请核对匝数与窗口')
        for i in range(layers):
            entry = dict(winding_id=winding, turns=min(capacity,count-i*capacity), winding_style=row['winding_style'])
            if zone:
                entry['zone'] = zone
            plan.append(entry)
    return identify_layers(plan)


def proposed_layout(windings, current, spec):
    """Prepare an independent geometry and series connections; the caller chooses when to apply."""
    from winding_layout import assess_winding_window, validate_winding_config
    cfg = validate_winding_config(current)
    cfg.update(llc_winding=validate_structure(spec), layer_plan=[], turn_positions={})
    layout = assess_winding_window(windings, cfg)
    if not layout['configured'] or not layout['physical_layers']:
        raise ValueError('请先在绕制结构中填写窗口净宽、净高并完成匝数计算')
    from winding_positions import freeze_plan
    cfg['layer_plan'] = freeze_plan(layout)
    if profile := cfg.get('model_3d'):
        cfg['model_3d'] = _series_connections(profile, layout['physical_layers'])
    return cfg, layout


def _series_connections(profile, layers):
    """Re-section a series winding while retaining its two external pins and any explicit leads."""
    from transformer_sim_reference import _has_wiring, _nominal_wiring, NOMINAL_CONNECTION_SOURCE
    groups = {}
    for layer in layers:
        groups.setdefault(layer['winding_id'], []).append((layer['section_id'],layer['turns']))
    result = deepcopy(profile)
    if not _has_wiring(result):
        result.update(_nominal_wiring(groups, NOMINAL_CONNECTION_SOURCE))
        return result
    ports, sections = result.get('ports', {}), result.get('sections', {})
    if set(ports) != set(groups):
        raise ValueError('已有端口与双绕组不符，请在三维建模设置中核对接线')
    new_sections, terminals = {}, {t['node']:t for t in result.get('terminals', [])}
    lead_nodes = {lead.get('node') for lead in result.get('leads', [])}
    for name, entries in groups.items():
        port = ports[name]
        if port.get('connection')!='series':
            raise ValueError(f'{name} 的绕组须为同向串联，请核对已有端口和分支接线')
        order = port.get('section_order') or []
        if any(s not in sections for s in order):
            raise ValueError(f'{name} 的端口引用了缺失的绕组段，请核对三维接线')
        old = [sections[s] for s in order]
        # Only a direct, same-sense series chain may be automatically re-sectioned.
        if ([s['turns'] for s in old] == [n for _,n in entries] and
                order == [sid for sid,_ in entries]):
            new_sections.update(zip(order, old))
            continue
        direction = old[0].get('direction') if old else None
        if (not old or not direction or
            not port.get('dot_node') or not port.get('other_node') or
            old[0].get('start_node') != port['dot_node'] or old[-1].get('end_node') != port['other_node'] or
            any(s.get('direction') != direction or not s.get('start_node') or not s.get('end_node') or s.get('dot_node') != s['start_node'] for s in old) or
            any(a['end_node'] != b['start_node'] for a,b in zip(old,old[1:]))):
            raise ValueError(f'{name} 含自定义极性或接线，请先在三维建模设置核对分段')
        internal = [s['end_node'] for s in old[:-1]]
        other_nodes={s.get(k) for s in sections.values() if s.get('winding_id')!=name for k in ('start_node','end_node')}
        for node in internal:
            t = terminals.get(node, {})
            if node in other_nodes or node in lead_nodes or t.get('external_connection','none') != 'none' or t.get('position_xyz_m') is not None or t.get('status') == 'confirmed':
                raise ValueError(f'{name} 的 {node} 含已定义抽头或引线，请先核对三维接线')
            terminals.pop(node, None)
        nodes = [port['dot_node']]
        for i in range(1,len(entries)):
            node = internal[i-1] if i <= len(internal) else f'{name}_LLC_J{i}'
            if node in terminals or node in lead_nodes:
                raise ValueError('新的层间连接与已有节点重名：'+node)
            terminals[node] = dict(node=node,pin=node,position_xyz_m=None,external_connection='none',net=None,
                                   status='assumed',source='LLC 绕法的同向串联过渡')
            nodes.append(node)
        nodes.append(port['other_node'])
        for i,(sid,count) in enumerate(entries):
            new_sections[sid] = dict(winding_id=name,turns=count,start_node=nodes[i],end_node=nodes[i+1],dot_node=nodes[i],
                                      direction=direction,status='assumed',source='LLC 绕法的同向串联过渡')
        port.update(section_order=[sid for sid,_ in entries], status='assumed',source='LLC 绕法，沿用原端口同名端')
    result.update(sections=new_sections,terminals=list(terminals.values()))
    return result
