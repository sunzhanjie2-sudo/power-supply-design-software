"""Native power-tree cards and retained canvas items for drag and selection."""
import math
import re
from tkinter import font as tkfont

from network_layout import DIODE_HALF_HEIGHT, DIODE_HALF_WIDTH, NetworkGeometry, WIDTH
from network_layout import input_anchor, node_height, orthogonal_route, output_anchor
from system_topology_preview import draw_preview, topology_label

CANVAS_BG = '#eff4fa'
WIRE = '#527fb5'
WIRE_OFF = '#a5afbf'
WIRE_ACTIVE = '#b46a1b'
PALETTES = {
    'bus': ('#70d5ed', '#193b53', '#31556e', '#10283e', '#f4f9ff', '#b8d1e3'),
    'unit': ('#2863b8', '#eef5ff', '#dfebfa', '#ffffff', '#182f4c', '#52677f'),
    'ldo': ('#32679b', '#eaf5fb', '#dbeaf4', '#ffffff', '#182f4c', '#52677f'),
    'junction': ('#694dab', '#f2edfb', '#e8dff6', '#ffffff', '#252842', '#585971'),
    'load': ('#13786e', '#e9f7f3', '#d8ece6', '#ffffff', '#193a41', '#506974'),
}


def _fits(value, font, limit, *, lines=1):
    """Measure with Tk so Chinese and mixed-width Latin names fit the card."""
    rest = ' '.join(value.split())
    shown = []
    for row in range(lines):
        if font.measure(rest) <= limit:
            shown.append(rest)
            break
        suffix = '…' if row == lines - 1 else ''
        low, high = 0, len(rest)
        while low < high:
            mid = (low + high + 1) // 2
            if font.measure(rest[:mid] + suffix) <= limit:
                low = mid
            else:
                high = mid - 1
        cut = low
        space = rest.rfind(' ', 0, cut)
        if not suffix and space >= cut * .75:
            cut = space
        elif not suffix and cut and rest[cut:cut+1].isdigit():
            number = re.search(r'[0-9.]+$', rest[:cut])
            if number and number.start() > cut * .68:
                cut = number.start()
        shown.append(rest[:cut].rstrip() + suffix)
        rest = rest[cut:].lstrip()
    return shown


def _voltage(lo, hi):
    return f'{lo:.4g} V' if lo == hi else f'{lo:.4g}–{hi:.4g} V'


def _coordinates(path, zoom):
    return tuple(value * zoom for point in path for value in point)


def draw_grid(ui):
    """Refresh the visible grid without rebuilding cards or routes."""
    canvas, zoom = ui.canvas, ui.zoom
    left, top = canvas.canvasx(0), canvas.canvasy(0)
    right, bottom = left + canvas.winfo_width(), top + canvas.winfo_height()
    spacing = 24 * zoom if zoom >= .75 else 48 * zoom
    view = tuple(math.floor(v / spacing) for v in (left, top, right, bottom))
    key = (spacing, view)
    if getattr(ui, '_grid_view', None) == key:
        return
    ui._grid_view = key
    canvas.delete('grid')
    for col in range(view[0], view[2]+1):
        for row in range(view[1], view[3]+1):
            x, y = col*spacing, row*spacing
            canvas.create_oval(x, y, x+1.5, y+1.5, fill='#cbd7e7', outline='', tags='grid')
    canvas.tag_lower('grid')


