"""Build the standalone controller handbook from the same settings used by the editors."""
from base64 import b64encode
from hashlib import sha256
from html import escape
from itertools import product
import json
import math

from lxml import html

from app_resources import resource_path
from help_modulation_figures import modulation_figure

ASSETS = resource_path('resources/help/controller')


def number(value):
    return f'{value:g}' if isinstance(value, (int, float)) else str(value)


def options(choices):
    return '　'.join(f'{key} = {label}' for key, label in (choices or {}).items())


def entry(key, label, initial, unit, explanation, note='', applicability=''):
    title = escape(label)
    value = escape(' '.join(x for x in (number(initial), unit) if x))
    lines = [f'<div class="parameter" id="field-{escape(key)}"><p class="field-title"><strong>{title}</strong> '
             f'<code>{escape(key)}</code></p><div class="field-meta">软件初值 <b>{value}</b>'
             f'{("　·　" + escape(applicability)) if applicability else ""}</div>']
    lines.extend(f'<p>{escape(sentence)}</p>' for sentence in (explanation, note) if sentence)
    return ''.join(lines) + '</div>'


def dictionary():
    from controller_logic import HELP, qr_definition, nonisolated_definition
    from cot_settings import DEFAULTS as cot_defaults
    from cot_ui_schema import schema
    from llc_settings import DEFAULTS as llc_defaults
    from mp6005 import DEFAULTS as psr_defaults
    from power_stage import DEFAULT_PARAMS
    from qr_spice_settings import applicable_keys
    from spice_export import CHOICES, SETTINGS, setting_group

    editorial = json.loads((ASSETS / 'fields.json').read_text(encoding='utf-8'))
    qr = qr_definition()['parameters']
    niso = nonisolated_definition()['parameters']
    profiles = {name: set(applicable_keys(topology)) for name, topology in
                [('定频反激', 'FLYBACK'), ('有源钳位正激', 'ACF-FORWARD'), ('QR', 'QR-FLYBACK'),
                 ('Buck PWM', 'BUCK'), ('Boost PWM', 'BOOST')]}
    groups = {}
    order = ['频率与 PWM','软启动逻辑','短路与过载保护','准谐振与 ZCD','VCC 偏置与启停',
             '有源钳位与 SYNC','Buck / Boost 原型','补偿与寄生','环路与交叉调整率','测试与对比报告']
    for key, (initial, _lo, _hi, label, unit) in SETTINGS.items():
        group = setting_group(key)
        purpose, meaning = HELP[key][1:]
        if key.startswith(('qr_', 'niso_')):
            data = (qr if key.startswith('qr_') else niso)[key]
            purpose, meaning = data['purpose'], data['meaning']
        if key in editorial['specific']:
            purpose, meaning = editorial['specific'][key]
        choices = options(CHOICES.get(key))
        scope = '、'.join(name for name, keys in profiles.items() if key in keys)
        if key == 'niso_ith_gain':
            scope = 'LTC3864 参考'
        elif key == 'niso_ramp_ratio':
            scope = 'TPS40200 参考'
        if key == 'load_after':
            meaning = '此项作用于单独导出的阶跃工程。正式对比报告按反馈路 10% ↔ 90% 双向阶跃测试。'
        groups.setdefault(group, []).append(entry(key, label, initial, unit, purpose + ' ' + meaning,
                                                 choices, scope))
    sections = []
    def add(anchor, heading, items):
        sections.extend([f'<h3 id="{anchor}">{escape(heading)}</h3>', *items])
    for idx, group in enumerate(order, 1):
        add(f'fields-pwm-{idx}', group, groups[group])
    for name, rows, defaults in [('design', editorial['design'], DEFAULT_PARAMS),
                                 ('cot', editorial['cot'], cot_defaults),
                                 ('llc', editorial['llc'], llc_defaults),
                                 ('psr', editorial['psr'], psr_defaults)]:
        heading = {'design': '单元左栏 · 采样与调制', 'cot': 'COT 的相数、定时与频率调节', 'llc':'LLC 的频率、换相与保护',
                   'psr':'MP6005 原边反馈的外围网络'}[name]
        items = [entry(key, label, defaults[key] * factor, unit, explanation, note)
                 for key, (label, factor, unit, explanation, note) in rows.items()]
        add('fields-' + name, heading, items)
    cot = schema()
    for idx, group in enumerate(cot['groups'], 1):
        items = []
        for field in group['fields']:
            value = field['default']
            if isinstance(value, (int,float)):
                value *= field['factor']
            items.append(entry('cot_config.' + field['key'], field['label'], value, field['unit'],
                               field['note'], options(field['choices'])))
        add(f'fields-cot-{idx}', 'COT · ' + group['name'], items)
    add('fields-phase', 'COT · 逐相公差与采样校正', [
        entry('cot_config.phase_parameters[].' + f['key'], f['label'], cot['phase_defaults'][f['key']],
              'A' if f['key'] == 'sense_offset_A' else '倍', editorial['phase'][f['key']])
        for f in cot['phase_fields']])
    return ''.join(sections)


