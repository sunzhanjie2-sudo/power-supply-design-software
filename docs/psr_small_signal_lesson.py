"""Sampled PSR plant derivation for chapter 15, using the actual multi-output model."""
from io import BytesIO
import json
from pathlib import Path
import re

import numpy as np
from matplotlib import rc_context
from matplotlib.ticker import FixedLocator, FuncFormatter

from docs.calculation_reference_layout import _number_formula
from docs.derivations.illustrations import BLUE, ORANGE, TEAL, INK, PRINT_STYLE, figure as canvas
from docx_layout import figure
from word_math import element, run, script

PSR_PREFIX = 'PSRSampled-'
TITLE = '同一个 COMP 扰动，为什么有两种响应'
END = '推导对应软件中的 psr_loop.py 与 output_capacitors.py。算例文件为 MP6005_PSR_FLYBACK.json。'


def worked_case():
    from design_api import load_spec
    from design_engine.service import calculate_parameters
    source = Path(__file__).resolve().parents[1] / 'examples' / 'MP6005_PSR_FLYBACK.json'
    p = load_spec(json.loads(source.read_text(encoding='utf-8-sig')))
    bundle = calculate_parameters(p, analysis='endpoints', include_loop=True, include_cross_regulation=False).runtime_bundle()
    case = bundle['cases'][0]
    if case.get('error') or case.get('loop_error'):
        raise ValueError(f"三路 PSR 教程算例求解失败。{case.get('error') or case['loop_error']}")
    result = case['result']['loop']
    model = result['model']
    if (model.get('kind') != 'mp6005-sampled-winding' or model['state_count'] != 9
            or not np.isclose(result['fc'], 1079.5225, rtol=1e-4)):
        raise ValueError('三路 PSR 例程已变更，请同步核对第 15 章算例与图注。')
    return case['models'], result


def timing(meta):
    win = meta['sampling_window']
    start, hold, first, last, period = (win[k]*1e6 for k in
        ('start_s', 'hold_s', 'valid_from_s', 'valid_until_s', 'period_s'))
    off = meta['duty'] * period
    f = canvas(7.1, 2.65)
    ax = f.subplots()
    ax.set(xlim=(0,period), ylim=(-.58,3.55), xlabel='从原边开通起算的时间 / µs')
    ax.set_yticks([3,2,1,0], ['原边导通','消隐','有效退磁区','跟踪与保持'])
    ax.tick_params(axis='y', length=0, pad=7)
    ax.set_xticks(np.arange(0,period+.01,.5))
    ax.spines['left'].set_visible(False)
    for t in (off,first,start,hold):
        ax.axvline(t, color='#93adbd', alpha=.72, lw=.85, ls='--', zorder=0)
    for y,a,b,color in [(3,0,off,BLUE),(2,off,off+.3,ORANGE),(1,first,last,TEAL),(0,start,hold,BLUE)]:
        ax.barh(y, b-a, left=a, height=.47, color=color)
    for x,y,words in [(off+.06,3,f'关断 {off:.3f} µs'), (off+.36,2,'300 ns'),
                      (first-.06,1,f'{first:.3f} µs 起'),(start-.06,0,f'跟踪 {start:.3f} 至 {hold:.3f} µs')]:
        ax.text(x,y,words,ha='right' if y<2 else 'left',va='center',color=INK)
    ax.plot(hold,0,marker='o',color=ORANGE,mec='white',ms=7)
    ax.text((first+last)/2,1,'至少一路副边导通',color='white',ha='center',va='center',fontsize=9)
    return f


def response(models):
    plant, _, _ = models
    f = canvas(7.1, 4.15)
    axes = f.subplots(2, 1, sharex=True)
    hz = np.geomspace(100, 10000, 201)
    for sys, label, color, style in [(plant, 'COMP → FB（含分压和保持）', BLUE, '-'),
                                     (plant._psr_ports, 'COMP → OUT1 端口', ORANGE, '--')]:
        g = sys(2j*np.pi*hz, squeeze=False)[0,0]
        for ax, y in zip(axes, (20*np.log10(abs(g)), np.unwrap(np.angle(g))*180/np.pi)):
            ax.semilogx(hz, y, style, color=color, label=label)
            ax.plot(hz[100], y[100], 'o', color=color, ms=5.4, mec='white')
            ax.annotate(f'{y[100]:.2f}', (hz[100], y[100]), xytext=(6,5), textcoords='offset points',
                        fontsize=8.8, color=color, bbox={'fc':'white','edgecolor':'none','alpha':.8,'pad':.8})
    axes[0].legend(loc='lower left', ncol=2, fontsize=8.2)
    axes[0].set_ylabel('幅值 / dB')
    axes[1].set(ylabel='相位 / °',xlabel='扰动频率 / Hz')
    for ax in axes:
        ax.grid(which='major', color='#d5e2ec', lw=.75)
        ax.set_xlim(hz[0], hz[-1])
        ax.margins(y=.24)
        ax.xaxis.set_major_locator(FixedLocator([100,200,500,1000,2000,5000,10000]))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda val,pos: str(int(val))))
        ax.axvline(1000, color=TEAL, ls=':', lw=1.1, zorder=0)
    return f


