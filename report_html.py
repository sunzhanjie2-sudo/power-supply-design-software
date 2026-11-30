"""Single-file design report from the same prepared bundle as Word and Excel."""
from base64 import b64encode
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from html import escape
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from component_report import component_reference_tables
from design_report_identity import design_report_title
from engineering_acceptance import STATE_LABELS
from input_range_report import export_input_range_docx
from report_acceptance_tables import (
    PENDING_HEADERS, SOURCE_NAMES, SUMMARY_HEADERS, _condition, _margin, _threshold, _unit,
    comparison_rows, display, endpoint_ids, simulation_step_rows, summary_tables,
)
from report_architecture import (
    acceptance_columns, acceptance_sections, acceptance_snapshot, case_heading, missing_evidence_note,
)
from report_html_charts import build_charts
from report_xlsx import _math_text


ASSETS = Path(__file__).resolve().parent / 'resources' / 'design_report'


def _text(value):
    return escape(str(value))


def _table(headers, rows, *, first_links=(), rich=False, compact=False):
    if not rows:
        return ''
    head = ''.join(f'<th scope="col">{_text(v)}</th>' for v in headers)
    labels = [f' data-column="{_text(v)}"' for v in headers] if compact else None
    body = []
    for index, row in enumerate(rows):
        cells = list(row) if rich else [_text(display(value)) for value in row]
        if first_links:
            cells[0] = f'<a class="evidence-link" href="#metric-{_text(first_links[index])}">{cells[0]}</a>'
        rendered = [f'<td{labels[i] if labels else ""}>{cell}</td>' for i,cell in enumerate(cells)]
        body.append('<tr>' + ''.join(rendered) + '</tr>')
    modifier = ' compact-table' if compact else ''
    return (f'<div class="table-wrap{modifier}"><table><thead><tr>{head}</tr></thead>'
            '<tbody>'+''.join(body)+'</tbody></table></div>')


def _pill(state, label=None):
    return f'<span class="pill {state}">{_text(label or STATE_LABELS[state])}</span>'


def _plot_link(links, key, case, source, views):
    return ''.join(
        f'<button type="button" class="chart-link js-only" data-chart="{_text(view)}" '
        f'data-focus-case="{case}" data-guide="{_text(guide)}">{_text(views[view]["title"])}</button>'
        for view, guide in links.get((key, case, source), ())
    )


def _evidence_case(item, case, label, ratings, views, links):
    cell = item['cases'][case]
    unit, factor = _unit(item)
    rating = ratings.get(item['id'], {}).get('rating')
    rating_line = (f'<p class="muted">器件额定值 {_text(display(rating*factor))} {_text(unit)}</p>'
                   if rating is not None else '')
    headers = ('来源', '取值工况', f'读数 / {unit}' if unit else '读数', '允许值',
               '裕量 / 百分点' if unit == '%' else '裕量', '判定', '曲线')
    rows = []
    for source, name in SOURCE_NAMES.items():
        value = cell.get(source)
        if value is None:
            continue
        margin = _margin(item,cell,source)
        decision = cell['states'][source]
        rows.append((_text(name), _text(_condition(item,cell,source)), _text(display(value*factor)),
                     _text(_threshold(item,cell)), _text(display(margin*factor if margin is not None else None)),
                     _pill(decision), '<div class="trace-links">'+_plot_link(links,item['id'],case,source,views)+'</div>'))
    state = cell['status']
    note = cell.get('calculation_error') or cell.get('reason') or ''
    if record := cell.get('measurement_record'):
        source = ' · '.join(filter(None,(record.get('source'),record.get('evidence_ref'))))
        if source:
            note += ('。' if note else '')+f'实测记录 {source}'
    reading = _table(headers,rows,rich=True,compact=True) if rows else '<p class="muted">该输入工况尚无有效读数。</p>'
    return (f'<div class="evidence-case" data-case="{case}" data-state="{state}">'
            f'<h4>{_text(label)} {_pill(state)}</h4>'
            f'{rating_line}'
            f'{reading}{f"<p class=muted>{_text(note)}</p>" if note else ""}</div>')


