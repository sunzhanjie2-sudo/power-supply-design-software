"""Compact review tables shared by the Word and Excel design reports."""
from collections import defaultdict
import hashlib
import math
import re

from engineering_acceptance import SOURCES, STATE_LABELS, _judge


SOURCE_NAMES = dict(zip(SOURCES, ('计算', '仿真', '实测')))
SUMMARY_HEADERS = ('超限指标', '单位', '允许值', '最坏值', '超出量', '输入与证据工况')
PENDING_HEADERS = ('待补内容', '影响指标', '输入工况', '核对动作')


def endpoint_ids(labels):
    return ('Vinmin',) if len(labels) == 1 else ('Vinmin', 'Vinmax')


def _unit(item):
    if item.get('metric') == 'eta' or item.get('id') == 'eta':
        return '%', 100
    unit = item.get('unit', '')
    if unit == 'T':
        return 'mT', 1000
    return ('°' if unit == 'deg' else unit), 1


def _number(number, scale=1):
    return None if number is None else number * scale


def display(value):
    if isinstance(value, float):
        return f'{value:.4g}'
    return '—' if value is None else str(value)


def _threshold(item, cell, *, with_unit=False):
    unit, scale = _unit(item)
    relation = cell.get('comparison') or item.get('comparison')
    limit = cell.get('limit', item.get('limit'))
    if relation == 'range' and cell.get('lower') is not None and cell.get('upper') is not None:
        text = f"{display(cell['lower']*scale)} 至 {display(cell['upper']*scale)}"
    elif limit is not None:
        symbol = {'<=':'≤','>=':'≥'}.get(relation, relation or '')
        text = f'{symbol} {display(limit*scale)}'.strip()
    else:
        return '待补限值'
    return f'{text} {unit}' if with_unit and unit else text


def _condition(item, cell, source):
    condition = (cell.get('conditions') or {}).get(source)
    if condition:
        return condition
    if source == 'measurement':
        return (cell.get('measurement_record') or {}).get('conditions') or '工况待补'
    if source == 'calculation':
        if item.get('id') == 'phase_margin':
            return '开环全部穿越'
        if '阻断平台' in item.get('note', ''):
            return '稳态阻断平台'
        return '设计工作点'
    return '窗口待补'


def _margin(item, cell, source):
    existing = cell.get('margins', {})
    if source in existing:
        return existing[source]
    if (cell.get('states') or {}).get(source) not in ('pass', 'review'):
        return None
    return _judge(cell.get(source), {**item, **cell})[1]


def _voltage(key, cell, labels):
    name = labels[0] if len(labels) == 1 else key
    return name if cell.get('V_in') is None else f"{cell['V_in']:g} V"


ORDER = ('review', 'stale', 'undefined', 'pass', 'na')
STATUS_NAMES = dict(STATE_LABELS, undefined='待补', stale='失效')


def metric_status(item, labels):
    """One verdict per indicator, taking the most restrictive displayed endpoint."""
    states = {item.get('cases', {}).get(key, {}).get('status', 'undefined')
              for key in endpoint_ids(labels)}
    return next((state for state in ORDER if state in states), 'undefined')


def review_overview(snapshot, labels):
    totals = dict.fromkeys(ORDER, 0)
    for item in snapshot.get('rows', ()):
        totals[metric_status(item, labels)] += 1
    return totals


def next_action(failed, pending):
    if failed:
        _, (subject, unit, limit, worst, _, location) = failed[0]
        suffix = '' if unit == '—' else f' {unit}'
        return (f'先核对 {subject}，{location}。读数 {display(worst)}{suffix}，'
                f'要求 {limit}{suffix}。')
    if pending:
        reason, _, vin, action = pending[0]
        return f'先处理“{reason}”（{vin}）。{action}。'
    return ''


def _subjects(names):
    """Only combine identical metric descriptions, preserving every designator."""
    by_label = defaultdict(list)
    for name in names:
        match = re.fullmatch(r'([A-Z][A-Z0-9_]*\d[A-Z0-9_]*)\s+(.+)', name)
        if match:
            by_label[True,match[2]].append(match[1])
        else:
            by_label.setdefault((False,name), [])
    return '\n'.join('、'.join(refs)+' '+label if refs else label
                     for (_,label),refs in by_label.items())


