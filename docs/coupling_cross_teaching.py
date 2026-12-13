"""Insert the coupling-to-voltage lesson in the two styled books, preserving their other chapters."""
from docx.oxml.ns import qn

from docs.calculation_reference_layout import _number_formula
from docs.apply_book_style_to_help import _format_table
from docs.examples.coupling_cross_data import group_span, light_load_group, print_variants, read_example
from docx_layout import figure, table
from word_math import element, name, run, script

FIRST_TITLE = '从线圈磁链到指定端口的漏感'
EXAMPLE_TITLE = '只改一对互感的三路反激算例'
IMAGE_PREFIX = 'CouplingCrossLesson-'
TI_SOURCE = 'https://www.ti.com/lit/an/snva562/snva562.pdf'


def insert_lesson(doc, kind):
    """Run after styling so existing equation numbers, table formatting and figures stay intact."""
    from docs.examples.plot_coupling_cross import port_view, pulse_view, render
    chap, first = {'reference': (16,5), 'tutorial': (5,6)}[kind]
    body = doc.element.body
    begin = next(p for p in doc.paragraphs if p.style.name == 'Heading 2' and p.text.startswith(f'{chap}.1 '))
    end = next(p for p in doc.paragraphs if p.style.name == 'Heading 1' and p.text.startswith(f'{chap+1}  '))
    old = next((p for p in doc.paragraphs if p.style.name == 'Heading 2' and p.text == f'{chap}.{first}  {FIRST_TITLE}'), None)
    if old is not None:
        # Keep any chapters or sections subsequently authored after the lesson.
        owned_and_following = list(body)[body.index(old._p):body.index(end._p)]
        last = next((n for n in owned_and_following if n.tag == qn('w:p') and
                     ''.join(t.text or '' for t in n.iter(qn('w:t'))) == TI_SOURCE), None)
        if last is None:
            raise ValueError('现有绕组耦合章节缺少来源尾段，请检查章节边界。')
        anchor = last.getnext()
        for block in owned_and_following[:owned_and_following.index(last)+1]:
            body.remove(block)
    else:
        anchor = end._p
    within = list(body)[body.index(begin._p):body.index(anchor)]
    eq_number = sum(bool(n.xpath('./m:oMath')) and not n.xpath('./w:pPr/w:pStyle[@w:val="FormulaSymbols"]') for n in within)
    table_number = sum(n.tag == qn('w:tbl') for n in within)
    fig_number = sum(len(n.xpath('.//wp:inline')) for n in within)
    new_start = len(body)-1  # new paragraphs are inserted immediately before sectPr
    section = doc.sections[0]
    width = section.page_width - section.left_margin - section.right_margin
    def text(words):
        return doc.add_paragraph(words)
    def eq(*pieces):
        nonlocal eq_number
        parts = [item for piece in pieces for item in ([run(piece)] if isinstance(piece,str) else piece)]
        p = doc.add_paragraph()
        p._p.append(element('oMath', *parts))
        eq_number += 1
        _number_formula(p, str(chap), eq_number, width)
        p.paragraph_format.keep_with_next = True
    def frac(a,b):
        return [element('f',element('num',*a),element('den',*b))]
    def fig(draw, size, caption):
        nonlocal fig_number
        fig_number += 1
        figure(doc, render(draw, book, size), f'图 {chap}-{fig_number}　{caption}', width=min(width/914400, 6.35))
        doc.inline_shapes[-1]._inline.docPr.set('name', IMAGE_PREFIX+draw.__name__)
    def sub(number, title):
        h = doc.add_heading(f'{chap}.{first+number}  {title}', 2)
        h.paragraph_format.keep_with_next = True
    book = read_example()
    base = next(v for v in book['variants'] if v['k12'] == book['baseline_k'])
    sub(0,FIRST_TITLE)
    text('一台三路输出反激有四个绕组。用 P 表示原边，S1 表示主反馈绕组，S2、S3 表示其余副边。流经某个绕组的电流既在本绕组建立磁链，也会在其余绕组感应电压。只链接一部分绕组的磁通，在这些端口之间留下可测的漏感。')
    eq(name('λ'), '=', name('L'), name('i'), '，　', name('v'), '=', name('R'), name('i'), '+',
       frac([run('d'),*name('λ')],[run('dt')]))
    text('磁链向量 λ 的单位为 Wb·匝，电流 i 用 A，电压 v 用 V。自感与互感组成矩阵 L，单位为 H，绕组直流电阻组成对角矩阵 R，单位为 Ω。电流正向统一取流入同名端，电压从同名端量到异名端。互感的正负随参考方向改变。反接一个绕组时，其所在行、列的各个互感同时变号。')
    eq(name('M_ij'), '=', name('k_ij'), [element('rad',element('radPr',element('degHide',val='1')),element('deg'),
       element('e',*name('L_ii'),*name('L_jj')))])
    text('对角元素 Lᵢᵢ 是其余绕组开路时的自感。对称元素 Mᵢⱼ 表示在其余绕组电流固定时，绕组 j 的电流改变 1 A 给绕组 i 增加的磁链。无量纲 kᵢⱼ 描述该对绕组的耦合。四个绕组有六个独立互感。全部 k 都在允许区间仍须检查矩阵正定，使每个非零电流组合的储能为正。本例在线性、互易的小信号范围内计算。')
    fig(port_view,(7.1,2.45),'四绕组的基准矩阵与短路接法。绿色框标出本例改变的同一对互感。')
    text('从 S2 测量，仅将 S1 短路，P、S3 开路。在理想短接且忽略铜阻的增量模型中，S1 端电压为零，因此 L₁₁ di₁/dt + M₁₂ di₂/dt = 0。把短路电流的斜率代入 S2 的端口电压，得到')
    eq(name('L_sc,2|1'), '=', name('L_22'), '−', frac(script(name('M_12'),sup=[run('2')]),name('L_11')),
       '=',name('L_22'), '(', '1−',script(name('k_12'),sup=[run('2')]),')')
    text('下标 2|1 表示测 S2、短 S1，其余绕组开路。基准 k₁₂ = 0.995，L₂₂ = 5.5556 µH，得到 55.42 nH。若从 P 测、仅短 S2，读数为 79.80 nH。若从 P 测、把三路副边各自短接，完整矩阵消元后得到 53.31 nH。记录漏感时，请同时记下探测端、短接端和开路端。')

    sub(1,'关断换流如何改变副路充电电荷')
    text('MOS 导通期间原边储能。关断后，绕组电压翻转，能够使整流管正向偏置的副边开始给各自电容和负载供电。原副边耦合影响原边钳位与次级接手电流的过程，副边之间的耦合还影响各路如何分流。换流时的压差、绕组电阻、整流管压降和电容已有电压共同决定哪条支路先导通、何时截止。')
    text('在短换流区间，把电压和电感折算到同一侧。若有效驱动压差 Δv 近似恒定，换流电感 Lσ 上的电流斜率满足 |di/dt| ≈ |Δv|/Lσ。要转移同样的 ΔI，所需时间约为 Lσ·|ΔI|/|Δv|。多路电路每次导通的绕组组合可能不同，软件在各段使用完整矩阵求电流，并寻找二极管开通与电流归零的时刻。')
    integral = [element('nary',element('naryPr',element('chr',val='∫'),element('limLoc',val='subSup')),
                        element('sub',run('0')),element('sup',*name('T_s')),element('e',*name('i_D2'),run('(t) dt')))]
    eq(name('Q_D2'),'=',integral, '，　',name('C_2'),' Δ',name('V_C2'),'=',name('Q_D2'),'−',name('Q_load,2'))
    text('以一个开关周期 Tₛ（s）为积分区间。iD2（A）正向取整流管流入输出电容节点，脉冲面积 QD2（C）是供电电荷。Qload,2（C）是同周期流向负载的电荷。净电荷为正时输出电容 C₂（F）充电，为负时放电。峰值和占空时间都影响面积，单看峰值无法判断电压。')
    eq(name('V_port,2'),'=',name('R_2'),frac(name('Q_D2'),name('T_s')))
    text('周期稳态时净电荷为零。恒阻负载 R₂（Ω）下，防反二极管后的平均端口电压 Vport,2（V）等于 R₂ 乘以平均整流电流。此式适用于本例的负载模型。OUT1 反馈取在其防反管前，维持电容端约 30.7 V，端口为 30.0 V。OUT2 由本路电荷平衡确定工作电压。')

    sub(2, EXAMPLE_TITLE)
    text('采用三路定频反激，匝数 P∶S1∶S2∶S3 = 6∶12∶5∶2，开关频率 250 kHz。观察 OUT2，固定输入连接器 20 V（防反后 19.3 V）及其负载 2.730 kΩ。OUT1 的轻、重载设定为 3、30 W，OUT3 为 0.95、9.5 W。OUT2 的 0.05 W 是用参考电压换算电阻时的设定值。三组模型沿用相同自感、匝数、铜阻、整流压降和钳位，只单独改变 k₁₂。')
    fig(pulse_view,(7.1,2.7),'左图在同一负载角点对齐 MOS 关断时刻。右图固定 OUT2 负载，分别切换 OUT1、OUT3。')
    headers = ['副边耦合\nk₁₂','测 S2 短 S1\n漏感 / nH','四角点 OUT2\n最低 / V','四角点 OUT2\n最高 / V','本组纯交叉\n跨度 / %']
    rows = []
    for v in print_variants(book):
        group = light_load_group(v)
        volts = [c['voltages'][1] for c in group]
        rows.append((f"{v['k12']:.3f}",f"{v['short2_by1_nH']:.2f}",f'{min(volts):.3f}',f'{max(volts):.3f}',
                     f"{group_span(group,book['Vref2']):.2f}"))
    cap = doc.add_paragraph(f'表 {chap}-{table_number+1}　仅改变 S1 与 S2 的耦合时，OUT2 的稳态端口电压', 'Caption')
    cap.paragraph_format.keep_with_next = True
    _format_table(table(doc, headers, rows),width)
    example = next(c for c in base['cases'] if c['id'] == 'X004')
    text(f"从左图复算 X004。此时 OUT1 为 30 W，OUT3 为 0.95 W。基准 k₁₂ = 0.995 时脉冲峰值约 0.625 A，"
         f"面积为 {example['charge2_nC']:.3f} nC。除以 4.000 µs 再乘 2.730 kΩ，得到 {example['voltages'][1]:.3f} V。"
         "若冻结基准的占空比、电容电压与起点电流，只改 k₁₂ 至 0.992 并重算一个周期，副路会多收 84.71 nC。新稳态下端口升至 14.819 V，充电与负载取电重新平衡。")
    text('再读右图。沿同一颜色比较四个点，只改变另外两路的负载。整流和防反压降各取 0.7 V，由匝比得到 OUT2 的防反后参考电压 (30 + 1.4) × 5/12 − 1.4 = 11.6833 V。基准组的纯交叉跨度为 (13.5625 − 12.2882) / 11.6833 × 100% = 10.91%。三组各自计算了 20 V、30 V 和三路轻重载组成的全部 16 个角点，本例最大纯交叉跨度都出现在表列工况。基准全部 16 点的电压包络跨度为 15.53%，它还包含输入变化和 OUT2 自身负载变化。')
    if kind == 'tutorial':
        text('在软件里复做时，先在「磁件」核对绕组顺序和同名端，在耦合矩阵里确认 S1–S2，再到「交叉调整率」选 OUT2。固定输入与本路负载，依次选另外两路轻/轻、轻/重、重/轻、重/重。对照本节整流波形与端口电压，完整的逐角点求解见第 16 章。')
    else:
        text('工程复核时，LCR 测试记录频率、激励、串联等效模式及短接夹具补偿。电路对照使用同样的输入与负载，同时采集 OUT2 整流电流和防反后端口电压。改变绕法通常会联动多项互感、铜阻和寄生电容，应按新矩阵重新求解。第 19 章给出基准硬件的完整角点求解。')
    text('本节数值来自线性耦合、恒阻负载与刚性电容端电压的周期稳态计算。换流和轻载充电机理可参阅 Texas Instruments《Improving Cross Regulation of Multiple Output Flyback Converters》SNVA562，图 1–3。')
    text(TI_SOURCE).style = 'Reference Note'
    for block in list(body)[new_start:-1]:
        anchor.addprevious(block)