def _acceptance_html(snapshot, labels, views, links, *, bom_in_calculation):
    rows = snapshot['rows']
    grouped = acceptance_sections(snapshot, rows)
    catalog = snapshot.get('component_catalog') or {}
    ratings = {check['id']: check for check in catalog.get('checks', [])}
    rails = sorted({int(m[1]) for row in rows if (m := re.match(r'^out([0-9]+)_',row['id']))})
    categories = {}
    blocks = []
    for group_index, (group_name, _, sections) in enumerate(grouped,1):
        subsections = []
        for section_index, (section_name, items) in enumerate(sections,1):
            if not items:
                continue
            category = f'{group_index}-{section_index}'
            categories[category] = section_name or group_name or '验收指标'
            cards = []
            for item in items:
                key, name = item['id'], item['name']
                rail = re.match(r'^out([0-9]+)_', key)
                rail_id = f'OUT{rail[1]}' if rail else ''
                chips = ''.join(
                    f'<span data-case-label="{case}" data-state="{item["cases"][case]["status"]}">'
                    + _pill(item['cases'][case]['status'], f'{label} · {STATE_LABELS[item["cases"][case]["status"]]}')
                    + '</span>' for case,label in labels.items())
                content = ''.join(_evidence_case(item,case,label,ratings,views,links) for case,label in labels.items())
                cards.append(f'<details class="metric" id="metric-{_text(key)}" data-category="{category}" data-rail="{rail_id}">'
                             f'<summary><span class="metric-name">{_text(name)}</span><span class="pills">{chips}</span></summary>'
                             f'<p class="muted">{_text(item["note"])}</p>{content}</details>')
            heading = f'<h4 class="device-heading">{_text(section_name)}</h4>' if section_name else ''
            subsections.append(f'<section class="metric-group">{heading}{"".join(cards)}</section>')
        if subsections:
            blocks.append(f'<section class="category"><h3>{_text(group_name or "指标")}</h3>'+''.join(subsections)+'</section>')
    option_sets = (
        ('category', '器件 / 指标类型', '全部类型', categories),
        ('rail', '输出路', '全部输出路', {f'OUT{i}': f'OUT{i}' for i in rails}),
        ('case', '输入工况', '全部输入', labels),
        ('state', '验收状态', '全部状态', {k:STATE_LABELS[k] for k in ('review','undefined','pass','stale')}),
    )
    select = ''.join(
        f'<label for="filter-{key}">{name}<select id="filter-{key}"><option value="">{all_items}</option>'
        + ''.join(f'<option value="{_text(value)}">{_text(label)}</option>' for value,label in values.items())
        + '</select></label>' for key,name,all_items,values in option_sets)
    extra = []
    for title, headers, records, _ in component_reference_tables(catalog):
        if bom_in_calculation and title == '关键器件清单':
            continue
        extra.append(f'<details class="pending"><summary>{_text(title)}</summary>{_table(headers,records)}</details>')
    if issues := snapshot.get('issues'):
        states = dict(STATE_LABELS, open='待整改', closed='已处理')
        records = [(i['id'],i['title'],states.get(i['effective_status'],i['effective_status']),
                    i.get('description'),i.get('evidence')) for i in issues]
        extra.append('<details class="pending"><summary>整改记录</summary>'
                     + _table(('编号','问题','状态','说明','证据'),records)+'</details>')
    basis = (f'<p class="muted">器件限值依据《{_text(catalog["source"])}》{_text(catalog["zone"])} 区。'
             '有降额因数的指标按额定值乘降额因数核对。</p>' if catalog.get('source') else '')
    return (
        '<section class="panel" id="acceptance"><div class="section-heading"><h2>工程验收</h2>'
        f'<span class="muted" id="filter-count" aria-live="polite">{len(rows)} 项指标</span></div>'
        '<div class="filters js-only" aria-label="验收筛选">'
        '<label for="filter-search">搜索位号或指标<input id="filter-search" type="search" placeholder="例如 Q1 或纹波"></label>'
        f'{select}<button id="reset-filters" type="button" class="outline">清除筛选</button></div>'
        + ''.join(blocks) + '<p id="empty-filter" hidden>当前筛选条件下没有指标。</p>'
        + basis + ''.join(extra) + '</section>')


