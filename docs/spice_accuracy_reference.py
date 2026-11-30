"""Editable reference chapter for the r18 non-loop SPICE comparisons."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from docx import Document
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from docx_layout import equation, figure, table
from docs.calculation_reference_layout import add_symbols, finish_book
import word_math as wm


TITLE = '23  非环路计算与 LTspice 对照'
FIGURE_TITLE = '图 23-1　主整流管开通反压对照'
ALIASES = {
    'Xcalc':'X_calc', 'Xsim':'X_sim', 'epsX':'ε_X', 'xbar':'x_avg', 'ybar':'y_avg',
    'Vrb':'V_R,0', 'Vval':'V_val', 'Vrg':'V_R,g', 'Vdrv':'V_drv', 'VGP':'V_GP',
    'Vfirst':'V_first', 'VJnom':'V_J', 'vcSn':'v_C,sn',
    'Lloc':'L_loc', 'Lppcb':'L_PCB,p', 'Lspcb':'L_PCB,s', 'Cpar':'C_par', 'Cjzero':'C_j0',
    'Rsn':'R_sn', 'Csn':'C_sn', 'isn':'i_sn', 'dVpk':'ΔV_pk', 'Qdep':'Q_dep',
    'Istat':'I_dc', 'TTdiff':'T_T', 'ipair':'i_pair', 'Vcap':'V_cap',
    'Vbus':'V_bus', 'Rload':'R_load', 'VDf':'V_F', 'RDo':'r_D', 'RQ':'R_Q',
    'RLR':'R_L', 'Iind':'i_L', 'iinj':'i_inj', 'Ck':'C_k', 'rk':'r_k', 'uk':'u_k',
    'Vblk':'V_block', 'iRS':'i_RS', 'mCS':'m_CS', 'tage':'t_age', 'VLIM':'V_lim',
    'Gk':'G_k', 'fref':'f_ref', 'Vset':'V_set', 'Ton':'T_on', 'tsnap':'t_s',
    'CLesl':'L_ESL,k', 'Rsrc':'R_src', 'isrc':'i_src', 'vo':'v_o',
    'vsens':'v_s', 'vfilt':'v_f', 'Rfilt':'R_f', 'Cfilt':'C_f', 'ibdy':'i_b', 'Cgate':'C_g',
    'xnext':'x_k+1', 'xnow':'x_k', 'xprev':'x_k−1', 'Vp':'v_p', 'Vcr':'v_Cr',
    'Ir':'i_r', 'Im':'i_m', 'Ie':'i_e', 'Llcr':'L_r', 'Clcr':'C_r', 'Llcm':'L_m',
    'Cjref':'C′_j', 'Rpair':'R_pair', 'Irect':'i_rect', 'Vth':'V_th',
    'ijc':'i_RC',
    **{name: name for name in (
        'x_k', 'y_k', 't_k', 'V_r', 'L_p', 'L_s', 'M_ps', 'v_b', 'R_G', 'C_gd',
        'i_D', 'v_j', 'V_CS', 'i_load', 'v_GS', 'v_DS', 'C_oss', 'V_out', 'v_drv', 'R_eq',
    )},
}


def accuracy_figure(source):
    """Reuse the comparison chart supplied in the source document."""
    for shape in source.inline_shapes:
        if shape._inline.docPr.get('descr') == FIGURE_TITLE:
            relation = shape._inline.xpath('.//a:blip')[0].get(qn('r:embed'))
            return source.part.related_parts[relation].blob
    return None


def insert_spice_accuracy_reference(doc, chart=None):
    """Insert the chapter before Appendix A, in the order used by the book."""
    paragraphs = doc.paragraphs
    appendix = next(p._p for p in paragraphs if p.style.name == 'Heading 1' and p.text.startswith('附录 A'))
    previous = next((p._p for p in paragraphs if p.style.name == 'Heading 1' and p.text == TITLE), None)
    if previous is not None:
        current = previous
        while current is not appendix:
            following = current.getnext()
            doc.element.body.remove(current)
            current = following
    original = set(doc.element.body)
    aliases, names = wm.ALIASES.copy(), wm.NAMES
    try:
        wm.ALIASES.update(ALIASES)
        wm.NAMES = sorted(wm.ALIASES, key=len, reverse=True)
        _write_chapter(doc, chart)
    finally:
        wm.ALIASES.clear()
        wm.ALIASES.update(aliases)
        wm.NAMES = names
    for block in list(doc.element.body):
        if block not in original and block.tag != qn('w:sectPr'):
            appendix.addprevious(block)


def _write_chapter(doc, chart):
    def p(text):
        return doc.add_paragraph(text)

    def h(text):
        return doc.add_heading(text, 2)

    def eq(text):
        return equation(doc, text)

    def symbols(*terms):
        add_symbols(doc, *terms)

    def tab(chapter_index, title, headers, rows, widths, *, math_columns=()):
        caption = doc.add_paragraph(f'表 23-{chapter_index}　{title}', 'Caption')
        caption.paragraph_format.keep_with_next = True
        table(doc, headers, rows, widths, math_columns=math_columns)

    doc.add_heading(TITLE, 1)
    h('23.1  哪些计算因精度复核而改变')
    lead = p('±5% 是报告的比对门限。有些结果变得更接近，是因为计算把原来省略的电路状态补齐了。另一些差异来自测量口径，须先确定双方用同一节点、同一事件和同一时窗。')
    lead.runs[0].bold = True
    p('第 2 至 7 章的设计模型用于规格初选和工作点分析。报告在具备支持条件的工况上另做开关时域复算，再读出与 LTspice 一致的指标。原厂器件专项独立计算在本章单独注明。')
    eq('epsX = 100% · (Xsim−Xcalc)/|Xcalc|')
    symbols(('Xcalc、Xsim', '同一物理量的独立计算值与 LTspice 值，须采用相同单位', ''),
            ('epsX', '以计算值绝对值为分母的有符号偏差', '%'))
    p('例如出现 +3%，表示仿真读数高于计算值。两边都是零时记为「两侧均为零」。如果计算为零而仿真有非零值，保留绝对差，并等待该量的绝对误差限值。缺时间窗、工作点未稳定或参考方向不同的结果记为待补。')
    equation(doc, 'r=', numerator='Σ_k((x_k−xbar)(y_k−ybar))',
             denominator='√((Σ_k(x_k−xbar)²)·(Σ_k(y_k−ybar)²))')
    symbols(('x_k、y_k', '配对时间样点上的计算与仿真读数，单位随通道', ''),
            ('xbar、ybar', '各自配对样点的均值', ''), ('r', '去均值后的相关系数', '1'))
    p('标量以 |ε| ≤ 5% 判为一致，趋势以 r ≥ 0.95 判为一致。启动和阶跃使用同一绝对时间轴，稳态周期和局部换流按规定的门极事件建立时间零点。相关系数只在公共时窗计算。常量波形的方差为零，此时保留标量核对。幅值、RMS 和峰峰值仍单独判差。')
    tab(1, '改动和验证落在哪一层', ['对象', '计算路径', '仿真与测量口径'], [
        ('QR 反激', '首峰采用初始谷底、漏感和非线性结电容，另有原厂完整周期专项计算', '启动、额定首峰和全窗极值分开'),
        ('定频与正激', 'Buck、Boost 和正激按开关状态积分，加入支路电荷、采样和器件边沿', '实际负载斜坡、同节点和同窗口'),
        ('COT Buck、LLC', '按连续开关事件或结电容换流状态求解', '窗口峰值、采样时钟和门极基准明确'),
    ], [1.28, 3.1, 2.54])

    h('23.2  QR 反激的快速反压计算')
    p('D_O1 的反压等于阴极电位减阳极电位。若仿真节点命名为 cap1 和 rect1，则用 cap1 减 rect1。稳态主开关在退磁后的谷底开通，先求阻断平台和开通前反压。')
    eq('Vrb = Vcap + Vbus/n')
    eq('Vval = max(Vbus−V_r,0)')
    eq('Vrg = max(Vrb−Vval/n,0)')
    symbols(('Vrb、Vrg', '计算阻断平台、开通前的初始反压', 'V'),
            ('Vval、V_r', '原边开通谷值估算、原边反射电压', 'V'),
            ('Vcap、Vbus', '副边防反前电容电压、原边防反后母线电压', 'V'),
            ('n', '原边匝数除以所算副边匝数', '1'))
    p('原边受开关电压驱动时，将其电流变化率从两绕组耦合方程消去。其他副边按退磁后的反偏开路处理。原边布线电感进分母，副边布线电感直接加到端口。随后对漏感和结电容积分。以下式子对应已完成退磁、初始换流电流为零的电容性场景。')
    eq('Lloc = L_s−M_ps²/(L_p+Lppcb)+Lspcb')
    eq('Lloc·(di/dt)=v_b−v−R·i')
    eq('(C_j(v)+Cpar)·(dv/dt)=i−isn')
    symbols(('L_p、L_s、M_ps', '原副边自感和互感', 'H'), ('Lppcb、Lspcb、Lloc', '原副边布线电感和局部换流电感', 'H'),
            ('i、v、v_b', '向结电容充电的电流、二极管反压、时变阻断源', 'A、V、V'),
            ('R', '绕组、布线和器件串联阻尼', 'Ω'), ('C_j、Cpar', '微分结电容和端间线性并联电容', 'F'),
            ('isn', '串联 RC 吸收的支路电流。未装时取零', 'A'))
    eq('C_j(v)=Cjzero·(1+v/VJnom)^(−m)')
    eq('isn=(v−vcSn)/Rsn')
    eq('Csn·(dvcSn/dt)=isn')
    symbols(('Cjzero、VJnom、m', '零偏结电容、结势参数、结电容指数', 'F、V、1'),
            ('vcSn、Rsn、Csn', '串联 RC 吸收的电容电压、电阻和电容。仅在装有 RC 时使用', 'V、Ω、F'))
    p('令初始反压为 V_R,g、换流电流为零。阻断源从初始反压逐步升到阻断平台。支持的原厂 MOS 路径先计算门极充至配置的米勒平台，再将 Cgd 沿漏源电压下降过程积分，得到阻断源建立的时间。手动填写的边沿时间优先。导通命令后首次出现由升转降的结电压处，即净充电电流由正经零转负，读取首峰。')
    eq('Δt(v)= (R_G/(Vdrv−VGP))·∫_v^Vval(C_gd(x)dx)')
    symbols(('Δt、v', '米勒段从谷值降到当前漏源电压所需的时间、该漏源电压', 's、V'),
            ('R_G、Vdrv、VGP', '含内栅阻的总驱动电阻、门极驱动电压、米勒平台电压', 'Ω、V、V'),
            ('C_gd、x', '原厂器件微分栅漏电容、积分用漏源电压', 'F、V'))
    p('取一组便于复算的参数。原副边匝比为 2，母线防反后的电压为 250 V，主路防反前电容电压为 60 V，整流管正向压降为 1 V。反射电压为 2×(60+1)=122 V。')
    p('按本节前三式依次得到阻断平台 60+250/2=185 V、开通谷值 250−122=128 V 和初始反压 185−128/2=121 V。将初始反压和零换流电流代入状态方程，用工程的漏感、阻尼、结电容和开通边沿求首峰。')
    eq('dVpk=Vfirst−Vrb')
    symbols(('dVpk、Vfirst', '首峰超出本侧阻断平台的增量和开通首峰', 'V、V'))
    tab(2, '主整流管反压的对照项目', ['指标', '读取位置与条件', '用途'], [
        ('阻断平台', '同一开关周期的导通后段稳定窗', '阻断基准'),
        ('开通首峰', '配对门极开通后首次反压峰值', '换流峰值'),
        ('首峰超出平台', '本侧首峰减本侧阻断平台', '分离尖峰增量'),
    ], [1.56, 3.23, 1.62])
    p('计算和仿真各自读取这三项。把首峰和超出平台量分别代入式（23-1），可看出绝对峰值与尖峰增量的偏差。')

    h('23.3  QR 反激的整周期专项复算')
    p('专项复算从同一套工程输入构造电路状态，LTspice 数据在求解结束后进入对照。状态包括耦合绕组电流、RCD 储能、各颗输出电容电压、整流管结电荷和原厂 Q1 的栅漏源电荷。Q1 保留非线性沟道、JFET 和封装支路。')
    eq('L_ij=k_ij·√(L_ii·L_jj)')
    eq('L·(di/dt)=v−R·i')
    eq('i_D=Istat(v_j)+d(Qdep(v_j)+TTdiff·Istat(v_j))/dt')
    symbols(('L_ij、L_ii、L_jj、k_ij', '互感、两个绕组自感、两两耦合系数', 'H、H、H、1'),
            ('L、R、i、v', '电感矩阵、绕组串联电阻矩阵、带参考方向的电流与电压向量', 'H、Ω、A、V'),
            ('i_D、v_j、Istat', '整流管阳极到阴极端子电流、内结压、原厂模型导通项', 'A、V、A'),
            ('Qdep、TTdiff', '耗尽层电荷、原厂卡传输时间', 'C、s'))
    p('从初态随电路和控制事件积分，检查连续两段周期序列的状态是否重合、辅助电容净储荷是否接近零，以及门极时刻是否重复。稳态对照从双方各自门极命令 50% 上升沿起算。反压阻断中心用共同导通段 75% 至 90% 的时均值，仍保留该窗内振铃。')
    tab(3, '启动首脉冲与额定开通的测量条件', ['事件', '时间基准', '开通前记录'], [
        ('无预充首次开通', '首次门极命令的 50% 上升沿', '母线、漏极和输出电容电压'),
        ('额定稳态开通', '完成退磁后的门极命令 50% 上升沿', '谷底电压和反压平台'),
    ], [1.47, 2.45, 2.49])
    p('无 ZCD 首脉冲由启动定时器触发。核对时保存两侧的初始状态和同一窗口内的主整流管反压。第 23.2 节的额定谷底近似适用于完成退磁的稳态开通。')
    if chart:
        figure(doc, chart, FIGURE_TITLE, width=6.18)

    h('23.4  定频 Buck 和 Boost 的开关状态方程')
    p('Buck 的电感电流按开关节点流向输出为正。Boost 的电感电流按输入母线流向开关节点为正。以下为定值 C/ESR 和通用固定压降模型的导通段方程，适用于同一硬件的稳态周期和开关时域计算。')
    tab(4, '开通和续流时的电感电压及输出注入', ['拓扑', 'Q1 开通的电感电压', '整流管续流的电感电压', '电容端注入'], [
        ('Buck', 'Vbus−vo−(RLR+RQ+R_s)Iind', '−vo−VDf−(RLR+RDo)Iind', '开通、续流均为电感电流'),
        ('Boost', 'Vbus−(RLR+RQ+R_s)Iind', 'Vbus−vo−VDf−(RLR+RDo)Iind', '开通为零，续流为电感电流'),
    ], [0.73, 2.2, 2.2, 1.78], math_columns=(1, 2))
    eq('L·(dIind/dt)=v_L')
    eq('iinj=(vo−Vblk)/Rload+Σ_k(i_k)')
    eq('Ck·(duk/dt)=(vo−uk)/rk')
    symbols(('v_L、Vbus、vo、Vblk', '按参考方向的电感电压、输入母线电压、电容节点电压和输出防反压降', 'V'),
            ('RLR、RQ、R_s、RDo、Rload', '电感 DCR、开关、采样、二极管等效导通电阻和负载', 'Ω'),
            ('VDf、iinj、Iind', '整流固定压降、向输出端注入的电流、电感电流', 'V、A、A'),
            ('Ck、rk、uk、i_k', '第 k 颗电容值、ESR、储能电压和流入电流', 'F、Ω、V、A'))
    p('Rload 由需求端口的额定电压平方除以额定功率。无 ESL 的有限边沿对比要求已启用的电容 ESR 为正。被动周期模型可合并同端的零 ESR 电容，公共节点电压成为此组状态，其余有限 ESR 电容各自保留状态。续流到零时，快速模型切换到零电流段。有限边沿 Boost 在电流过零后还保留开关网络的实际 LC 断续振铃。')
    p('周期计算求使端态回到起点且输出均值达到设定值的一组状态。以 24 W Boost 为例，24 V 额定负载为 24 Ω。9 V 时理想占空比 0.625，代入 47 µH、46.9 mΩ DCR 和整流、采样支路后，独立周期解为 0.6494，电感电流峰值约 4.039 A。')

    h('23.5  Boost 的启动限流 阶跃与电容 ESL')
    p('固定母线下，Boost 在使能前已有输入经 L 和整流二极管向输出供电的路径。9 V 输入的 24 W 示例，未开通的初始端口约为 (9−0.73)×24/(24+0.0469+0.001)，得 8.254 V。初值已高于 2.4 V，10% 上升时刻不适用。')
    eq('V_CS=R_s·iRS')
    eq('VLIM=V_CS+mCS·tage')
    symbols(('V_CS、VLIM', '栅极低侧采样电阻电压、加斜坡后的限流比较器输入', 'V'),
            ('iRS、R_s', '从 MOS 源极向地的串联采样支路电流及电阻', 'A、Ω'),
            ('mCS、tage', '折算为电压的斜坡补偿斜率、本周期经过时间', 'V/s、s'))
    p('只在消隐结束且开通命令超过半幅时统计限流输入，超过或等于 0.5 V 的样点每周期只计一次。示例消隐 65 ns。9 V 的有效限流输入正峰为计算 0.500155 V、LTspice 0.500172 V，两侧均有 46 个周期触及阈值。18 V 两侧均为 0 个。')
    eq('i_load(t)=λ(t)·vo(t)/Rload')
    symbols(('λ、Rload', '并联负载的导纳比例和额定电阻。该算例的输出防反旁路仅 1 µΩ', '1、Ω'))
    p('阶跃用 1 µs 将导纳比例在 0.1 与 0.9 间切换。从各自阶跃前均值量压降或过冲。入带以设定端口的 ±2% 为判断带，入带后须持续且窗口至少保留 8 个周期。9 V 上跳压降计算 0.641395 V、仿真 0.641426 V。18 V 两方向全程在带内，恢复时刻为 0 ms。观察窗结束仍未入带则留空。')
    eq('CLesl·(di_k/dt)=vo−uk−rk·i_k')
    eq('Ck·(duk/dt)=i_k')
    eq('Cpar·(dvo/dt)=Irect−Σ_k(i_k)−vo/Rload')
    symbols(('CLesl', '第 k 颗电容的串联寄生电感', 'H'),
            ('Cpar、Irect', '共节点数值求解并联电容、整流支路注入电流', 'F、A'))
    p('含 ESL 的专用周期模型显式保留这条高频并联电容。合计取带 ESL 各颗物理电容之和的 10⁻⁶，230 µF 的算例对应 230 pF。零 ESL 且 ESR 有限的支路用代数电流。逐颗电流计入分配到该颗的并联电流。全带宽峰峰值会包含很窄的开关尖峰，应和低频纹波分列。')

    h('23.6  有源钳位正激的源极采样和时域积分')
    p('早期计算用沟道电流乘采样电阻近似 CS。r18 的独立启动和端口复算给主 MOS 增加源极、栅极及采样滤波状态。CS 电阻上的电流同时受栅源电容、漏源电容、体二极管和沟道影响。以源极节点列电流平衡。')
    eq('vsens/R_s+(vsens−vfilt)/Rfilt = g(v_GS)·v_DS + C_oss·(dv_DS/dt) + Cgate·(dv_GS/dt) + ijc − ibdy')
    eq('Rfilt·Cfilt·(dvfilt/dt)=vsens−vfilt')
    symbols(('vsens、vfilt', '电阻采样节点和一阶滤波后的电压', 'V'),
            ('R_s、Rfilt、Cfilt', '采样电阻、滤波串联电阻、滤波电容', 'Ω、Ω、F'),
            ('v_GS、v_DS、g', '栅源电压、漏源电压及通用开关的连续导纳', 'V、V、S'),
            ('C_oss、Cgate', '等效漏源电容和栅源电容', 'F、F'),
            ('ijc、ibdy', '漏极到源极为正的结电容串联 RC 电流、源极到漏极为正的体二极管导通电流', 'A、A'))
    p('例如仿真卡 Rf 为 1 Ω、CS 时间常数为 15 ns 时，Cf 由时间常数除以 Rf 得 15 nF。主 MOS 用实际栅源电压决定导纳。控制器使用滤波后的 CS，并保留最小导通时间、消隐和延时。')
    eq('dx/dt ≈ (3xnext−4xnow+xprev)/(2h)')
    symbols(('xnext、xnow、xprev', '本次隐式积分的新状态、当前状态、上一状态，单位随状态', ''),
            ('h', '时间步长。250 kHz 算例的 1024 点／周期对应约 3.906 ns', 's'))
    p('以这一二阶后向差分同时更新耦合绕组、钳位电容、各路输出电感及独立 C/ESR 支路。开关导通与截止由节点状态判断。启动按绝对时间核对。额定器件的共同观察窗从预定截止时刻减 200 个开关周期开始，到截止时刻减 10 个开关周期结束。')
    p('33 W 三路示例使用 20 V 和 30 V 两端的 35 ms 记录。26 项启动标量最大偏差 3.92%，28 项额定端电压和防反支路数值最大偏差 0.352%。30 V 的 OUT3 防反管正向电流时域相关系数为 0.909，仍低于 0.95。')

    h('23.7  多相 COT 的连续计时与输出动态')
    p('兼容频率 PI 模式中，共享相位计数决定轮到哪一相开启，各相各自按设定导通时长关断。这样开关事件由时钟和导通条件确定。验证中的 LTspice 连续计时使每相关断时刻不再跟着原网表步长跳变。')
    eq('dθ/dt=f')
    eq('θ(t_k)=k/N')
    eq('Ton=Vset/(Vbus·fref)')
    symbols(('θ、f', '共享的累计周期数和实际频率', '1、Hz'),
            ('t_k、k、N', '第 k 次触发时间、事件序号和活动相数', 's、1、1'),
            ('Ton、Vset、fref、Vbus', '自适应导通时长、输出目标、参考频率、母线电压。固定导通时间模式直接用配置值', 's、V、Hz、V'))
    p('以 4 相、10 V 母线、1.2 V 输出及 400 kHz 参考频率计算，Ton 为 300 ns。电路的年龄计时取 1 mA 充 1 nF，即每微秒增加 1 V，因此关断阈值为 0.300 V。')
    eq('vo = (Σ_j(i_j)+Σ_k(Gk·uk))/(Σ_k(Gk)+λ/Rload)')
    symbols(('i_j、vo', '各相从开关节点注入输出的电感电流和公共输出节点电压', 'A、V'),
            ('Gk、uk', '电容 ESR 的倒数及该电容储能电压', 'S、V'), ('λ、Rload', '负载导纳比例和额定电阻', '1、Ω'))
    p('在每次开启、关断及负载变化时更新分段电路。增强总电流反馈另保留输入源阻抗、逐相电气参数、采样滤波和死区换流。兼容 PI 的 10 V 额定稳态纹波为计算 2.702 mV、LTspice 2.608 mV，偏差 −3.49%。增强模式在 10 V 的 10%→90% 跌落为计算 98.239 mV、仿真 98.384 mV。两者接近，这次跌落仍超过示例的 60 mV 设计要求。当前证据覆盖四相样例。')

    h('23.8  LLC 整流结电容和满载周期解')
    p('LLC 旧周期模型在副边无整流导通时采用较简化的边界。精细额定稳态对照补上全波桥四颗相同二极管的固定结电容。交流口看到两条串联支路并联，等效电容为一颗 Cj，向原边折算为 Cj/n²。')
    eq('Cjref=C_j/n²')
    eq('Ie=Ir−Im')
    eq('Cjref·(dVp/dt)=Ie')
    eq('Vth=n·(V_out+Vblk+2VDf)')
    symbols(('C_j、Cjref、n', '每颗二极管结电容、原边折算电容、原副边匝比', 'F、F、1'),
            ('Ir、Im、Ie', '谐振电流、励磁电流、进入整流折算支路的差电流', 'A'),
            ('Vp、Vth', '变压器原边电压、原边折算的整流导通阈值幅值', 'V'),
            ('V_out、Vblk、VDf', '负载端口电压、后置防反压降、每颗桥臂二极管正向压降', 'V'))
    p('整流截止时由差电流给结电容充放电。原边电压到达正或负阈值后，整流支路进入导通约束，按折算方向把电流注入输出、计算每颗电容的交流 RMS。用半周期极性翻转及输出电容状态回归核对周期，在额定输出和频率约束下求解。')
    eq('Llcr·(dIr/dt)=v_drv−R_eq·Ir−Vcr−Vp')
    eq('Clcr·(dVcr/dt)=Ir')
    eq('Llcm·(dIm/dt)=Vp')
    symbols(('Llcr、Clcr、Llcm', '谐振电感、谐振电容、励磁电感', 'H、F、H'),
            ('v_drv、R_eq、Vcr', '原边桥臂驱动电压、原边串联等效电阻、谐振电容电压', 'V、Ω、V'))
    p('半桥 HHC 算例 48 V／300 W，匝比 4，每颗结电容 70 pF，原边折算 4.375 pF。正向整流阈值幅值为 4×(48+2×0.405)=195.24 V。420 V 满载时，每颗输出电解的纹波 RMS 为计算 0.874720 A、LTspice 0.875359 A。半桥 HHC 与全桥变频电压控制的 360／420 V 满载共 112 项可比数值，最大偏差 1.995%。')
    p('验证范围以同工况证据为准。LLC 上述数据对应额定稳态，启动与阶跃独立对照待补。Boost 短路激励已有 LTspice 记录，同工况独立复算待补。')
    p('源码复算入口　误差统计见 spice_accuracy.py，启动和阶跃读数见 spice_black_box.py。局部 QR 应力见 switching_stress.py。定频通用、有限边沿及 ESL 依序见 nonisolated.py、niso_load_transient.py、boost_esl.py。正激见 acf_startup.py。COT 见 cot_switching_boundary.py 和 cot_current_feedback_transient.py。LLC 额定对照见 llc_spice_comparison.py。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    book = Document(args.source)
    insert_spice_accuracy_reference(book, accuracy_figure(book))
    finish_book(book)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    book.save(args.output)
