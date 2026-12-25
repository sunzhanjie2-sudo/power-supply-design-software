"""Offline joint report from the same chapters and evidence as the print reports."""
from joint_simulation_report import REPORT_TITLE, _build_joint_document, _input_label
from report_architecture import acceptance_columns
from report_html import (
    _acceptance_html, _case_labels, _curves_html, _document_sections, _module_markup,
    _pill, _steps_html, _summary_html, _table, _text, _write_html_page,
)
from report_html_charts import build_charts


CHAPTERS = {
    'run': '共同需求与运行记录',
    'field': '电磁仿真与矩阵回填',
    'calculation': '采用回填参数后的设计计算',
    'circuit': '电路仿真与设计对照',
    'trace': '适用范围与证据追溯',
}


def _overview(context, columns, receipt):
    review = context['review']
    snapshot = review['acceptance']
    lead = '<p class="summary-line">'+_pill('review' if review['workflow_incomplete'] else 'pass',review['workflow'])+'</p>'
    stages = ((context['field_available'],'电磁场解','field'),(context['margin_available'],'回填矩阵','field'),
              (receipt['complete_design_snapshot'],'设计计算快照','calculation'),
              (receipt['circuit_evidence_available'],'电路仿真','circuit'))
    ribbon = ''.join(f'<a href="#{target}"><small>0{i}　{label}</small>'
                     + _pill('pass' if ready else 'undefined','有记录' if ready else '待补')+'</a>'
                     for i,(ready,label,target) in enumerate(stages,1))
    lead += f'<div class="stage-ribbon" aria-label="本次证据">{ribbon}</div>'
    coverage = ('<p class="coverage">待补主要证据见上方标记，打开对应章节核对原因。</p>'
                if any(not ready for ready,_,_ in stages) else '')
    coverage += _table(('关键指标','本次值'),context['key_results'],compact=True)
    if review['review_rows']:
        expanded = ' open' if review['workflow_incomplete'] else ''
        coverage += (f'<details class="pending"{expanded}><summary>流程与仿真复核</summary>'
                     + _table(('项目','观察与要求'),review['review_rows'],compact=True)+'</details>')
    if snapshot is not None:
        return _summary_html(snapshot,columns,coverage,lead=lead)
    return f'<section class="panel" id="review"><h2>评审结论</h2>{lead}{coverage}</section>'


def write_joint_html(path, record, *, design_run=None, spice_result=None, archive_directory=None):
    """Embed a verified joint run's calculations, figures and interactive evidence."""
    document, context, receipt = _build_joint_document(
        record, design_run=design_run, spice_result=spice_result, archive_directory=archive_directory,
        native_acceptance=False)
    bundle, spec = context['bundle'], context['spec'] or {}
    snapshot = context['review']['acceptance']
    columns, labels, views = [], {}, {}
    acceptance = '<section class="panel" id="acceptance"><h2>工程验收</h2><p class="muted">验收输入待补。</p></section>'
    if snapshot is not None:
        columns, _ = acceptance_columns(snapshot,bundle,spec)
        labels = _case_labels(columns,bundle,spec)
        chart_bundle = dict(bundle or {'base_spec':spec,'cases':[{'id':key} for key in labels]},
                            engineering_acceptance_evidence=context['evidence'])
        views, links = build_charts(chart_bundle,snapshot,labels,include_circuit_startup=True)
        has_design = bundle and spec.get('topology') != 'LLC' and any(
            case.get('result') and not case.get('error') for case in bundle['cases'])
        acceptance = _acceptance_html(snapshot,labels,views,links,bom_in_calculation=bool(has_design))
        step_tables = _steps_html(chart_bundle,snapshot,columns,labels)
    else:
        step_tables = ''

    navigation = ['<a href="#review">评审结论</a>']
    body = [_overview(context,columns,receipt)]
    if record.get('thermal'):
        from transformer_thermal_report import summary
        thermal = record['thermal']
        status = 'review' if thermal.get('status') != 'complete' else 'fail' if thermal['exceeded'] else 'pass'
        body.insert(0,'<p class="summary-line">'+_pill(status,'变压器热场')+' '+_text(summary(thermal))+'</p>')
    nodes = list(document.element.body)
    starts = list(context['chapters'].items())
    for (key,start), (_,end) in zip(starts,[*starts[1:],('',len(nodes))]):
        title = CHAPTERS[key]
        level = 2 if key in ('field','calculation','circuit') else 1
        sections = _document_sections(document,nodes[start:end],level=level,leading=None)
        if level == 1 and len(sections) == 1:
            nested, content = '', f'<div class="module-body">{sections[0][1]}</div>'
        else:
            nested, content = _module_markup(sections,key)
        navigation.append(f'<a href="#{key}">{title}</a>')
        if nested:
            navigation.append(f'<div class="nav-chapters">{nested}</div>')
        body.append(f'<section class="panel" id="{key}"><h2>{title}</h2>{content}</section>')
        if key == 'circuit':
            navigation.extend(('<a href="#acceptance">工程验收</a>','<a href="#curves">曲线与数据</a>'))
            body.extend((acceptance,_curves_html(views,labels,step_tables)))

    stamp = record.get('completed_at') or record.get('started_at') or ''
    subtitle = ' · '.join(filter(None,(context['topology'],'' if labels else _input_label(spec),
                                          f'运行日期 {stamp[:10]}' if stamp else '')))
    target = _write_html_page(path,title=REPORT_TITLE,navigation=''.join(navigation),body=''.join(body),
                              labels=labels,views=views,context=subtitle)
    incomplete = receipt['incomplete'] or not (context['field_available'] and context['margin_available'])
    return dict(receipt,path=str(target),displayed_case_count=len(labels),chart_count=len(views),incomplete=incomplete,
                acceptance_summary=(snapshot or {}).get('summary'))
