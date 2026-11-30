"""Static, dependency-light raster of the transformer preview for design reports."""
from __future__ import annotations

from base64 import b64encode
from collections import defaultdict
from io import BytesIO
from math import pi
from pathlib import Path

from matplotlib import get_data_path
import numpy as np
from PIL import Image, ImageColor, ImageDraw, ImageFont

from transformer_preview_scene import build_scene
from winding_layout import transformer_windings


def _route(placement):
    if placement['route_type'] == 'circular':
        def circular(angle, offset):
            radial = np.column_stack((np.cos(angle), np.sin(angle)))
            return radial * (placement['r0_mm'] + offset)[:, None]
        return circular

    if placement['route_type'] == 'rounded_rectangle':
        rect = placement['rounded_rectangle_mm']
        half = np.array([rect['width_mm'], rect['height_mm']]) / 2
        radius = min(rect['corner_radius_mm'], *half)
        signs = np.array([(1, 1), (-1, 1), (-1, -1), (1, -1)])
        angles = np.linspace(0, pi / 2, 9)[None, :] + np.arange(4)[:, None] * pi / 2
        arc = np.stack((np.cos(angles), np.sin(angles)), axis=-1)
        polygon = (signs[:, None] * (half - radius) + radius * arc).reshape(-1, 2)
        polygon += rect['center_xy_mm']
    else:
        polygon = np.asarray(placement['path_xy_mm'], dtype=float)
    # Drop coincident joins and preserve the outward offset convention of the 3D viewer.
    polygon = polygon[np.linalg.norm(polygon - np.roll(polygon, 1, axis=0), axis=1) > 1e-10]
    following = np.roll(polygon, -1, axis=0)
    if np.sum(polygon[:, 0] * following[:, 1] - polygon[:, 1] * following[:, 0]) < 0:
        polygon = polygon[::-1]
        following = np.roll(polygon, -1, axis=0)
    tangents = following - np.roll(polygon, 1, axis=0)
    normals = tangents[:, [1, 0]] * [1, -1]
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    distance = np.r_[0, np.cumsum(np.linalg.norm(following - polygon, axis=1))]

    def polygonal(angle, offset):
        target = np.mod(angle / (2 * pi), 1) * distance[-1]
        center = np.column_stack([
            np.interp(target, distance, np.r_[column, column[0]]) for column in polygon.T])
        outward = np.column_stack([
            np.interp(target, distance, np.r_[column, column[0]]) for column in normals.T])
        outward /= np.maximum(np.linalg.norm(outward, axis=1), 1e-12)[:, None]
        return center + offset[:, None] * outward
    return polygonal


def _core_triangles(scene):
    groups = []
    for part in (scene.get('core_mesh') or {}).get('parts', ()):
        vertices = np.asarray(part['positions']).reshape(-1, 3) + part['position_mm']
        gap = scene['gap_mm']
        if scene['gap_kind'] == 'spacer':
            vertices[:, 2] += part['half'] * gap / 2
        elif scene['gap_kind'] == 'center_leg_ground' and part['role'] == 'center':
            cut = gap if scene['core']['template'] == 'ei_rect' else gap / 2
            height = np.ptp(vertices[:, 2])
            if cut >= height:
                raise ValueError('声明气隙大于或等于中柱高度，请核对加工尺寸')
            far_end = max(vertices[:, 2]) if part['half'] > 0 else min(vertices[:, 2])
            vertices[:, 2] = far_end + (vertices[:, 2] - far_end) * (1 - cut / height)
        groups.append(vertices[np.asarray(part['indices']).reshape(-1, 3)])
    return np.concatenate(groups) if groups else np.empty((0, 3, 3))


