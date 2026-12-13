"""Key components and grouped stress checks for Word and Excel."""
import math

from component_management import SOURCE, STATUS, evaluate_components, stress_groups


DEVICE_SECTIONS = {
    'mos': 'MOS 应力与降额',
    'diode': '二极管应力与降额',
    'capacitor': '电容应力与降额',
    'resistor': '电阻功耗与降额',
    'magnetic': '磁件磁密与温升',
}


_GROUP_NOTES = {
    'mos': 'Vds 核查覆盖阻断电压及已计算的尖峰。电流按有效值或已配置的峰值额定条件核对。',
    'diode': '反向电压对比 Vrrm，正向电流按平均值或已配置的重复峰值额定条件核对。',
    'capacitor': '电压采用电容端电压包络。纹波按单颗 RMS 电流核查，额定值按实际频率和温度修正。',
    'resistor': '平均功耗对比允许值。脉冲功耗查器件手册。',
}


def _stress_label(check, kind):
    from report_architecture import component_check_label

    ref = check['ref']
    if kind == 'diode' and check['metric'] in ('voltage', 'peak'):
        if check['value'] is None:
            return ref + ' 反向电压'
        detail = next((text for text in ('含局部换流峰值', '周期模型峰值', '未考虑寄生尖峰')
                       if text in check['note']), '')
        if not detail:
            return ref + ' 反向电压'
        return f'{ref} 反向电压（{detail}）'
    if kind == 'capacitor':
        return ref + (' 电容端电压' if check['metric'] == 'voltage' else ' 纹波电流 RMS')
    return component_check_label(check)


def _reading(number, unit):
    return '—' if number is None else f'{number:.4g} {unit}'


def _conclusion(check):
    if check['state'] != 'undefined':
        return STATUS[check['state']]
    missing = []
    if check['rating'] is None:
        missing.append('额定值')
    if check['value'] is None:
        missing.append('应力')
    if check['factor'] is None:
        missing.append('降额因数')
    return '待补' + '、'.join(missing)


def component_reference_tables(data):
    """Identify the devices and their rated conditions without duplicating verdicts."""
    if not data.get('rows'):
        return
    yield '关键器件清单', ['位号 / 数量', '用途', '厂家', '型号', '封装'], [
        (f"{row['ref']} / {row['quantity'] or '参考'}", row['role'],
         row.get('manufacturer') or '—', row.get('model') or '—', row.get('package') or '—')
        for row in data['rows']], [.9, 2.2, 1.2, 1.7, 1.1]
    grouped = {}
    for row in data['rows']:
        grade = row.get('credibility')
        if not grade:
            continue
        record = grade.get('evidence') or {}
        detail = ' · '.join(filter(None,(grade['basis'],grade['source'],grade['scope'],record.get('record'))))
        key = (grade['label'],detail,grade['reason'])
        grouped.setdefault(key,[]).append(row['ref'])
    if grouped:
        yield '器件模型可信度', ['位号','等级','模型依据与适用范围','验证记录或待补项'], [
            ('、'.join(refs), *key) for key,refs in grouped.items()], [1.45,1.32,2.26,2.07]
    conditions = {}
    for row in data['rows']:
        detail = '。'.join(filter(None, (row.get('conditions'), row.get('note'))))
        if row.get('reverse_test_V'):
            detail = f"外部回灌最大反压 {row['reverse_test_V']:g} V。" + detail
        if detail:
            conditions.setdefault(detail, []).append(row['ref'])
    if conditions:
        yield '额定条件与资料', ['位号', '额定条件与备注'], [
            ('、'.join(refs), detail) for detail, refs in conditions.items()], [1.5, 5.6]


def derating_basis(check, limit, voltage_check=None):
    """Describe a frozen limit with the matching rule in the device catalog."""
    if check is None:
        return ''
    rule = check
    if limit is not None:
        rule = next((candidate for candidate in (check, voltage_check)
                     if candidate and candidate['limit'] is not None
                     and math.isclose(candidate['limit'], limit, rel_tol=1e-9, abs_tol=1e-12)), None)
    rating = check['rating']
    if check['metric'].startswith('current_'):
        return '待补适用电流' if rating is None else 'BOM 适用电流 ' + _reading(rating, check['unit'])
    basis = '待补额定值' if rating is None else '额定值 ' + _reading(rating, check['unit'])
    if rule is None:
        return basis + '\n限值取计算快照'
    if rule['factor'] is None:
        return basis + '\n待补降额因数'
    basis += f" × {rule['factor']:.0%}" if rating is not None else f"\n降额因数 {rule['factor']:.0%}"
    return basis + '\n' + rule['source'].removeprefix(SOURCE + ' / ')


def add_component_report(doc, p, res, *, title='1.4  关键器件与降额'):
    from docx_layout import _font, paragraph, section, table

    data = evaluate_components(p, res)
    section(doc, title)
    paragraph(doc, f"采用《{data['source']}》{data['zone']} 区。允许值等于额定值乘降额因数。{data['note']}", True)
    for group in stress_groups(data):
        kind, checks = group['kind'], group['checks']
        doc.add_heading(group['title'], 3)
        paragraph(doc, _GROUP_NOTES[kind], True)
        rows = []
        for check in checks:
            unit = check['unit']
            limit = _reading(check['limit'], unit)
            if check['factor'] is not None:
                limit += f" / {check['factor']:.0%}"
            rows.append((_stress_label(check, kind), _reading(check['value'], unit),
                         _reading(check['rating'], unit),
                         '—' if check['utilization'] is None else f"{check['utilization']:.1%}",
                         limit, _conclusion(check)))
        result = table(doc, ['位号 / 检查项', '计算应力', '额定值', '使用率', '允许值 / 因数', '结论'],
                       rows, [2.0, .85, .85, .65, 1.15, 1.6])
        colors = {'pass': '176342', 'review': 'AB2318', 'undefined': '8A5514'}
        for row, check in zip(result.rows[1:], checks):
            for run in row.cells[-1].paragraphs[0].runs:
                _font(run, 9, True, colors.get(check['state'], '444444'))
        sources = dict.fromkeys(check['source'].removeprefix(SOURCE + ' / ') for check in checks)
        paragraph(doc, '规则出处为 ' + '、'.join(sources) + '。', True)

    for heading, headers, rows, widths in component_reference_tables(data):
        doc.add_heading(heading, 2)
        table(doc, headers, rows, widths)