def _summary_html(snapshot, evidence_columns, coverage, *, lead=''):
    summary = snapshot['summary']
    line, failed, pending = summary_tables(snapshot, evidence_columns)
    groups = ''.join(
        _pill(group['summary']['state'],group['title']+' · '+group['summary']['label'])
        for group in snapshot['groups'])
    pending_section = (
        '<details class="pending"><summary>待补资料与工况</summary>'
        + _table(PENDING_HEADERS,pending) + '</details>' if pending else '')
    notes = ''.join(f'<p class="muted">{_text(note)}</p>' for note in
                    (*snapshot['evidence_notes'],missing_evidence_note(snapshot)) if note)
    return ('<section class="panel" id="review"><div class="section-heading"><h2>评审结论</h2>'
            f'<span class="pills">{groups}</span></div>{lead}<p class="summary-line">{_pill(summary["state"])} '
            f'{_text(line)}</p>'
            + _table(SUMMARY_HEADERS,[row for _,row in failed],first_links=[key for key,_ in failed],compact=True)
            + coverage + pending_section + notes + '</section>')


def _steps_html(bundle, snapshot, evidence_columns, labels):
    headers, simulated = simulation_step_rows(snapshot,evidence_columns)
    calculated = []
    inverted = bundle['base_spec'].get('topology') == 'BUCK-BOOST'
    for case in bundle['cases']:
        if case['id'] not in labels or case.get('error'):
            continue
        result = case.get('result') or {}
        steps = ((result.get('loop') or {}).get('load_step') or {})
        if not steps.get('available'):
            continue
        port = f'OUT{steps["feedback_output"]}'
        for direction, key in (('10% → 90%','rise'),('90% → 10%','fall')):
            step = steps[key]
            low, high = step['min_V'], step['max_V']
            if inverted:
                low, high = -high, -low
            delay = step['settling_s']
            calculated.append((labels[case['id']],f'{port} → {port}',direction,low,high,
                               delay*1000 if delay is not None else '窗内未恢复',
                               f'回到终值 ±{display(step["settling_band_V"]*1000)} mV'))
    blocks = ''
    for title, rows in (('计算 · 双向负载阶跃',calculated),('仿真 · 双向负载阶跃',simulated)):
        if rows:
            blocks += f'<details class="curve-table"><summary>{title}</summary>{_table(headers,rows)}</details>'
    compare_headers, compare = comparison_rows(snapshot,evidence_columns)
    if compare:
        blocks += '<details class="curve-table"><summary>同工况计算与仿真偏差</summary>'+_table(compare_headers,compare)+'</details>'
    return blocks


