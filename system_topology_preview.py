"""Small power-stage symbols drawn directly on the system canvas."""
import math

from cot_settings import active as is_cot


def topology_label(kind, spec):
    if kind != 'unit':
        return {'bus': '输入源', 'junction': 'OR 汇流', 'load': '负载'}[kind]
    topology = spec.get('topology')
    if is_cot(spec):
        return f"{spec.get('buck_phases', 1)} 相 COT Buck"
    if topology == 'LLC':
        return ('全桥' if spec.get('llc_bridge') == 'full' else '半桥') + ' LLC'
    return {'BUCK': 'Buck 降压', 'BOOST': 'Boost 升压', 'BUCK-BOOST': '反相 Buck-Boost',
            'FLYBACK': '反激', 'QR-FLYBACK': '准谐振反激', 'ACF-FORWARD': '有源钳位正激',
            'LDO': 'LDO'}.get(topology, str(topology or '电源模块'))


def draw_preview(canvas, kind, spec, x, y, *, color, zoom, tag):
    """Draw a legible 100 × 56 thumbnail, independent of the solved circuit."""
    stroke = max(.65, 1.3 * zoom)

    def coordinates(*points):
        return tuple(v * zoom for px, py in points for v in (x + px, y + py))

    def path(*points, width=stroke):
        canvas.create_line(*coordinates(*points),
                           fill=color, width=width, capstyle='round', joinstyle='round', tags=tag)

    def oval(cx, cy, radius, *, filled=False):
        canvas.create_oval(*coordinates((cx-radius, cy-radius), (cx+radius, cy+radius)),
                           outline=color, fill=color if filled else '', width=stroke, tags=tag)

    def dot(cx, cy):
        oval(cx, cy, 1.3, filled=True)

    def block(left, top, right, bottom):
        canvas.create_rectangle(*coordinates((left, top), (right, bottom)),
                                fill='', outline=color, width=stroke, tags=tag)

    def between(a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)

        def point(t, side=0):
            return a[0] + t * dx - side * dy / length, a[1] + t * dy + side * dx / length

        return point

    def switch(a, b):
        p = between(a, b)
        path(a, p(.22), p(.74, -4))
        path(p(.78), b)
        for t in (.22, .78):
            dot(*p(t))

    def diode(a, b):
        p = between(a, b)
        path(a, p(.27), p(.27, 4), p(.70), p(.27, -4), p(.27))
        path(p(.70, -4.3), p(.70, 4.3))
        path(p(.70), b)

    def capacitor(a, b):
        p = between(a, b)
        path(a, p(.40)); path(p(.60), b)
        for t in (.40, .60):
            path(p(t, -4.3), p(t, 4.3))

    def coil(a, b, *, polarity=-1):
        p = between(a, b)
        path(*(p(i / 18, polarity * 3.1 * abs(math.sin(i * math.pi / 6))) for i in range(19)))

    def resistor(a, b):
        p = between(a, b)
        path(a, p(.14), *(p(.23 + i * .10, (-1) ** i * 4) for i in range(6)), p(.86), b)

    topology = spec.get('topology')
    if kind == 'bus':
        oval(35, 28, 15)
        path((29, 21), (41, 21)); path((35, 17), (35, 25))
        path((29, 35), (41, 35))
        path((35, 13), (35, 8), (77, 8)); path((35, 43), (35, 48), (77, 48))
        oval(79, 8, 1.8); oval(79, 48, 1.8)
    elif kind == 'junction':
        for row in (15, 41):
            path((9, row), (24, row)); diode((24, row), (52, row))
            path((52, row), (68, row), (68, 28))
            oval(7, row, 1.8)
        dot(68, 28)
        path((68, 28), (90, 28)); oval(92, 28, 1.8)
    elif kind == 'load':
        path((23, 12), (58, 12), (58, 17)); oval(21, 12, 1.8)
        resistor((58, 17), (58, 40))
        path((58, 40), (58, 45), (23, 45)); oval(21, 45, 1.8)
    elif topology == 'LDO':
        path((8, 21), (35, 21)); path((64, 21), (92, 21))
        block(35, 11, 64, 32)
        path((41, 24), (46, 24), (53, 18), (59, 18))
        path((49, 32), (49, 48)); capacitor((23, 21), (23, 48)); capacitor((78, 21), (78, 48))
        path((8, 48), (92, 48))
        dot(23, 21); dot(78, 21)
    elif topology == 'LLC':
        # The bridge supplies the series Lr-Cr tank and the transformer.
        block(4, 12, 21, 44)
        switch((10, 17), (10, 38))
        if spec.get('llc_bridge') == 'full':
            path((16, 19), (16, 23)); path((16, 30), (16, 36))
        path((21, 16), (24, 16)); coil((24, 16), (43, 16))
        capacitor((43, 16), (59, 16))
        coil((59, 16), (59, 42))
        coil((72, 16), (72, 42), polarity=1)
        path((65, 18), (65, 39)); path((67, 18), (67, 39))
        path((59, 42), (21, 42)); diode((72, 16), (94, 16)); path((72, 42), (94, 42))
    elif topology in ('FLYBACK', 'QR-FLYBACK', 'ACF-FORWARD'):
        forward = topology == 'ACF-FORWARD'
        path((6, 12), (26, 12)); coil((26, 12), (26, 35))
        path((32, 13), (32, 34)); path((35, 13), (35, 34))
        coil((42, 12), (42, 35), polarity=1)
        dot(20, 15); dot(48, 15 if forward else 32)
        switch((26, 35), (26, 51)); path((26, 51), (6, 51))
        path((42, 35), (42, 51), (94, 51))
        diode((42, 12), (65, 12))
        if forward:
            diode((64, 51), (64, 12)); coil((65, 12), (87, 12)); path((87, 12), (94, 12))
            path((26, 36), (12, 36)); capacitor((12, 36), (12, 44))
            switch((12, 44), (12, 51)); dot(26, 36)
        else:
            path((65, 12), (94, 12))
        capacitor((89, 12), (89, 51)); dot(89, 12)
    else:
        path((6, 49), (94, 49))
        if topology == 'BOOST':
            path((6, 14), (16, 14)); coil((16, 14), (44, 14)); diode((44, 14), (73, 14))
            path((73, 14), (94, 14)); switch((44, 14), (44, 49)); dot(44, 14)
        elif topology == 'BUCK-BOOST':
            path((6, 14), (21, 14)); switch((21, 14), (45, 14))
            coil((45, 14), (45, 49)); diode((74, 14), (45, 14)); path((74, 14), (94, 14))
            dot(45, 14)
        else:  # Buck, with a diode or a synchronous lower switch.
            path((6, 14), (16, 14)); switch((16, 14), (45, 14)); coil((45, 14), (77, 14))
            path((77, 14), (94, 14)); dot(45, 14)
            if is_cot(spec):
                switch((45, 14), (45, 49))
            else:
                diode((45, 49), (45, 14))
        capacitor((84, 14), (84, 49)); dot(84, 14)