def summary_tables(snapshot, labels):
    keys = endpoint_ids(labels)
    failed, pending, endpoint_failures = [], defaultdict(list), 0
    def register(reason, subject, endpoints, action):
        if endpoints:
            pending[reason, '、'.join(endpoints), action].append(subject)

    for item in snapshot.get('rows', []):
        subject = item.get('name') or item['id']
        worst = None
        gaps = defaultdict(list)
        for key in keys:
            cell = item.get('cases', {}).get(key, {})
            vin = _voltage(key, cell, labels)
            if cell.get('status') == 'review':
                endpoint_failures += 1
                for source in SOURCES:
                    if cell.get('states', {}).get(source) != 'review':
                        continue
                    margin = _margin(item, cell, source)
                    if margin is not None and (worst is None or margin < worst[0]):
                        worst = (margin, cell, source, vin)
            if cell.get('status') in ('stale', 'undefined'):
                reason = cell.get('pending_reason') or ('证据已失效' if cell.get('status')=='stale' else '缺结果')
                if '限值' in reason:
                    action = '补器件额定值或降额条件' if item['id'].startswith('bom_') else '补设计限值'
                    if '结果' in reason:
                        action += '，再补该工况读数'
                elif '失效' in reason:
                    action = '按当前硬件更新证据'
                else:
                    action = '补该指标的有效工况读数'
                gaps[reason,action].append(vin)
            if snapshot.get('simulation_matched') and item['id'].startswith('out'):
                if item['id'].endswith('_ripple') and cell.get('simulation') is None:
                    gaps['满载稳态待补','延长满载观测，确认稳态后取纹波峰峰值'].append(vin)
                elif cell.get('coverage', {}).get('simulation') is False:
                    gaps['端口包络待补','补齐满载稳态、双向阶跃及已选错载角点'].append(vin)
                elif item['id'].endswith('_transient') and cell.get('simulation') is None:
                    gaps['负载阶跃待补','补齐 10%→90% 和 90%→10% 两个方向'].append(vin)
            if (snapshot.get('calculation_matched') and item['id'].endswith('_transient')
                    and cell.get('calculation') is None):
                gaps['缺计算阶跃响应','核对该路是否有独立负载扰动模型'].append(vin)
        for (reason,action), endpoints in gaps.items():
            register(reason, subject, endpoints, action)
        if worst is not None:
            margin, cell, source, vin = worst
            unit, scale = _unit(item)
            excess = -margin*scale if margin else '达到严格边界'
            values = (subject, unit or '—', _threshold(item, cell), cell[source]*scale, excess,
                      f'{vin} · {SOURCE_NAMES[source]} · {_condition(item,cell,source)}')
            failed.append((item['id'], values))
    summary = snapshot.get('summary',{})
    for reason in summary.get('blockers', ()):
        register('工作点不可用', '控制器', ['启动与调节'], reason)
    if summary.get('boundary_label')=='超限':
        register('容差超限',summary.get('boundary_issue','硬件边界'),['偏差组合'],'查看硬件容差边界与分布评估')
    pending_rows = [(reason, _subjects(names), vin, action) for (reason,vin,action),names in pending.items()]
    totals = review_overview(snapshot, labels)
    line = f"{sum(totals.values())} 项独立指标，{totals['review']} 项超限"
    for state in ORDER[1:]:
        if totals[state]:
            line += f'，{totals[state]} 项{STATUS_NAMES[state]}'
    if len(keys) > 1:
        line += f'。按输入端点合计 {endpoint_failures} 项次超限'
    if summary.get('evidence_line'):
        line += '。'+summary['evidence_line']
    if summary.get('blockers'):
        line = summary['label']+'，稳态读数仅供试算。'+line
    elif summary.get('boundary_label')=='超限':
        line='硬件容差越界。'+summary.get('boundary_issue','')+'。标称端点共 '+line
    return line, failed, pending_rows


