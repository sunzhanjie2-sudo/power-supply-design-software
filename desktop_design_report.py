"""Render desktop design reports from frozen inputs in an isolated writer."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory

from plants import resolve_controller_type
from power_stage import fmt_eng
from semiconductor import device_stress


CONTROLLER_NAMES = {'type2': '二型', 'type3': '三型'}


def build_markdown_report(p, op, wf, res):
    """Build a portable, human-readable snapshot of the current design."""
    stress = device_stress(op)
    from design_checks import check_catalog, STATE_LABELS
    from component_management import evaluate_components, stress_groups, STATUS as STRESS_STATUS
    checks = check_catalog(p,res,res.get('loop'))
    groups = stress_groups(evaluate_components(p,res))
    cot = op.get('cot')
    controller = ('恒定导通时间（COT）' if cot else
                  CONTROLLER_NAMES[resolve_controller_type(p.get('controller_type','auto'), p['control_mode'])])
    switch_label, current_label = ('每相开关频率', '每相电感') if cot else ('开关频率', '电感')
    stress_checks = [row for group in groups for row in group['checks']]
    pending = [c['name'] for c in checks if c['state'] == 'review']
    pending += [c['ref']+' '+c['name'] for c in stress_checks if c['state'] == 'review']
    missing = sum(c['state'] == 'undefined' for c in checks+stress_checks)
    lines = [
        '### 关键结论', '',
        f"**工作模式 {op['mode']}，计算效率 {res['eta']*100:.2f}%，输出纹波 {fmt_eng(wf['ripple_pp'],'V')}。**",
        f"需复核 {len(pending)} 项，待补数据 {missing} 项。", '',
        *['- '+name for name in pending], '',
        '### 设计规格', '',
        '| 项目 | 数值 |', '|---|---:|',
        f"| 拓扑 | {op['topology']} |",
        f"| 控制模式 | {p['control_mode']} |",
        f"| 控制器 | {controller} |",
        f"| 输入电压 | {fmt_eng(op['V_in'], 'V')} |",
        f"| 输出电压 | {fmt_eng(op['V_out'], 'V')} |",
        f"| 输出功率 | {fmt_eng(p['P_out'], 'W')} |",
        f"| {switch_label} | {fmt_eng(op['f_sw'], 'Hz')} |", '',
        '### 工作点', '',
        '| 项目 | 数值 |', '|---|---:|',
        f"| 占空比 D | {op['D']:.4f} |",
        f"| {current_label}纹波 ΔI | {fmt_eng(op['dI_L'], 'A')} |",
        f"| {current_label}峰值电流 | {fmt_eng(op['I_L_pk'], 'A')} |",
        f"| 输出纹波 | {fmt_eng(wf['ripple_pp'], 'V')} |",
        f"| 电容纹波电流 RMS | {fmt_eng(wf['i_c_rms'], 'A')} |",
        f"| 预设效率 | {op['eta_guess'] * 100:.2f}% |",
        f"| 最终计算效率 | {res['eta'] * 100:.2f}% |",
        f"| 预估 / 损耗反算输入功率 | {op['P_in_est']:.3f} / {res['P_in']:.3f} W |",
        f"| 总损耗 | {res['P_total']:.3f} W |", '',
        '### 设计检查', '',
        '| 检查项 | 当前值 | 限值或参考值 | 结论 |', '|---|---:|---:|---|',
    ]
    def fmt_check(value, unit):
        return fmt_eng(value,unit) if value is not None else '—'
    lines.extend(f"| {c['name']} | {fmt_check(c['value'],c['unit'])} | {fmt_check(c['limit'],c['unit'])} | {STATE_LABELS[c['state']]} |"
                 for c in checks)
    for group in groups:
        lines += ['', '### '+group['title'], '',
                  '| 位号 | 指标 | 应力 | 额定值 | 降额限值 | 结论 |',
                  '|---|---|---:|---:|---:|---|']
        for row in group['checks']:
            values = [fmt_check(row[key],row['unit']) for key in ('value','rating','limit')]
            lines.append('| '+' | '.join([row['ref'],row['name'],*values,STRESS_STATUS[row['state']]])+' |')
        if group['kind']=='diode':
            lines += ['', '寄生尖峰反压与外部反接反压待实测。']
    lines += [
        '', '### 损耗分解', '',
        '| 类别 | 损耗 |', '|---|---:|',
        f"| 半导体 | {res['P_semi']:.3f} W |",
        f"| 磁件 | {res['P_mag']:.3f} W |",
        f"| 电容 ESR | {res['P_cap']:.3f} W |",
        f"| 输入电容 ESR | {res['P_cap_in']:.3f} W |",
        f"| 采样电阻 | {res['P_sense']:.3f} W |",
        f"| RCD 钳位 | {res.get('P_rcd', 0.0):.3f} W |",
        f"| 有源钳位电容 ESR | {res.get('P_clamp', 0.0):.3f} W |",
        '',
    ]
    if cot:
        lines.extend(['### 同步交错 Buck', '',
                      f"{cot['phases']} 相共用一路输出，相邻相差 {cot['phase_shift_deg']:.4g}°。",
                      f"每相 ton = {fmt_eng(cot['ton_s'], 's')}，toff = {fmt_eng(cot['toff_s'], 's')}。",
                      f"电感汇流纹波 {fmt_eng(cot['total_output_current_ripple_A'], 'A')}pp，"
                      f"交错重复频率 {fmt_eng(cot['ripple_frequency_Hz'], 'Hz')}。", '', cot['scope']])
    if op['topology'] == 'ACF-FORWARD':
        lines += ['### 有源钳位正激', '', '| 项目 | 数值 |', '|---|---:|',
                  f"| 输出滤波电感 L | {fmt_eng(op['L'],'H')} |",
                  f"| 变压器励磁电感 Lm | {fmt_eng(op['Lm_forward'],'H')} |",
                  f"| 低侧钳位电容 | {fmt_eng(op['C_clamp'],'F')} |",
                  f"| 钳位电容稳态电压 | {op['V_clamp']:.3f} V |",
                  f"| 复位电压 | {op['V_reset']:.3f} V |",
                  f"| 励磁电流峰值 | ±{op['I_mag_pk']:.3f} A |",
                  f"| 建议最大环路 fc | {fmt_eng(op['fc_recommended_max'],'Hz')} |", '',
                  '| 辅助器件 | 最大电压 | RMS 电流 |', '|---|---:|---:|']
        for key, name in [('auxiliary','钳位 MOSFET'),('freewheel','续流二极管')]:
            s = stress[key]
            lines.append(f"| {name} | {fmt_eng(s['V_max'],'V')} | {fmt_eng(s['I_rms'],'A')} |")
        lines += ['', *['- '+w for w in op['warnings']], '',
                  '公式来源：[TI SLUA535A](https://www.ti.com/lit/an/slua535a/slua535a.pdf)、'
                  '[TI SLUP262](https://e2e.ti.com/cfs-file/__key/communityserver-discussions-components-files/234/slup262.pdf)。', '']
    return '\n'.join(lines)


def prepare_design_report(parameters, cancelled, progress=None):
    from design_engine.service import prepare_endpoint_bundle
    options = {'progress': progress} if progress else {}
    return prepare_endpoint_bundle(parameters, cancelled=cancelled,
                                   include_efficiency=parameters['topology'] != 'LLC', **options)


def write_design_report(path, bundle, title, *, compensation_state=None, mos_real_time=False,
                        tolerance_result=None, progress=None):
    if tolerance_result is not None:
        bundle=dict(bundle,tolerance_result=tolerance_result)
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == '.md':
        from base64 import b64decode
        from urllib.parse import quote
        from report_architecture import report_cases, acceptance_snapshot, acceptance_columns, missing_evidence_note
        from report_acceptance_tables import summary_tables, next_action, SUMMARY_HEADERS, PENDING_HEADERS, display
        from transformer_report_image import transformer_report_image

        sections = ['# ' + title]
        snapshot = acceptance_snapshot(bundle['base_spec'], bundle)
        labels, _ = acceptance_columns(snapshot, bundle)
        line, violations, gaps = summary_tables(snapshot, labels)
        sections.extend(['', '## 工程验收', '', f"**{snapshot['summary']['label']}**　{line}"])
        for note in (next_action(violations, gaps), missing_evidence_note(snapshot)):
            if note:
                sections.extend(['', note])
        for headers, rows in ((SUMMARY_HEADERS, [row for _, row in violations]), (PENDING_HEADERS, gaps)):
            if rows:
                sections.extend(['', '| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join(['---']*len(headers)) + ' |'])
                for row in rows:
                    fields = (display(v).replace('|', r'\|').replace('\n', ' ') for v in row)
                    sections.append('| ' + ' | '.join(fields) + ' |')
        if picture := transformer_report_image(bundle):
            sections.append('\n## 变压器 3D 结构\n')
            if picture['image_png']:
                image = path.with_name(path.stem + '_变压器3D.png')
                image.write_bytes(b64decode(picture['image_png']))
                sections.extend([f"![变压器 3D 结构]({quote(image.name)})", '\n' + picture['caption']])
            sections.extend('\n' + note for note in picture.get('notes', []))
        failed = []
        cases = report_cases(bundle)
        for case in cases:
            label = '固定输入' if len(cases) == 1 else case['id']
            sections.append(f"\n## {label} {case['voltage']:.6g} V\n")
            if case.get('error'):
                failed.append(label)
                sections.append('计算未成功：' + str(case['error']))
            else:
                design = case['result']
                sections.append(build_markdown_report(case['p'], design['op'], design['wf'], design))
        if progress:
            progress('写入 Markdown 摘要。')
        path.write_text('\n'.join(sections), encoding='utf-8-sig', newline='\n')
        return dict(path=str(path), format_name='Markdown', incomplete=bool(failed), failed_cases=failed)

    if suffix == '.xlsx':
        from report_xlsx import export_input_range_xlsx as write
        format_name = 'Excel'
    elif suffix in ('.html', '.htm'):
        from report_html import export_input_range_html as write
        format_name = 'HTML'
    else:
        from input_range_report import export_input_range_docx as write
        format_name = 'Word'
    if progress:
        progress(f'生成 {format_name} 图表和版面。')
    options = {'tolerance_result': tolerance_result} if tolerance_result is not None else {}
    if progress:
        options['progress'] = progress
    result = write(str(path), bundle, compensation_state=compensation_state, mos_real_time=mos_real_time, **options)
    return dict(result, format_name=format_name)


def run_design_report(request, events, stop):
    """Spawned from the optional presentation path. It never imports the Tk app."""
    from runtime_resources import configure_numeric_threads
    configure_numeric_threads()
    import matplotlib
    matplotlib.use('Agg')
    from calculation_scheduler import CalculationCancelled
    from report_demo_data import design_readout

    def post(stage, message, **details):
        events.put(('progress', dict(stage=stage, message=message, **details)))

    try:
        post('calculation', '冻结当前规格，求解输入端点、器件应力和环路。')
        bundle = prepare_design_report(request['parameters'], stop.is_set,
            progress=lambda done, total, label: post('calculation', f'{label} 工况已取得计算记录。', count=(done, total)))
        metrics, trace = design_readout(bundle)
        failed = sum(bool(case.get('error')) for case in bundle['cases'])
        state = 'complete' if failed == 0 else 'partial' if metrics else 'failed'
        post('calculation', '已完成端点计算。' if failed == 0 else f'{failed} 个输入工况未取得有效结果。',
             state=state, metrics=metrics, trace=trace)
        bundle.update(power_supply_name=request['name'], engineering_acceptance_evidence=request['evidence'])
        bundle['base_spec']['external_limits'] = request['parameters']['external_limits']
        target = Path(request['path'])
        if stop.is_set():
            raise CalculationCancelled()
        with TemporaryDirectory(prefix='.power-design-report-', dir=target.parent) as directory:
            pending = Path(directory) / target.name
            result = write_design_report(pending, bundle, request['title'],
                compensation_state=request['compensation_state'], mos_real_time=request['mos_real_time'],
                tolerance_result=request['tolerance_result'], progress=lambda note: post('report', note))
            if stop.is_set():
                raise CalculationCancelled()
            post('report', '版面已完成，正在保存报告文件。')
            for companion in pending.parent.iterdir():
                if companion != pending:
                    os.replace(companion, target.with_name(companion.name))
            os.replace(pending, target)
        post('report', '报告文件已保存。', state='complete')
        events.put(('done', dict(result, path=str(target))))
    except CalculationCancelled:
        events.put(('cancelled', '已取消本次设计报告。'))
    except Exception as error:
        events.put(('error', str(error) or type(error).__name__))


