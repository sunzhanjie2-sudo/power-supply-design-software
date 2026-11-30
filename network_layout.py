"""Shared card, port and branch geometry for the desktop canvas and reports."""
from collections import defaultdict

from power_network import nodes, topological_order

WIDTH = 304
BODY_HEIGHT = 115
PORT_Y = 96
PORT_STEP = 19
DIODE_HALF_WIDTH = 31
DIODE_HALF_HEIGHT = 15
TOP = 34
LEFT = 36
ROW_GAP = 18
COLUMN_GAP = 60
DIODE_GAP = 96


def node_height(node):
    return BODY_HEIGHT + PORT_STEP * max(0, len(node.get('rails', ())) - 1)


def output_anchor(point, output):
    return point['x'] + WIDTH, point['y'] + PORT_Y + (output - 1) * PORT_STEP


def input_anchor(point):
    return point['x'], point['y'] + PORT_Y


def auto_positions(project):
    """Pack related nodes by supply depth, splitting tall stacks into columns."""
    kinds = {node['id']: (kind, node) for kind, node in nodes(project)}
    parents = defaultdict(list)
    for edge in project['connections']:
        parents[edge['target']].append(edge)
    depths, layers = {}, defaultdict(list)
    for identity in topological_order(project):
        depth = max((depths[e['source']['id']] + 1 for e in parents[identity]), default=0)
        depths[identity] = depth
        layers[depth].append(identity)

    # Tall terminal groups get more than one column instead of forcing a very
    # small fit-to-view scale. Tight pitch still leaves clearance at each port.
    stack_limit = min(1120, max(780, 360 * (len(kinds) / max(1, len(layers))) ** .5))
    ranks, columns = {}, []
    for identities in layers.values():
        def parent_rank(identity):
            ins = parents[identity]
            return sum(ranks[e['source']['id']] + (e['source']['output'] - 1) * .05
                       for e in ins) / max(1, len(ins))

        identities.sort(key=parent_rank)
        column, height = [], 0
        for index, identity in enumerate(identities):
            ranks[identity] = index
            span = node_height(kinds[identity][1]) + ROW_GAP
            if column and height + span > stack_limit:
                columns.append(column)
                column, height = [], 0
            column.append(identity)
            height += span
        columns.append(column)

    # Fold the layers when the reduction in width outweighs the extra return
    # lines. The score uses a typical workbench aspect ratio, independent of DPI.
    heights = [sum(node_height(kinds[i][1]) + ROW_GAP for i in column) for column in columns]
    gutters = [DIODE_GAP if any(e['mode'] == 'diode' for i in column for e in parents[i]) else COLUMN_GAP
               for column in columns]
    column_for = {identity: i for i, column in enumerate(columns) for identity in column}

    def view_score(count):
        bands = [slice(start, start+count) for start in range(0, len(columns), count)]
        width = max(len(heights[band])*WIDTH + sum(gutters[band][1:]) for band in bands)
        height = sum(max(heights[band]) for band in bands) + 84*(len(bands)-1)
        returns = sum(column_for[e['source']['id']] // count != column_for[e['target']] // count
                      for e in project['connections'])
        return min(1100/(width+60), 650/(height+40)) / (1 + .035*returns)

    if not columns:
        return {}
    widest = min(12, len(columns))
    fold = max(range(widest, min(4 if widest <= 4 else 3, widest)-1, -1), key=view_score)
    positions = {}
    band_top = TOP
    for start in range(0, len(columns), fold):
        x, band_bottom = LEFT, band_top
        for index in range(start, min(start+fold, len(columns))):
            if index != start:
                x += gutters[index]
            y = band_top
            for identity in columns[index]:
                kind, node = kinds[identity]
                positions[kind + ':' + identity] = dict(x=x, y=y)
                y += node_height(node) + ROW_GAP
            band_bottom = max(band_bottom, y)
            x += WIDTH
        band_top = band_bottom + 84
    return positions