def _math(text):
    """Short literal segments interleaved with true OMML sub/superscripts."""
    items = []
    for token in re.split(r'([A-Za-zα-ω]+_[A-Za-z0-9,ℓ]+(?:\^[T2])?|\([^()]*\)\^−1|[A-Za-z]+\^[T2])', text):
        if not token:
            continue
        if '_' in token:
            symbol, index = token.split('_')
            index, _, sup = index.partition('^')
            items.extend(script([run(symbol)], [run(index, True)], [run(sup, True)] if sup else None))
        elif '^' in token:
            base, exponent = token.split('^')
            items.extend(script([run(base)], sup=[run(exponent, True)]))
        else:
            items.append(run(token))
    return items


def insert_psr_lesson(doc):
    body = doc.element.body
    begin = next(p._p for p in doc.paragraphs if p.style.name == 'Heading 1' and p.text.startswith('15  '))
    anchor = next(p._p for p in doc.paragraphs if p.style.name == 'Heading 1' and p.text.startswith('16  '))
    old = next((p for p in doc.paragraphs if p.style.name == 'Heading 2' and p.text == '15.5  '+TITLE), None)
    if old is not None:
        end = next(p._p for p in doc.paragraphs if p.text == END)
        if not body.index(begin) < body.index(old._p) < body.index(end) < body.index(anchor):
            raise ValueError('请检查第 15 章的标题和结尾。')
        anchor = end.getnext()
        for n in list(body)[body.index(old._p):body.index(end)+1]:
            body.remove(n)
    within = list(body)[body.index(begin):body.index(anchor)]
    number = sum(bool(n.xpath('./m:oMath')) and not n.xpath('./w:pPr/w:pStyle[@w:val="FormulaSymbols"]') for n in within)
    fig_no = sum(len(n.xpath('.//wp:inline')) for n in within)
    section = doc.sections[0]
    width = section.page_width-section.left_margin-section.right_margin
    start = len(body)-1
    models, result = worked_case()
    meta = result['model']
    text = doc.add_paragraph

    def sub(i, title):
        h = doc.add_heading(f'15.{i}  {title}', 2)
        h.paragraph_format.keep_with_next = True

    def eq(*pieces):
        nonlocal number
        terms = []
        for piece in pieces:
            if isinstance(piece, tuple):
                top, bottom = piece
                terms.append(element('f',element('num',*_math(top)), element('den',*_math(bottom))))
            else:
                terms.extend(_math(piece))
        p = doc.add_paragraph()
        p._p.append(element('oMath', *terms))
        number += 1
        _number_formula(p,'15',number,width)
        p.paragraph_format.keep_with_next = True

    def image(draw, data, caption):
        nonlocal fig_no
        buf = BytesIO()
        with rc_context(PRINT_STYLE):
            fig = draw(data)
            fig.savefig(buf, format='png', dpi=235)
        fig_no += 1
        figure(doc, buf.getvalue(), f'图 15-{fig_no}　{caption}', width=min(width/914400, 6.35))
        doc.inline_shapes[-1]._inline.docPr.set('name', PSR_PREFIX + draw.__name__)

    sub(5, TITLE)
    text('把输入电压和各路负载固定，在 COMP 上叠加一个很小的正弦电压。示波器接在 OUT1，会看到输出电容的充放电。接到 FB，则会看到辅助绕组在退磁期间留下的采样结果。两条信号都由同一次开关动作引起，却经过不同的路径。设计补偿器时，应使用返回误差放大器的那一条。')
    eq('G_vc(s) = ', ('δv_FB(s)', 'δu(s)'), '，　G_oj(s) = ', ('δv_oj(s)', 'δu(s)'))
    text('δ 表示围绕周期稳态的小扰动。u 是等效 COMP 控制电压，vFB 是分压、采样并保持后的反馈电压，voj 是第 j 路防反器件之后的端口电压，均以 V 计。两个增益的单位都是 V/V。s 为复频率，扫频时取 s = jω，此处 j 表示虚数单位，ω = 2πf，f 以 Hz 计。')
    text('先作一个极简推断。若只有一路输出、绕组紧耦合、整流压降固定且忽略采样延时，反馈变化近似等于端口变化乘以 βNa/Ns。真实的多路反激在一个周期里会先后退出几条整流支路。同一时刻还在导通的是哪几路，决定辅助绕组读到什么。一个固定匝比只能说明直流比例。')

    sub(6, '先在一个开关周期内找到有效读数')
    text('沿用 15.4 节三路算例。输入 30 V，负载按 28 W、8 W、4 W 的标称电压换算为电阻。开关频率 250 kHz，周期 T = 4.000 µs。以主开关开通为零时刻，d 为占空比。关断之后要等消隐结束，也要等原边钳位换流结束。随后只要仍有副边导通，就有可观察的退磁电压。')
    image(timing, meta, '三路算例的采样时序。蓝色短条表示跟踪区间，圆点是最终读数。空白部分不参与该次采样。')
    text('本例 d = 0.36040，关断点为 1.442 µs。经过 300 ns 消隐，连续可用区间为 1.742 至 4.000 µs。自动保持点取该区间内从左起 90% 的位置，得到 3.774 µs。跟踪宽度取 0.035T = 0.140 µs，故从 3.634 µs 开始跟踪。计算取关窗瞬间的电压，不对整段求平均。')
    text('300 ns 来自 MP6005 数据手册第 16 页。跟踪宽度与自动位置是软件建模约定。若默认位置容不下整个跟踪窗，就在允许的保持点区间内取中点。手工指定的比例以整个周期为基准。整窗越界时，先核对钳位持续时间和退磁结束点。')
    text('怎样从绕组电流得到这个读数？令 w 为按原边归一化的匝数列向量，首项为 1，其余为各路 Ns/Np。Lp 为原边自感，单位 H。此处的统一耦合模型把工程中的 K 取平方根得到 k，矩阵对角元保留各自的自感。')
    eq('L = L_p [ k w w^T + (1 − k) diag(w_j^2) ]')
    eq('m = k L_p ', ('N_a','N_p'), ' w')
    text('上标 T 表示转置，diag 表示按各分量的平方构成对角阵。m 是开路辅助绕组与各功率绕组的互感列向量，单位 H。这里的统一 k 与下一章逐对输入的耦合系数有不同的输入约定。')
    eq('L_A ', ('d i_A','dt'), ' = e_A − R_A i_A')
    eq('a = −m_A^T ', ('d i_A','dt'), '  |  t = t_h')
    text('下标 A 表示保持时刻 th 正在导通的绕组集合。LA 为对应子矩阵，iA 为绕组电流列向量（A），eA 为按此段接线和固定压降得到的驱动电压（V），RA 含导通路径电阻（Ω）。辅助绕组同名端在回流侧，按采样方向取负号。互感乘电流变化率，量纲为 H·A/s，即辅助电压 a 的单位 V。')

    sub(7, '把周期末电流、输出电荷和采样电压一起求解')
    text('设 x 为周期开始时各副边残留电流，x⁺ 为下一周期的值。逐段积分，遇到原边关断、钳位退出或整流管截止就切换方程。对第 j 路，整流电流从绕组流向电容为正。该周期的电流面积 Qj 以 C 计，平均注入电流 Jj 以 A 计。')
    eq('Q_j = ∫₀ᵀ i_Dj(t) dt，　J_j = ', ('Q_j','T'))
    eq('x⁺ = x，　J_j = ', ('v_j − V_block,j','R_j'), '，　β(a − I_reg R_H) = 2 V')
    text('vj 为防反管前的电容端电压，Vblock,j 为防反压降，Rj 为负载电阻。RH 为 15.1 节的上分压电阻，β 为分压比。三路算例有三个电流重复条件、三个电荷平衡条件和一个反馈条件，合起来求三个初始电流、三个端电压和一个公共占空比。只有一路反馈，没有给另两路额外添加稳压条件。')
    eq('p = 11 R_s ( I_pk + m_a d T )')
    text('p 是折算到 COMP 侧的比较电压（V）。11 为本模型的电流检测增益，Rs 为采样电阻（Ω），Ipk 为原边关断前的峰值电流（A），ma 为折到电流侧的补偿斜坡（A/s）。若 Rs 为 15 mΩ，且斜坡为零，比较电压多 16.5 mV 就对应峰值指令多 0.10 A。占空比还要由该周期的电流上升过程决定。')

    sub(8, '从周期微扰得到占空比的变化')
    text('把电容网络端口中随注入电流即时变化的部分分离，余下电压记为 b，下一节从电路求出它。一次周期求解输入 x、b、d，返回 x⁺、J、p、a。保持其他量不变，让每个输入分别增加和减小一个小量。两次结果之差除以两倍步长，便得到雅可比矩阵的一列。')
    eq('δx⁺ = A δx + B δw，　δy = C δx + D δw')
    text('此处 δw 依次堆叠 δb 和 δd，δy 依次堆叠 δJ、δp 和 δa。A、B、C、D 是周期偏导矩阵，D 在此表示直接传递矩阵。三路电源的雅可比有 8 行、7 列。每次扰动都重算开关事件和采样位置，所以占空比对辅助读数的直接影响也进入了 D。')
    text('程序先用各输入尺度的 10⁻⁵ 和 2×10⁻⁵ 求导。负向微扰会使电流变负时，改用单边差分。若两档导数的归一化偏差超过 3%，步长最多减半五次，连续两组相邻步长都符合 3% 门槛才采用。采样时导通的绕组集合一旦改变，或缩步后仍未收敛，就停止线性化。')
    text('本章复用原扫频对照电路，三组副边单股等效铜径依次固定为约 0.1982、0.1675、0.1790 mm。它们是原模型的计算值。若改用自动选线，绕组直流电阻和换流时刻都会改变，应重新建立对照。')
    eq('A_i = A − B_d ', ('p_x','p_d'), '，　ρ(A_i) < 1')
    text('先固定电容内部电压和 COMP 电压。比较器约束给出 0 = px δx + pd δd。解出 δd，代回电流递推式，就得到上式。Bd 是 B 的占空比列，px、pd 是比较量对电流和占空比的偏导。ρ 为特征值模的最大值。本例为 0.548，意味着固定外环命令时，周期小扰动会衰减。外环裕度还要另外求。')
    text('电流是逐周期更新的，输出 RC 网络则用连续时间表示。为把二者接起来，令离散移位算子 λ = (1 + sT/2)/(1 − sT/2)，代入 C(λI − A)⁻¹B + D。把分母的一次项提出，再分离与 s 无关的直接项，得到下列逆双线性变换。')
    eq('M = (I + A)^−1，　A_w = ',('2','T'),' (A − I) M')
    eq('B_w = ',('2','T'),' M B，　C_w = 2 C M，　D_w = D − C M B')
    text('I 是单位阵，下标 w 表示绕组的连续等效模型。令 ξ 为变换后的电流状态，输入仍为 δb、δd。把输出矩阵中属于比较电压 p 的一行单独写出，令 δp = δu，得到控制电压对占空比的作用。')
    eq('δd = ',('δu − C_p ξ − D_pb δb', 'D_pd'))
    text('Cp 为 Cw 的比较器行，Dpb、Dpd 是 Dw 同一行的电压列和占空比列。分母须为正。把这个 δd 同时代回状态方程、各路注入电流和辅助绕组电压，电流内环就在模型中闭合了。')

    sub(9, '接回每颗输出电容，分出端口与反馈两条路径')
    text('先看一路并联电容。令 zℓ 为第 ℓ 颗理想电容上的小信号电压，rℓ 为它串联的 ESR。以下省略小信号量前的 δ。注入电流 J 一部分流过负载 R，余下电流分到各电容。用端口电压 v 写节点方程。')
    eq('J = ',('v','R'),' + ∑ ',('v − z_ℓ','r_ℓ'),'，　',('d z_ℓ','dt'),' = ',('v − z_ℓ','r_ℓ C_ℓ'))
    eq('D_f = ', ('1','1/R + ∑ 1/r_ℓ'),'，　v = D_f J + D_f ∑ ', ('z_ℓ','r_ℓ'))
    text('Df 的单位是 Ω。以 220 µF、30 mΩ 和 100 µF、61 mΩ 两支路为例，负载远大于毫欧时，瞬时等效电阻接近 30 与 61 mΩ 的并联值 20.11 mΩ。注入电流增加 0.10 A 的瞬间，电容内部电压来不及变，端口先增加约 2.01 mV，然后才按各支路的时间常数变化。')
    text('所以绕组周期求解器的独立电压输入应取 b = v − Df J。求解导通电流时已使用这段即时压降，接回电容时只计一次。有零 ESR 电容时，端电压本身就是状态，Df = 0。所有理想支路合并电容值，有限 ESR 的支路仍逐颗保留。')
    eq(('dz','dt'),' = A_f z + B_f J，　b = C_f z，　v = b + D_f J')
    text('把各路矩阵沿对角线拼接。Af、Bf 来自电容电流方程，Cf 将电容内部电压加权成 b。程序对每路状态按其直流电压归一化，端口处再还原单位。三路各两颗有限 ESR 电容，加上三个绕组电流，共九个状态。')
    text('为看清最后一步，记消去占空比后的注入电流为 J = H X + h u，辅助绕组读数为 a = Ca X + Da u。X 由 ξ 和 z 纵向拼接。把 J 代入电容方程，便得到下半块矩阵 Af z + Bf H X，输入项为 Bf h u。上半块由绕组方程同样代入 δd 得到。合并写为')
    eq(('dX','dt'),' = F X + B_u u，　a = C_a X + D_a u')
    text('在零初始小扰动下作拉普拉斯变换，解得 X(s) = (sI − F)⁻¹Bu u(s)。代回辅助电压，乘以分压比和保持环节，即得到 COMP 到 FB 的被控对象。')
    eq('H_h(s) = ', ('1 − sT/4','1 + sT/4'))
    eq('G_vc(s) = β [ C_a (sI − F)^−1 B_u + D_a ] H_h(s)')
    text('Hh 是对采样保持低频延迟 T/2 的一阶近似，低频展开为 1 − sT/2。周期内在何时读数已经进入偏导，不能再叠加一次从开通到保持点的整段延迟。保持环节只接 FB。要读实际端口，回到 v = Cf z + Df J，取对应一行即可。固定防反压降的小扰动为零。')
    eq('T_loop(s) = G_c(s) G_vc(s)')
    text('Gc 为 15.4 节的 COMP 补偿网络。以负反馈分母 1 + Tloop 为约定，反馈分压 β 已包含在 Gvc 中。再乘一次 β 会把交越频率算低。对于从负载电流到输出电压的阶跃，还要单独建立负载扰动输入，不能用 Gvc 充当输出阻抗。')

    sub(10, '在 1 kHz 逐项核对三路反激的幅值与相位')
    image(response, models, '同一三路工作点的两条小信号响应。标记在 1 kHz。上图读幅值，下图读相位，只有实线参与本例的环路增益计算。')
    def polar(sys):
        v = sys([2j*np.pi*1000], squeeze=False)[0,0,0]
        return 20*np.log10(abs(v)), np.angle(v,deg=True)
    fb, gc, loop = models
    ga, pa = polar(fb)
    go, po = polar(fb._psr_ports)
    gc_db, pc = polar(gc)
    gt, pt = polar(loop)
    text(f'第一步，比较测点。COMP 到 OUT1 为 {go:.2f} dB、{po:.2f}°，COMP 到 FB 为 {ga:.2f} dB、{pa:.2f}°。反馈比端口超前 {pa-po:.2f}°。把端口响应乘上一个正实数，幅值可以改变，相位差仍然存在。这正是需要单独求辅助采样的原因。')
    text(f'第二步，接上补偿器。1 kHz 处 Gc 为 {gc_db:.2f} dB、{pc:.2f}°。相乘时分贝值相加、相位相加，得到开环 {gt:.2f} dB、{pt:.2f}°。这里还没有过 0 dB，不能直接把 180° 加上这个相角当成相位裕度。')
    text(f'第三步，找到真正的交越。本例在 {result["fc"]:.1f} Hz 穿越 0 dB，连续相位约 {result["pm"]-180:.2f}°，故相位裕度为 {result["pm"]:.2f}°。若有多个有效交越，按全部交越中的最小裕度检查，须严格大于 45°。与 15.4 节两档注入结果比较时，保持相同负载、反馈测点和补偿网络。')
    text('使用边界　本节用于固定频率 PWM 的局部扰动。二极管压降、钳位电压与压降补偿电流固定，未加入 ESL、振铃或控制器内部的全部高频动态。断续导通时，先从波形确认每周期都能取样，再用同工况 FRA 复核。若落入变频、跳周期、限流或占空比饱和区，应改查实际时序，停止沿用本节裕度。')
    text(END)
    for block in list(body)[start:-1]:
        anchor.addprevious(block)