def _curves_html(views, labels, step_tables):
    if not views:
        return ('<section class="panel" id="curves"><h2>曲线与数据</h2>'
                '<p class="muted">当前快照未提供可读点的曲线。</p>'+step_tables+'</section>')
    groups = defaultdict(list)
    for key, view in views.items():
        groups[view['group']].append(f'<option value="{_text(key)}">{_text(view["title"])}</option>')
    options = ''.join(f'<optgroup label="{_text(group)}">{"".join(entries)}</optgroup>'
                      for group, entries in groups.items())
    toggles = ''.join(f'<label class="legend {case}"><input type="checkbox" data-endpoint="{case}" checked>'
                      f'<span class="swatch"></span>{_text(label)}</label>' for case,label in labels.items())
    return (f'<section class="panel" id="curves"><h2>曲线与数据</h2><div class="js-only">'
            f'<div class="chart-controls"><label for="chart-choice">曲线<select id="chart-choice">{options}</select></label>'
            f'<fieldset id="endpoints"><legend>显示工况</legend>{toggles}</fieldset></div>'
            '<div class="plot-caption"><h3 id="plot-title"></h3><div class="zoom" aria-label="曲线缩放">'
            '<button class="outline" type="button" id="zoom-in" aria-label="放大曲线">＋</button>'
            '<button class="outline" type="button" id="zoom-out" aria-label="缩小曲线">−</button>'
            '<button class="outline" type="button" id="zoom-reset">复位</button></div></div>'
            '<p class="muted" id="plot-conditions"></p>'
            '<canvas id="curve-canvas" tabindex="0" role="img" aria-labelledby="plot-title" aria-describedby="plot-help"></canvas>'
            '<output id="readout">移动指针读取采样点</output><p class="muted" id="plot-help">'
            '拖框放大。键盘 ← / → 读点，＋ / − 缩放。验收极值采用对应工况的统计值。</p></div>'
            '<noscript><p>在计算明细内可查看静态图表。</p></noscript>'+step_tables+'</section>')


def _image(doc, blip, alt):
    image = doc.part.related_parts[blip.get(qn('r:embed'))]
    encoded = b64encode(image.blob).decode('ascii')
    return f'<img loading="lazy" decoding="async" src="data:{image.content_type};base64,{encoded}" alt="{_text(alt)}">'


def _mathml(node):
    """Map the Word formula nodes produced by word_math to browser math."""
    tag = node.tag.rsplit('}', 1)[-1]
    children = {entry.tag.rsplit('}', 1)[-1]: entry for entry in node}

    def body(name):
        return _mathml(children[name]) if name in children else '<mrow></mrow>'

    def prop(group, key, default):
        entry = node.find(f'{qn("m:" + group)}/{qn("m:" + key)}')
        return entry.get(qn('m:val'), default) if entry is not None else default

    if tag == 'r':
        value = node.findtext(qn('m:t')) or ''
        token = ('mn' if re.fullmatch(r'[0-9.]+', value) else
                 'mo' if value in '()[]=+-−·×±/:,;；≥≤≈<>' else 'mi')
        style = ' mathvariant="normal"' if token == 'mi' and prop('rPr','sty','i') == 'p' else ''
        return f'<{token}{style}>{_text(value)}</{token}>'
    scripts = {'sSub':('msub','e','sub'), 'sSup':('msup','e','sup'), 'sSubSup':('msubsup','e','sub','sup'),
               'f':('mfrac','num','den')}
    if tag in scripts:
        operator, *parts = scripts[tag]
        return f'<{operator}>' + ''.join(map(body,parts)) + f'</{operator}>'
    if tag == 'rad':
        if prop('radPr','degHide','0') == '1':
            return f'<msqrt>{body("e")}</msqrt>'
        return f'<mroot>{body("e")}{body("deg")}</mroot>'
    if tag == 'd':
        expressions = [_mathml(entry) for entry in node if entry.tag == qn('m:e')]
        separator = f'<mo>{_text(prop("dPr","sepChr",","))}</mo>'
        return (f'<mrow><mo>{_text(prop("dPr","begChr","("))}</mo>' + separator.join(expressions)
                + f'<mo>{_text(prop("dPr","endChr",")"))}</mo></mrow>')
    if tag == 'nary':
        operator = _text(prop('naryPr','chr','∑'))
        return f'<mrow><msubsup><mo>{operator}</mo>{body("sub")}{body("sup")}</msubsup>{body("e")}</mrow>'
    return '<mrow>' + ''.join(_mathml(entry) for entry in node if not entry.tag.endswith('Pr')) + '</mrow>'


def _equation(node):
    return f'<math aria-label="{_text(_math_text(node))}">{_mathml(node)}</math>'