def next_position(kind, node, placed):
    """Place a newly added node in the first gap in its usual column."""
    x = LEFT + ('bus', 'unit', 'junction', 'load').index(kind) * (WIDTH + COLUMN_GAP)
    y, height = TOP, node_height(node)
    for point, other_height in sorted(placed, key=lambda item: item[0]['y']):
        if abs(point['x'] - x) >= WIDTH + ROW_GAP:
            continue
        if y + height + ROW_GAP <= point['y']:
            break
        y = max(y, point['y'] + other_height + ROW_GAP)
    return dict(x=x, y=y)


def _tidy(points):
    result = []
    for point in points:
        if result and result[-1] == point:
            continue
        if len(result) >= 2:
            a, b = result[-2:]
            if ((a[0] == b[0] == point[0] and min(a[1], point[1]) <= b[1] <= max(a[1], point[1]))
                or (a[1] == b[1] == point[1] and min(a[0], point[0]) <= b[0] <= max(a[0], point[0]))):
                result.pop()
        result.append(point)
    return tuple(result)


def _crosses(a, b, box):
    left, top, right, bottom = box
    if a[1] == b[1]:
        return top < a[1] < bottom and min(a[0], b[0]) < right and max(a[0], b[0]) > left
    return left < a[0] < right and min(a[1], b[1]) < bottom and max(a[1], b[1]) > top


def orthogonal_route(a, b, boxes=(), *, start_lead=12, end_lead=12, near_start=False, return_y=None):
    """Favor a two-bend path, then use nearby horizontal clearance lanes."""
    sx, sy = a[0] + start_lead, a[1]
    tx, ty = b[0] - end_lead, b[1]
    best, best_score = None, None

    def consider(middle):
        nonlocal best, best_score
        # Test the inner path. The short stubs touch their own terminal boxes.
        blocked = sum(any(_crosses(p, q, box) for p, q in zip(middle, middle[1:])) for box in boxes)
        path = _tidy((a, *middle, b))
        length = sum(abs(p[0] - q[0]) + abs(p[1] - q[1]) for p, q in zip(path, path[1:]))
        score = (blocked, length, len(path))
        if best_score is None or score < best_score:
            best, best_score = path, score
        return blocked == 0

    def return_path(y):
        return ((sx, sy), (sx, y), (tx, y), (tx, ty))

    if sx <= tx:
        x = sx if near_start else (sx + tx) / 2
        if consider(((sx, sy), (x, sy), (x, ty), (tx, ty))):
            return best
        sides = {sx, tx}
        sides.update(value for l, t, r, btm in boxes for value in (l, r) if sx < value < tx)
        for x in sorted(sides, key=lambda value: (abs(value - (sx + tx) / 2), value))[:8]:
            if consider(((sx, sy), (x, sy), (x, ty), (tx, ty))):
                return best

    y_mid = (sy + ty) / 2
    if return_y is not None and return_y not in (sy, ty) and consider(return_path(return_y)):
        return best
    lanes = {min(sy, ty) - 26, max(sy, ty) + 26, y_mid}
    for left, top, right, bottom in boxes:
        if left < max(sx, tx) and right > min(sx, tx):
            lanes.update((top, bottom))
    for y in sorted(lanes - {sy, ty}, key=lambda value: (abs(sy - value) + abs(ty - value),
                                                       abs(value - y_mid), value))[:16]:
        consider(return_path(y))
    return best