def draw_network(ui):
    c, z = ui.canvas, ui.zoom
    c.delete('all')
    ui._grid_view = None
    ui.hits = {}
    ui._edge_items, ui._incident_edges, ui._drawn_positions = {}, {}, {}
    ui._selection_frames, ui._wire_colors = {}, {}
    geo = ui._canvas_geometry = NetworkGeometry(ui.project)
    current_tag = ''
    fonts = {}

    def mark(item, hit):
        if hit is not None:
            ui.hits[item] = hit
        return item

    def font(size, bold, minimum=6):
        key = (size, bold, minimum)
        if key not in fonts:
            spec = ('Microsoft YaHei UI', -max(minimum, round(size * z)), 'bold' if bold else 'normal')
            fonts[key] = (spec, tkfont.Font(root=c, font=spec))
        return fonts[key]

    def text(x, y, value, size, color, *, anchor='w', bold=False, hit=None, width=None, minimum=6):
        spec, face = font(size, bold, minimum)
        if width is not None:
            value = _fits(value, face, width * z)[0]
        return mark(c.create_text(x * z, y * z, text=value, anchor=anchor, fill=color,
                                  font=spec, tags=current_tag), hit)

    def rounded(x, y, w, h, fill, *, outline='', width=1, hit=None, r=12):
        points = (x+r,y,x+w-r,y,x+w,y,x+w,y+r,x+w,y+h-r,x+w,y+h,x+w-r,y+h,
                  x+r,y+h,x,y+h,x,y+h-r,x,y+r,x,y)
        return mark(c.create_polygon(*(v*z for v in points), smooth=True, splinesteps=10,
                                     fill=fill, outline=outline, width=width*z, tags=current_tag), hit)

    def line(*points, color, width=1, hit=None):
        return mark(c.create_line(*_coordinates(points, z), fill=color, width=max(.65, width*z),
                                  capstyle='round', joinstyle='round', tags=current_tag), hit)

    def circle(x, y, radius, fill, *, outline='', width=1, hit=None):
        return mark(c.create_oval((x-radius)*z, (y-radius)*z, (x+radius)*z, (y+radius)*z,
                                  fill=fill, outline=outline, width=width*z, tags=current_tag), hit)

    node_by_id = {node['id']: key for key, (_, node, _) in ui.nodes.items()}
    incoming_count = dict.fromkeys(node_by_id, 0)
    boxes, paths = geo.boxes(), []
    for edge in ui.project['connections']:
        identity = edge['id']
        current_tag = 'wire:' + identity
        for node_id in (edge['source']['id'], edge['target']):
            ui._incident_edges.setdefault(node_by_id[node_id], []).append(edge)
        incoming_count[edge['target']] += int(edge['enabled'])
        hit = ('edge', identity)
        base = WIRE if edge['enabled'] else WIRE_OFF
        ui._wire_colors[identity] = base
        active = ui.selected == hit
        color = WIRE_ACTIVE if active else base
        routes = geo.routes(edge, boxes)
        paths.extend(routes)
        items = [mark(c.create_line(*_coordinates(route, z), fill=color, width=(2.6 if active else 1.85)*z,
                                    dash=() if edge['enabled'] else (5, 4), arrow='last',
                                    arrowshape=(7*z, 9*z, 3.5*z), joinstyle='round', capstyle='round',
                                    tags=(current_tag, 'wires')), hit) for route in routes]
        ui._edge_items[identity] = items

    ldo_observations = {row['unit']: row for row in (ui._review or {}).get('ldo', ())}
    for key, (kind, node, point) in ui.nodes.items():
        current_tag = 'node:' + key
        ui._drawn_positions[current_tag] = dict(point)
        x, y = point['x'], point['y']
        h = node_height(node)
        spec = node.get('spec', {})
        palette = 'ldo' if spec.get('topology') == 'LDO' else kind
        accent, tint, panel_line, bg, title_ink, label_ink = PALETTES[palette]
        border = '#27465c' if kind == 'bus' else '#d2dfeb'
        hit = (kind, node['id'])
        active = ui.selected == hit
        rounded(x+1, y+4, WIDTH, h, '#e0e8f3', r=14)
        frame = rounded(x, y, WIDTH, h, bg, outline=accent if active else border,
                        width=2 if active else 1, hit=hit, r=14)
        ui._selection_frames[hit] = (frame, border, accent)
        rounded(x+12, y+12, 3, 9, accent, r=1.5)
        caption = topology_label(kind, spec)
        text(x+22, y+16, node['id'] + '  ·  ' + caption, 10, accent, bold=True, width=231)
        if node['enabled']:
            circle(x+265, y+15, 3, '#56d8b3' if kind == 'bus' else '#249578')
        else:
            text(x+268, y+15, '停用', 9, '#ffcc87' if kind == 'bus' else '#a05d1f', anchor='e')
        delete = ('delete', key)
        rounded(x+278, y+6, 17, 18, tint, hit=delete, r=5)
        line((x+283,y+12),(x+290,y+19),color=label_ink,hit=delete)
        line((x+290,y+12),(x+283,y+19),color=label_ink,hit=delete)

        title_face = font(17, True)[1]
        name = _fits(node['name'], title_face, 158*z, lines=2 if z >= .62 else 1)
        for row, label in enumerate(name):
            text(x+16, y+(45 if len(name) == 1 else 36+18*row), label, 17, title_ink, bold=True)

        if kind == 'bus':
            value = f"{_voltage(node['min'], node['max'])}   ·   {node['capacity']:.4g} W"
        elif kind == 'junction':
            value = f"母线容量 {node['capacity']:.4g} W"
        elif kind == 'load':
            limit = (_voltage(node['min'], node['max']) if node['min'] and node['max'] else
                     f"≥{node['min']:.4g} V" if node['min'] else f"≤{node['max']:.4g} V" if node['max'] else '')
            value = f"{node['power']:.4g} W" + ('   ·   '+limit if limit else '')
        elif palette == 'ldo':
            value = f"{spec['V_out']:.4g} V   ·   {spec['I_out_max']*1000:.4g} mA"
            observation = ldo_observations.get(node['id'])
            if observation and observation['max_loss'] is not None:
                value += f"   ·   耗散 {observation['max_loss']:.3g} W"
        else:
            rails = node['rails']
            value = f"{sum(r['P_out'] for r in rails):.4g} W"
            if len(rails) > 1:
                value += f'   ·   {len(rails)} 路输出'
            else:
                value = f"{rails[0]['V_out']:.4g} V   ·   {value}"
        text(x+16, y+73, value, 12, label_ink, width=171)

        rounded(x+190, y+26, 102, 58, tint, outline=panel_line, r=7)
        draw_preview(c, kind, spec, x+191, y+27, color=accent, zoom=z, tag=(current_tag, 'preview:'+key))
        if kind != 'bus':
            ax, ay = input_anchor(point)
            count = incoming_count[node['id']]
            port_hit = ('input', node['id'])
            circle(ax, ay, 6, '#ffffff', outline=accent, width=1.7, hit=port_hit)
            text(x+11, ay, 'IN' + (f' ×{count}' if count > 1 else ''), 10, accent, bold=True, hit=port_hit)

        rails = node['rails'] if kind == 'unit' else ([{}] if kind in ('bus', 'junction') else [])
        from qr_bias import internal_port
        for i, rail in enumerate(rails, 1):
            ax, ay = output_anchor(point, i)
            if kind=='unit' and internal_port(spec,i):
                text(x+288, ay, 'OUT2 · 芯片 VCC', 10, accent, anchor='e', width=105, minimum=5)
                continue
            label = f"OUT{i}   {rail['V_out']:.4g} V" if rail else ('DC 输出' if kind == 'bus' else '母线输出')
            port_hit = ('output', dict(kind=kind, id=node['id'], output=i))
            if i > 1:
                line((x+190, ay-9.5), (x+289, ay-9.5), color=panel_line)
            text(x+288, ay, label, 10, accent, anchor='e', hit=port_hit, width=105, minimum=5)
            circle(ax, ay, 5.5, accent, outline=bg, width=1.5, hit=port_hit)
        if kind == 'unit':
            open_hit = ('open', node['id'])
            rounded(x+57, y+86, 85, 21, tint, hit=open_hit, r=6)
            text(x+67, y+96, '进入设计  ›', 11, accent, bold=True, hit=open_hit)

    for edge in ui.project['connections']:
        if edge['mode'] != 'diode':
            continue
        identity = edge['id']
        current_tag = 'diode:' + identity
        p = geo.diode_point(edge)
        x, y = p['x'], p['y']
        ui._drawn_positions[current_tag] = dict(p)
        hit = ('diode', identity)
        active = ui.selected == ('edge', identity)
        normal = '#b7c9de'
        w, h = 2*DIODE_HALF_WIDTH, 2*DIODE_HALF_HEIGHT
        rounded(x-DIODE_HALF_WIDTH, y-DIODE_HALF_HEIGHT+2, w, h, '#dfe8f3', r=7)
        frame = rounded(x-DIODE_HALF_WIDTH, y-DIODE_HALF_HEIGHT, w, h,
                        '#ffffff' if edge['enabled'] else '#f2f4f7', outline=WIRE_ACTIVE if active else normal,
                        width=2 if active else 1, hit=hit, r=7)
        ui._selection_frames['edge', identity] = (frame, normal, WIRE_ACTIVE)
        ink = '#3b6393' if edge['enabled'] else '#6c7e94'
        line((x-23,y),(x-18,y),(x-18,y-5),(x-8,y),(x-18,y+5),(x-18,y),color=ink)
        line((x-8,y-5),(x-8,y+5),color=ink)
        text(x-3, y, f"{edge['vf']:.3g} V", 10, ink, bold=True, width=31)

    if not ui.nodes:
        text(44, 64, '从上方增加输入源、电源模块、OR 汇流或负载', 17, '#4d6179')
    left, top, right, bottom = geo.bounds(paths)
    ui._canvas_bounds = left, top, right, bottom
    c.configure(scrollregion=(min(0, (left-28)*z), min(0, (top-28)*z),
                              max((right+48)*z, c.winfo_width()), max((bottom+48)*z, c.winfo_height())))
    draw_grid(ui)
    if ui.selected and ui.selected[0] == 'edge':
        update_selection(ui, None)