def _document_sections(doc, nodes, *, level=1, leading='关键计算结果'):
    """Render native report content at the selected chapter level."""
    sections, title, blocks = [], leading, []
    for index, node in enumerate(nodes):
        if node.tag == qn('w:tbl'):
            grid = Table(node, doc)
            if node.xpath('.//a:blip'):
                headers = [cell.text for cell in grid.rows[0].cells]
                pictures = [
                    '<div class="figure-cell"><strong>'+_text(headers[i])+'</strong>'
                    + ''.join(_image(doc,b,headers[i] or title or '报告图') for b in cell._tc.xpath('.//a:blip'))+'</div>'
                    for row in grid.rows if row._tr.xpath('.//a:blip')
                    for i,cell in enumerate(row.cells)
                ]
                blocks.append('<div class="figure-pair">'+''.join(pictures)+'</div>')
            else:
                values = []
                for row in grid.rows[1:]:
                    values.append([_text(cell.text) + ' '.join(_equation(m) for m in cell._tc.xpath('.//m:oMath'))
                                   for cell in row.cells])
                blocks.append(_table([c.text for c in grid.rows[0].cells],values,rich=True))
            continue
        if node.tag != qn('w:p'):
            continue
        p = Paragraph(node,doc)
        text = p.text.strip()
        if p.style.name == f'Heading {level}' and text:
            if blocks:
                sections.append((title, ''.join(blocks)))
            title = re.sub(r'^\d+(?:\.\d+)*\s+', '', text)
            if title == '评审结论':
                title = '关键计算结果'
            blocks = []
        elif (heading := re.fullmatch(r'Heading ([1-9])',p.style.name)) and text:
            if int(heading[1]) > level:
                size = min(5, 2+int(heading[1])-level)
                blocks.append(f'<h{size}>{_text(text)}</h{size}>')
        elif math := node.xpath('.//m:oMath'):
            lead = re.sub(r'\s*\(\d+\)\s*$', '', text).strip()
            equation = '　'.join(filter(None,(_text(lead),*map(_equation,math))))
            blocks.append(f'<div class="equation">{equation}</div>')
        elif images := node.xpath('.//a:blip[@r:embed]'):
            caption = ''
            if index+1 < len(nodes) and nodes[index+1].tag == qn('w:p'):
                next_p = Paragraph(nodes[index+1], doc)
                if next_p.style.name == 'Caption':
                    caption = next_p.text
            blocks.append('<figure>'+''.join(_image(doc,img,caption or title or '报告图') for img in images)+'</figure>')
        elif p.style.name == 'Caption' and text:
            blocks.append(f'<p class="caption">{_text(text)}</p>')
        elif text or node.xpath('.//w:hyperlink//w:t/text()'):
            text = text or ''.join(node.xpath('.//w:hyperlink//w:t/text()'))
            text = text.replace('上述为原生 Word 数学对象。', '')
            if text:
                blocks.append(f'<p>{_text(text)}</p>')
    if blocks:
        sections.append((title,''.join(blocks)))
    return sections


def _module_markup(sections, prefix):
    nav, content = [], []
    for i,(title,body) in enumerate(sections,1):
        if not title:
            content.append(f'<div class="module-body">{body}</div>')
            continue
        anchor = f'{prefix}-{i}'
        nav.append(f'<a href="#{anchor}">{_text(title)}</a>')
        content.append(f'<details class="module" id="{anchor}"><summary>{_text(title)}</summary>'
                       f'<div class="module-body">{body}</div></details>')
    return ''.join(nav), ''.join(content)


def _case_labels(columns, bundle, spec):
    case_ids = endpoint_ids(columns)
    cases = {case['id']:case for case in (bundle or {}).get('cases', ())}
    labels = {}
    for case_id,label in zip(case_ids,columns):
        case = cases.get(case_id)
        voltage_key = 'V_in_min' if case_id == 'Vinmin' else 'V_in_max'
        voltage = case.get('voltage') if case else spec.get(voltage_key,spec.get('V_in'))
        labels[case_id] = case_heading(dict(id=case_id,voltage=voltage),len(case_ids)) if isinstance(voltage,(float,int)) else label
    return labels