class NetworkGeometry:
    def __init__(self, project):
        self.project = project
        points = project['layout']['nodes']
        self.nodes = {node['id']: (node, points[kind + ':' + node['id']])
                      for kind, node in nodes(project) if kind + ':' + node['id'] in points}
        groups = defaultdict(list)
        self._direct_targets = defaultdict(list)
        for edge in project['connections']:
            if edge['mode'] == 'diode' and edge['target'] in self.nodes and edge['source']['id'] in self.nodes:
                groups[edge['target']].append(edge)
            elif edge['mode'] == 'direct':
                source = edge['source']
                self._direct_targets[source['id'], source['output']].append(edge['target'])
        self._diode_slots = {}
        for edges in groups.values():
            edges.sort(key=lambda edge: (*self.output(edge['source'])[::-1], edge['id']))
            self._diode_slots.update((edge['id'], (i, len(edges))) for i, edge in enumerate(edges))

    def output(self, source):
        return output_anchor(self.nodes[source['id']][1], source['output'])

    def endpoints(self, edge):
        return self.output(edge['source']), input_anchor(self.nodes[edge['target']][1])

    def diode_point(self, edge):
        saved = self.project['layout'].get('diodes', {}).get(edge['id'])
        if saved is not None:
            return dict(saved)
        a, b = self.endpoints(edge)
        space = DIODE_HALF_WIDTH + 16
        # The diode sits in the input gutter. Separate markers on fan-in even
        # when two branches leave their source cards at the same height.
        x = max(a[0] + space, b[0] - space) if b[0] > a[0] else a[0] + space
        index, count = self._diode_slots[edge['id']]
        pitch = 2 * DIODE_HALF_HEIGHT + 12
        y = max(DIODE_HALF_HEIGHT + 12, b[1] - pitch * (count - 1) / 2) + index * pitch
        occupied = [(top-DIODE_HALF_HEIGHT-7, bottom+DIODE_HALF_HEIGHT+7)
                    for left, top, right, bottom in self.boxes()
                    if left < x + DIODE_HALF_WIDTH + 3 and right > x - DIODE_HALF_WIDTH - 3]
        if any(top < y < bottom for top, bottom in occupied):
            candidates = (v for interval in occupied for v in interval if v >= DIODE_HALF_HEIGHT+8)
            y = min((v for v in candidates if all(not top < v < bottom for top, bottom in occupied)),
                    key=lambda v: (abs(v-y), v), default=y)
        return dict(x=x, y=y)

    def boxes(self):
        return [(p['x'], p['y'], p['x'] + WIDTH, p['y'] + node_height(node))
                for node, p in self.nodes.values()]

    def routes(self, edge, boxes):
        a, b = self.endpoints(edge)
        source = edge['source']
        multi = len(self.nodes[source['id']][0].get('rails', ())) > 1
        lead = 10 + 6*(source['output']-1) if multi else 12
        if edge['mode'] == 'diode':
            p = self.diode_point(edge)
            before = (p['x'] - DIODE_HALF_WIDTH, p['y'])
            after = (p['x'] + DIODE_HALF_WIDTH, p['y'])
            return (orthogonal_route(a, before, boxes, start_lead=min(lead, max(6, before[0]-a[0]-4)),
                                     end_lead=4, near_start=multi),
                    orthogonal_route(after, b, boxes, start_lead=4))
        return_y = None
        if b[0] < a[0] + lead + 12:
            # Backtracking branches from the same output share a horizontal
            # lane across the fold wherever the destination remains clear.
            targets = (input_anchor(self.nodes[i][1]) for i in self._direct_targets[source['id'], source['output']])
            closest = min((p for p in targets if p[0] < a[0] + lead + 12),
                          key=lambda p: (abs(p[1]-a[1]), p[0], p[1]))
            if closest != b:
                reference = orthogonal_route(a, closest, boxes, start_lead=lead, near_start=multi)
                return_y = next((p[1] for p, q in zip(reference, reference[1:])
                                 if p[1] == q[1] and q[0] < p[0]), None)
        return (orthogonal_route(a, b, boxes, start_lead=lead, near_start=multi,
                                return_y=return_y),)

    def bounds(self, routes=()):
        rects = self.boxes()
        for edge in self.project['connections']:
            if edge['id'] in self._diode_slots:
                point = self.diode_point(edge)
                x, y = point['x'], point['y']
                rects.append((x - DIODE_HALF_WIDTH, y - DIODE_HALF_HEIGHT,
                              x + DIODE_HALF_WIDTH, y + DIODE_HALF_HEIGHT))
        rects += [(x, y, x, y) for path in routes for x, y in path]
        return (min([r[0] for r in rects] + [LEFT]), min([r[1] for r in rects] + [TOP]),
                max([r[2] for r in rects] + [600]), max([r[3] for r in rects] + [280]))


def diode_point(project, edge):
    return NetworkGeometry(project).diode_point(edge)


def scene_bounds(project):
    return NetworkGeometry(project).bounds()