def chart_state(kind, values):
    """The current ruler ends at turn-off; the VCC curve ends at the first UVLO crossing."""
    if kind == 'current':
        rs, delay_ns, blank_ns = values
        limit = .16 / (rs / 1000)
        crossing = (limit - 1) / 2
        decision = max(crossing, blank_ns / 1000)
        end = decision + delay_ns / 1000
        peak = 1 + 2 * end
        points = [(0, 1), (end, peak)]
        threshold, xmax, ymax = limit, 2, 5
        result = f'阈值对应 {limit:.2f} A，比较器在 {decision:.2f} µs 作出关断决定，关断电流为 {peak:.2f} A。'
        note = ('电流先到阈值，消隐仍在进行。到消隐结束才受理。' if crossing < blank_ns/1000 else
                '电流到达阈值时，消隐已经结束。')
        note += f' 传播延时又让电流上升了 {peak - (1 + 2 * decision):.2f} A。'
    else:
        bus, cap = values
        resistance, start_current, threshold = 330000., 45e-6, 13.5
        tau = resistance * cap * 1e-6
        final = bus - resistance * start_current
        end = -tau * math.log1p(-threshold / final)
        points = [(end * idx / 48 * 1000, -final * math.expm1(-end * idx / 48 / tau)) for idx in range(49)]
        peak, xmax, ymax = threshold, 1000, 16
        result = f'母线 {bus} V，储能电容 {cap} µF，预计 {end * 1000:.1f} ms 首次到达 13.5 V。'
        note = f'刚接通时电容净充电电流约 {(bus / resistance - start_current)*1000:.3f} mA。随后进入运行耗流与辅助绕组接管阶段。'
    def x(t): return 45 + 379 * t / xmax
    def y(v): return 160 - 132 * v / ymax
    path = ' '.join(f'{"M" if idx == 0 else "L"}{x(t):.2f},{y(v):.2f}' for idx, (t,v) in enumerate(points))
    return dict(path=path, threshold=round(y(threshold), 2), endX=round(x(points[-1][0]),2),
                endY=round(y(peak),2), result=result, note=note)