def _paths(scene):
    """Use preview turns, directions, layer joins and declared lead coordinates."""
    if not scene['windings']:
        return []
    placement = scene['placement']
    route = _route(placement)
    z0 = placement['z0_mm']
    paths = []
    for index, winding in enumerate(scene['windings']):
        tracks = {}
        keys = sorted({(turn['wire_index'], turn['sub_bundle_index'])
                       for section in winding['sections'] for turn in section['turns']})
        offsets = {key: (i - (len(keys) - 1) / 2) * min(.1, .6 / len(keys))
                   for i, key in enumerate(keys)}
        # Use the opening on the near side, as in the default assembled view.
        phase = -pi / 2 + ((index + 1) // 2) * .18 * (1 if index % 2 else -1)
        for section in winding['sections']:
            by_track = defaultdict(list)
            for turn in section['turns']:
                by_track[turn['wire_index'], turn['sub_bundle_index']].append(turn)
            sign = -1 if section['direction'] == 'cw' else 1
            for key, turns in by_track.items():
                ordered = sorted(turns, key=lambda t: t['turn_index'],
                                 reverse=section['axial_start'] == 'upper')
                centers = np.asarray([t['center_mm'] for t in ordered])
                steps = 40 if scene['summary']['displayed_bundles'] < 1000 else 16
                sample = np.linspace(-.5, len(centers) - .5, len(centers) * steps + 1)
                axial, radial = [np.interp(sample, np.arange(len(centers)), axis) for axis in centers.T]
                xy = route(phase + offsets[key] + sign * (sample + .5) * 2 * pi, radial)
                path = np.column_stack((xy, axial + z0))
                wire = ordered[0]
                thickness = (wire['width_mm'] * wire['height_mm']) ** .5
                tracks[section['id'], key] = (path, thickness, centers)
                paths.append((path, thickness, winding['color']))
        for join in winding['crossovers']:
            for key in keys:
                first = tracks.get((join['from_section'], key))
                second = tracks.get((join['to_section'], key))
                if first is None or second is None:
                    continue
                start, finish = first[0][-1], second[0][0]
                width = max(first[1], second[1])
                if join['kind'] == 'declared':
                    points = [start, *join['path_xyz_mm'], finish]
                elif join['kind'] == 'pin_return':
                    offset = first[2][-1, 1] + width
                    xy = route(np.array([phase + offsets[key]]), np.array([offset]))[0]
                    low = z0 - max(width * .65, .20)
                    points = [start, (*xy, start[2]), (*xy, low), (*finish[:2], low), finish]
                else:
                    points = [start, finish]
                paths.append((np.asarray(points), width, winding['color']))
    for lead in scene['leads']:
        paths.append((np.asarray(lead['path_xyz_mm']), None, '#536879'))
    return paths


def _projection(parts, paths, image_size):
    # An isometric-style view facing the winding window with a visible top face.
    direction = np.array([.43, -.89, .57])
    direction /= np.linalg.norm(direction)
    right = np.cross([0, 0, 1], direction)
    right /= np.linalg.norm(right)
    camera = np.column_stack((right, -np.cross(direction, right), direction))
    core = parts @ camera
    strands = [(points @ camera, width, color) for points, width, color in paths]
    cloud = np.concatenate([core.reshape(-1, 3), *(points for points, _, _ in strands)])
    low, high = np.min(cloud[:, :2], axis=0), np.max(cloud[:, :2], axis=0)
    width, height = image_size
    scale = min(np.array([width, height]) * .85 / np.maximum(high - low, .1))
    translation = np.array([width, height]) / 2 - (low + high) * scale / 2
    return core, strands, scale, translation


def _raster(scene):
    triangles = _core_triangles(scene)
    paths = _paths(scene)
    if not len(triangles) and not paths:
        return None
    image = Image.new('RGB', (2000, 1330), '#f7faff')
    draw = ImageDraw.Draw(image, 'RGBA')
    core, strands, scale, translation = _projection(triangles, paths, image.size)
    if scene['windings']:
        translation[1] -= 28
    layers = []
    if len(core):
        cross = np.cross(core[:, 1] - core[:, 0], core[:, 2] - core[:, 0])
        shade = abs(cross @ [.26, -.49, .83]) / np.maximum(np.linalg.norm(cross, axis=1), 1e-10)
        for depth, face, light in zip(core[:, :, 2].mean(axis=1), core[:, :, :2], shade):
            tint = round(57 * light)
            color = (52 + tint, 80 + tint, 110 + tint, 37)
            layers.append((depth, face, color, 0))
    highlights = {}
    for points, width, color in strands:
        pixel_width = max(2, round(scale * width)) if width is not None else 2
        highlights[color] = tuple(round(channel * .77 + 255 * .23)
                                  for channel in ImageColor.getrgb(color))
        for a, b in zip(points, points[1:]):
            layers.append(((a[2] + b[2]) / 2, (a[:2], b[:2]), color, pixel_width))
    layers.sort(key=lambda item: item[0])
    for _, vertices, color, width in layers:
        xy = [tuple(point) for point in np.rint(np.asarray(vertices) * scale + translation)]
        if width:
            draw.line(xy, fill=color, width=width)
            # Fill joints so adjoining strokes stay continuous even in a tight bend.
            x, y = xy[0]
            r = (width - 1) / 2
            draw.ellipse((x - r, y - r, x + r, y + r), fill=color)
            draw.line(xy, fill=highlights[color], width=max(1, width // 4))
        else:
            draw.polygon(xy, fill=color)
    if scene['windings']:
        font = ImageFont.truetype(Path(get_data_path()) / 'fonts/ttf/DejaVuSans.ttf', size=29)
        keys = [(f"{w['id']}  {w['turns']} T", w['color']) for w in scene['windings']]
        widths = [round(draw.textlength(label, font=font)) + 65 for label, _ in keys]
        x = (image.width - sum(widths)) / 2
        for (label, color), width in zip(keys, widths):
            draw.rounded_rectangle((x, 1238, x + 27, 1256), radius=5, fill=color)
            draw.text((x + 35, 1248), label, fill='#263a52', font=font, anchor='lm')
            x += width
    stream = BytesIO()
    image.resize((1200, 798), Image.Resampling.LANCZOS).save(stream, format='PNG')
    return b64encode(stream.getvalue()).decode('ascii')


def build_transformer_report_image(parameters, result):
    """Return the actual calculated transformer view, or an actionable missing-data note."""
    rows = transformer_windings(result)
    if not rows:
        return None
    transformer = result['mag']['transformer']
    core_name = transformer.get('core') or parameters.get('core_choice') or '自定义磁芯'
    caption = f'{core_name} 变压器三维结构'
    try:
        scene = build_scene(core_name, rows, parameters.get('winding_config'),
                            gap=transformer.get('gap_design'))
        image = _raster(scene)
    except (OSError, ValueError) as exc:
        return dict(image_png=None, caption=caption, notes=[f'三维结构待补。{exc}'])
    notes = list(scene['notes'])
    if scene['windings']:
        turns = '，'.join(f"{w['id']} {w['turns']} 匝" for w in scene['windings'])
        caption += f"（{scene['summary']['layer_count']} 层，{turns}）"
        if any(w['crossovers'] for w in scene['windings']):
            notes.append('报告静态图简化处理未声明跨线的弯曲和局部隆起。')
    if not scene.get('core_mesh'):
        caption += '，磁芯外形待补'
    if not scene['windings']:
        caption += '，绕组外形待补'
    return dict(image_png=image, caption=caption, notes=notes)


def transformer_report_image(bundle):
    """Pick the same frozen hardware reference as the report."""
    cases = [case for case in bundle['cases'] if case.get('result') is not None and not case.get('error')]
    if not cases:
        return None
    reference_id = bundle.get('hardware_reference')
    reference = next((case for case in cases if case.get('id') == reference_id), cases[0])
    item = build_transformer_report_image(reference['p'], reference['result'])
    if item and len(cases) > 1 and not bundle.get('fixed_hardware'):
        voltage = reference.get('voltage')
        if voltage is None:
            voltage = reference['p']['V_in']
        item['caption'] = f"{reference['id']}（{voltage:g} V）· {item['caption']}"
    return item
