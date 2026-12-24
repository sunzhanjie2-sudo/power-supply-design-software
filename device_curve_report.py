"""Provenance table rendered by both Word and the module-per-sheet XLSX path."""
from device_curve_sources import TRANSFER, CHARGE, LABELS, source_rows


LUT_HEADERS=('位号与特性','型号与依据','使用工况','结果')


def lut_rows(res):
    for item in res.get('device_lut_usage',[]):
        label='单工况曲线' if item.get('mode')=='curve' else '多维表'
        yield (item['ref']+' · '+item['property']+'\n'+label,
               f"{item['model']}\n{item['source']} · {item['version']} · {item['points']} 点",
               f"{item['temperature_C']:g} °C\n{item['condition']}",
               f"{item['value_label']}\n{item['value']:.5g} {item['unit']}")


def add_lut_report(doc,res):
    from docx_layout import paragraph, table
    if res.get('device_lut_usage'):
        paragraph(doc,'实际使用的器件特性')
        table(doc,list(LUT_HEADERS),list(lut_rows(res)),[1.5,2.,2.,1.6])
        paragraph(doc,'按设定温度查表。半导体表用于损耗或关断点参考，周期求解保留原电气参数。电容与外购电感按工作点和开关基频折算。原厂直流提取与独立开关验证分别记录。',True)


def add_device_source_report(doc, p, res):
    from docx_layout import paragraph, table
    gate = res['semi']['switch']['gate']
    diode_models = {model['ref']: model for model in res.get('diode_models', [])}
    rows = []
    for row in source_rows(p):
        target = row['target']
        if target == TRANSFER:
            source = 'curve' if gate['mode']=='curve' else 'legacy' if gate['mode']=='current' else 'fixed'
        elif target == CHARGE:
            source = 'curve' if gate.get('charge_mode')=='curve' else 'fixed'
        else:
            source = {'vf_if_curve':'curve','lut_vf':'lut'}.get(diode_models.get(target, {}).get('model'),'fixed')
        curve = row['curve']
        if source == 'lut':
            single=p.get('device_luts',{}).get(target+':vf',{}).get('preset')=='curve'
            row['axes']='25 °C · If / A → Vf / V' if single else 'Tj / °C、If / A → Vf / V'
            if single:
                source='curve'
            detail=diode_models[target]['curve_name']
        elif source == 'curve':
            points = curve.get('points') or [pt for trace in curve.get('traces', []) for pt in trace['points']]
            detail = curve.get('name', '未命名') + f' · {len(points)} 点'
        elif curve:
            detail = '已存曲线但未启用：' + curve.get('name', '未命名')
        else:
            detail = '使用对应手动参数'
        rows.append((row['ref']+' · '+row['role'], row['axes'], LABELS[source], detail))
    doc.add_heading('3.0 器件计算方式与数据来源', 2)
    add_lut_report(doc,res)
    paragraph(doc, '下表按本工况实际采用的模型记录来源，不能把已保存但停用的曲线当作计算依据。混合来源时，每个器件/曲线分别列出；导入曲线不会自动使其余器件变成精细模型。')
    table(doc, ['器件与计算项', '曲线坐标（基本单位）', '实际来源', '使用或保留的数据'], rows, [1.8, 1.7, 1.0, 2.6])
    paragraph(doc, '精细计算仅指相应器件损耗采用曲线查值。MOS 平台仍是静态/脉冲栅压近似；四事件可复用同一参考栅电荷曲线。二极管曲线仅用于损耗后处理，换流/环路仍用固定 Vf 近似。整理量、端点外推及其他模型限制见各器件的计算说明。', True)