def teaching_figure(kind):
    if kind == 'current':
        controls = [('采样电阻', 'mΩ', (50, 80)), ('传播延时', 'ns', (100, 0, 250)), ('前沿消隐', 'ns', (250, 1200))]
        axis_x, axis_y, xmax, ymax = '开通后时间 / µs', '开关电流 / A', 2, 5
        caption = '图 3-1　同一条电流上升沿。虚线是阈值折算电流，圆点是开关实际关断时的电流。'
    else:
        controls = [('输入母线', 'V', (252, 442)), ('VCC 电容', 'µF', (22, 10, 47))]
        axis_x, axis_y, xmax, ymax = '上电后时间 / ms', 'VCC / V', 1000, 16
        caption = '图 6-1　启动电阻从零给 VCC 电容充电。曲线画到芯片第一次获得启动许可为止。'
    choices = [row[2] for row in controls]
    states = {','.join(map(str, vals)): chart_state(kind, vals) for vals in product(*choices)}
    first = next(iter(states.values()))
    bounds = ''.join(f'<label>{label}<select aria-label="{label}">' + ''.join(f'<option value="{v}">{v} {unit}</option>'
                     for v in vals) + '</select></label>' for label, unit, vals in controls)
    axes = []
    for i in range(5):
        x, y = 45+379*i/4, 160-132*i/4
        axes.append(f'<path d="M{x:g} 28V160 M45 {y:g}H424" stroke="#dae5ed"/>'
                    f'<text x="{x:g}" y="178" text-anchor="middle">{xmax*i/4:g}</text>'
                    f'<text x="38" y="{y+4:g}" text-anchor="end">{ymax*i/4:g}</text>')
    return (f'<figure class="ctl-lab" id="lab-{kind}" data-states="{escape(json.dumps(states,ensure_ascii=False),quote=True)}">'
        f'<div class="lab-controls">{bounds}<button type="button" class="reset-lab">恢复初值</button></div>'
        f'<svg viewBox="0 0 450 208" role="img" aria-label="{caption}"><g class="chart-axis">{"".join(axes)}'
        f'<text x="45" y="17">{axis_y}</text><text x="235" y="200" text-anchor="middle">{axis_x}</text></g>'
        f'<line class="threshold" x1="45" x2="424" y1="{first["threshold"]}" y2="{first["threshold"]}"/>'
        f'<path class="trace" d="{first["path"]}"/><circle class="end-dot" cx="{first["endX"]}" cy="{first["endY"]}" r="4"/></svg>'
        f'<div class="lab-reading" aria-live="polite"><strong>{first["result"]}</strong><p>{first["note"]}</p></div>'
        f'<figcaption>{caption} 教学估算。</figcaption></figure>')


def controller_book():
    text = (ASSETS / 'chapters.html').read_text(encoding='utf-8')
    text = text.replace('<!--current-lab-->', teaching_figure('current'))
    text = text.replace('<!--vcc-lab-->', teaching_figure('vcc'))
    for kind in ('voltage', 'cot', 'llc', 'light'):
        text = text.replace(f'<!--{kind}-lab-->', modulation_figure(kind))
    text = text.replace('<!--field-catalog-->', dictionary())
    doc = html.fragment_fromstring(text, create_parent='div')
    outline = [(1 if node.tag == 'h2' else 2, node.get('id'), node.text_content().strip())
               for node in doc.xpath('.//h2[@id] | .//h3[@id]')]
    return outline, text


def standalone_page(page, reader):
    """Keep the library reader, the figures and their controls in a single file."""
    style = (reader/'reader.css').read_text(encoding='utf-8') + '\n' + (ASSETS/'book.css').read_text(encoding='utf-8')
    script = (reader/'reader.js').read_text(encoding='utf-8') + '\n' + (ASSETS/'figures.js').read_text(encoding='utf-8')
    icon = b64encode(resource_path('icon.png').read_bytes()).decode('ascii')
    page = (page.replace('href="icon.png"', f'href="data:image/png;base64,{icon}"')
            .replace('<link rel="stylesheet" href="reader.css">', '<style>' + style + '</style>')
            .replace('<link rel="stylesheet" href="lessons.css">','')
            .replace('<script defer src="reader.js"></script>', '')
            .replace('<a class="home" href="index.html">','<a class="home" href="#reading-start">')
            .replace('/</span> 帮助中心','/</span> 控制器手册')
            .replace('<a class="back" href="index.html">← 全部手册</a>','<a class="back" href="#dictionary">查参数索引 ↓</a>')
            .replace('<a href="index.html">全部手册</a>','<a href="#sources">原厂资料</a>')
            .replace('</body>', '<script>' + script + '</script>\n</body>'))
    return page, b64encode(sha256(script.encode('utf-8')).digest()).decode('ascii')