def draw_pending(ui, target):
    c, z = ui.canvas, ui.zoom
    c.delete('pending')
    start = ui._canvas_geometry.output(ui.link)
    path = orthogonal_route(start, target, end_lead=0)
    c.create_line(*_coordinates(path, z), width=1.7, dash=(5, 4), fill=WIRE, tags='pending')


def update_selection(ui, previous):
    """Restyle selection while preserving connections and all hit targets."""
    for selection in (previous, ui.selected):
        if selection is None:
            continue
        active = selection == ui.selected
        frame = ui._selection_frames.get(selection)
        if frame:
            item, border, accent = frame
            ui.canvas.itemconfigure(item, outline=accent if active else border,
                                    width=(2 if active else 1) * ui.zoom)
        kind, identity = selection
        if kind == 'edge' and identity in ui._wire_colors:
            for item in ui._edge_items[identity]:
                ui.canvas.itemconfigure(item, fill=WIRE_ACTIVE if active else ui._wire_colors[identity],
                                        width=(2.6 if active else 1.85) * ui.zoom)
            if active:
                last_wire = ui.canvas.find_withtag('wires')[-1]
                ui.canvas.tag_raise('wire:'+identity, last_wire)


def update_drag(ui, key, kind):
    """Translate the selected object and update only its incident branches."""
    c, z, geo = ui.canvas, ui.zoom, ui._canvas_geometry

    def move(tag, point):
        old = ui._drawn_positions[tag]
        c.move(tag, (point['x']-old['x'])*z, (point['y']-old['y'])*z)
        ui._drawn_positions[tag] = dict(point)

    if kind == 'node':
        move('node:'+key, ui.project['layout']['nodes'][key])
        edges = ui._incident_edges.get(key, ())
    else:
        edges = [next(e for e in ui.project['connections'] if e['id'] == key)]
    boxes = geo.boxes()
    for edge in edges:
        if edge['mode'] == 'diode':
            move('diode:'+edge['id'], geo.diode_point(edge))
        for item, route in zip(ui._edge_items[edge['id']], geo.routes(edge, boxes)):
            c.coords(item, *_coordinates(route, z))