def _write_html_page(path, *, title, navigation, body, labels, views, context=''):
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
    case_tags = ''.join(f'<span class="case-tag {key}">{_text(label)}</span>' for key,label in labels.items())
    tags = f'<div class="case-tags">{case_tags}</div>' if case_tags else ''
    subtitle = f'<p class="report-context">{_text(context)}</p>' if context else ''
    data = json.dumps(dict(views=views,labels=labels),ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<','\\u003c')
    css = (ASSETS/'design.css').read_text(encoding='utf-8')
    script = (ASSETS/'design.js').read_text(encoding='utf-8')
    page = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; '
        'style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
        f'<title>{_text(title)}</title><style>{css}</style></head><body id="top">'
        '<a class="skip" href="#review">跳到评审结论</a><div class="report-layout">'
        '<aside><div class="side-brand"><span aria-hidden="true">∿</span><strong>开关电源设计</strong></div>'
        f'<nav aria-label="报告目录">{navigation}</nav></aside><main>'
        f'<header class="hero"><div class="report-date">{stamp} UTC+08:00</div><h1>{_text(title)}</h1>'
        f'{subtitle}{tags}</header>'
        f'{body}</main></div>'
        f'<script id="chart-data" type="application/json">{data}</script><script>{script}</script></body></html>'
    )
    target = Path(path)
    target.parent.mkdir(parents=True,exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent,suffix='.html.tmp',delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(page.encode('utf-8'))
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target


def export_input_range_html(path, range_result, *, compensation_state=None, mos_real_time=False, tolerance_result=None):
    base = range_result['base_spec']
    snapshot = acceptance_snapshot(base,range_result)
    columns, _ = acceptance_columns(snapshot,range_result)
    labels = _case_labels(columns,range_result,base)
    views, links = build_charts(range_result,snapshot,labels)

    # Reuse the native report's tables, equations and figures.
    doc = Document()
    result = export_input_range_docx(None,range_result,document=doc,save=False,include_acceptance=False,
                                     compensation_state=compensation_state,mos_real_time=mos_real_time,
                                     tolerance_result=tolerance_result)
    nav, calculation = _module_markup(_document_sections(doc,list(doc.element.body)), 'calculation')
    title = design_report_title(base,range_result.get('power_supply_name'))
    notes = [f'{labels[c["id"]]} 求解失败。{c.get("error") or "该端点无结果。"}'
             for c in range_result['cases'] if c['id'] in labels and (c.get('error') or not c.get('result'))]
    if not result['hardware_fixed']:
        notes.append(range_result.get('hardware_note') or '共同磁件配置待核对。')
    cross = range_result.get('cross_regulation') or {}
    if cross.get('supported') and not cross.get('complete'):
        notes.append('交叉调整率还有角点待复核。')
    coverage = ''.join(f'<p class="coverage">{_text(note)}</p>' for note in notes)
    navigation = ('<a href="#review">评审结论</a><a href="#acceptance">工程验收</a>'
                  '<a href="#curves">曲线与数据</a><a href="#calculation">计算明细</a>'
                  f'<div class="nav-chapters">{nav}</div>')
    body = (_summary_html(snapshot,columns,coverage) + _acceptance_html(
        snapshot,labels,views,links,bom_in_calculation=bool(result['successful_cases']) and base['topology'] != 'LLC')
        + _curves_html(views,labels,_steps_html(range_result,snapshot,columns,labels))
        + f'<section class="panel" id="calculation"><h2>计算明细</h2>{calculation}</section>')
    target = _write_html_page(path,title=title,navigation=navigation,body=body,labels=labels,views=views)
    result.update(path=str(target),displayed_case_count=len(labels),chart_count=len(views),
                  acceptance_summary=snapshot['summary'])
    return result