def detail_table(items, labels, ratings=None):
    keys = endpoint_ids(labels)
    rating_col = ('器件额定值',) if ratings and any(i['id'] in ratings for i in items) else ()
    headers = ('验收指标', '单位', '证据与工况', *rating_col, '允许值', *labels, '最小裕量', '结论')
    rows, anchors = [], {}
    for item in items:
        unit, scale = _unit(item)
        anchors[item['id']] = len(rows) + 1
        grouped = {}
        for idx, key in enumerate(keys):
            cell = item.get('cases', {}).get(key, {})
            sources = [s for s in SOURCES if cell.get(s) is not None] or ['calculation']
            for source in sources:
                condition = _condition(item, cell, source)
                window = '启动' if condition.startswith('启动 ') else condition
                threshold = _threshold(item, cell)
                bounds = (cell.get('limit',item.get('limit')),cell.get('lower'),cell.get('upper'))
                cells = grouped.setdefault((source,window,threshold,bounds), {})
                cells[idx] = cell
        for (source,window,threshold,_), cells in grouped.items():
            values = [_number(cells.get(i, {}).get(source),scale) for i in range(len(keys))]
            states = [c.get('states', {}).get(source,'undefined') for c in cells.values()]
            margins = [m*scale for c in cells.values() if (m := _margin(item,c,source)) is not None]
            state = next((s for s in ('review','stale','undefined','pass','na') if s in states),'undefined')
            # Some older snapshots expose only an aggregate pending verdict.
            if state=='pass' and any(c.get('status')=='undefined' for c in cells.values()):
                state='undefined'
            rated = (_number(ratings.get(item['id'],{}).get('rating'), scale),) if rating_col else ()
            rows.append((item.get('name') or item['id'], unit or '—', f'{SOURCE_NAMES[source]} · {window}',
                         *rated, threshold, *values, min(margins, default=None), STATE_LABELS[state]))
    return headers, rows, anchors


def comparison_rows(snapshot, labels):
    rows = []
    for item in snapshot.get('rows', []):
        for key in endpoint_ids(labels):
            cell = item.get('cases', {}).get(key, {})
            delta = cell.get('delta_simulation')
            if delta is None or not math.isfinite(delta):
                continue
            unit, scale = _unit(item)
            rows.append((item['name'], _voltage(key,cell,labels), _condition(item,cell,'simulation'), unit,
                         _number(cell['calculation'],scale), _number(cell['simulation'],scale), delta))
    return ('指标','输入','取值工况','单位','计算','仿真','偏差 / %'), rows


def simulation_step_rows(snapshot, labels):
    headers = ('输入','激励 → 测点','负载阶跃','最低 / V','最高 / V','恢复 / ms','恢复判据')
    rows = []
    for item in snapshot.get('rows', []):
        if not item['id'].endswith('_transient'):
            continue
        port = item['id'].split('_',1)[0].upper()
        for key in endpoint_ids(labels):
            cell = item.get('cases',{}).get(key,{})
            for step in cell.get('simulation_steps',()):
                band, hold = step['band_pct'], step['hold_s']
                condition = '原记录未给出判据'
                if band is not None and hold is not None:
                    condition = f'回到参考电压 ±{band:g}%，保持至窗末且至少 {hold*1e6:.3g} µs'
                rows.append((_voltage(key,cell,labels),step['excitation']+' → '+port,step['direction'],
                             step['low'],step['high'],_number(step['recovery_s'],1000),condition))
    return headers, rows


def _anchor(key):
    return 'design_metric_' + hashlib.sha256(key.encode()).hexdigest()[:16]


def word_table(doc, headers, rows, ratios):
    from docx_layout import table
    from report_architecture import available_width
    width = available_width(doc)
    return table(doc, headers, [[display(v) for v in row] for row in rows],
                 [width * r / sum(ratios) for r in ratios])


def word_summary(doc, snapshot, labels):
    from docx_layout import paragraph
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    line, failed, pending = summary_tables(snapshot, labels)
    paragraph(doc, line)
    if action := next_action(failed, pending):
        from docx_layout import _font
        _font(doc.add_paragraph().add_run(action), 10.5, True, '942E25' if failed else '80530C')
    if failed:
        grid = word_table(doc, (*SUMMARY_HEADERS,'证据页'), [(*row,'') for _,row in failed],
                          (2.05,.55,.9,.9,.9,2.15,.7))
        for row, (key, _) in zip(grid.rows[1:],failed):
            cell = row.cells[-1].paragraphs[0]
            field = OxmlElement('w:fldSimple')
            field.set(qn('w:instr'), f' PAGEREF {_anchor(key)} \\h ')
            field.append(cell.add_run('查看')._r)
            cell._p.append(field)
    if pending:
        word_table(doc, PENDING_HEADERS, pending, (1.25,3.4,1.45,2.2))
    return {key for key,_ in failed}


def mark_evidence(grid, indices, keys, doc):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    for key, row in indices.items():
        if key not in keys:
            continue
        index = getattr(doc, '_design_evidence_id', 10000) + 1
        doc._design_evidence_id = index
        paragraph = grid.rows[row].cells[0].paragraphs[0]._p
        start, end = OxmlElement('w:bookmarkStart'), OxmlElement('w:bookmarkEnd')
        start.set(qn('w:id'), str(index))
        start.set(qn('w:name'), _anchor(key))
        end.set(qn('w:id'), str(index))
        paragraph.insert(1,start)
        paragraph.append(end)
