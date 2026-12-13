"""Place offline experiments beside their book sections and render their SVGs."""
from dataclasses import dataclass, replace
from collections.abc import Callable
from html import escape
from math import log10, prod
import json
import re

import help_lab_models as models
import help_lab_magnetics as magnetic
import help_lab_control as feedback

MAGNETICS = '变压器'
CONTROL = '环路与反馈'
POWER = '功率级与器件'
TOPICS = (MAGNETICS, CONTROL, POWER)


@dataclass(frozen=True)
class Lesson:
    key: str
    title: str
    conditions: str
    try_it: str
    calculate: Callable[[], models.Experiment]
    placements: dict  # book -> (section title without numbering, optional figure caption)
    topic: str = POWER


LESSONS = (
    Lesson('buck', 'Buck 电感电流何时归零？', '理想 Buck，24 V 降至 12 V，100 kHz，二极管续流。',
           '先固定 20 µH，把负载从 2 A 减到 0.375 A，找出电流为零的那段时间。再增大电感，观察它何时消失。',
           models.buck, {'principles': ('Buck 的连续与断续导电', '图 2-2'),
                         'sizing': ('从电流纹波选电感，从电荷选电容', None)}),
    Lesson('qr', 'QR 反激的下一次开通要等多久？', '首谷开通教学模型，母线 300 V，反射电压 120 V，励磁电感 800 µH。退磁后按无阻尼 LC 振荡。',
           '保持 100 W，将电容从 100 pF 调到 400 pF。先估计等待时间会变成几倍，再看谷底电压。',
           models.qr, {'principles': ('准谐振反激为什么随负载变频', '图 3-3'),
                       'reference': ('准谐振反激的变频与谷底近似', None)}),
    Lesson('capacitors', '并联电容怎样分流、发热？', '两支路接同一单频交流源。C1 为 100 µF、60 mΩ、8 nH，C2 为 1 µF、10 mΩ、1 nH，均采用串联 RLC 模型。',
           '在图上拖动游标，或用频率滑块从 10 kHz 移向 1 MHz，看哪颗电容承担更多纹波。固定频率，把总电流加倍，比较两颗的 ESR 损耗。',
           models.capacitor, {'reference': ('并联电容的复阻抗', None), 'principles': ('固定元件与阻抗分析仪曲线如何参与分流', '图 9-3'),
                              'flyback': ('并联电容不是按容量比例固定分流', None)}),
    Lesson('bode', '移动 0 dB 穿越点，裕度会怎样变？', '单位负反馈教学环路 T(s) = Kᵢ / [s(1 + sτ)]。τ = 91.89 µs，积分增益例值为 7255.2 s⁻¹。',
           '先在幅频图上找 0 dB，再沿同一竖线读取相位。把增益提高到 2.5 倍，看它还能否达到 45° 以上。',
           models.bode, {'principles': ('K 因子整定和穿越点', '图 14-1'), 'reference': ('开环与裕度', None),
                         'operations': ('#loop-3', None)}, CONTROL),
    Lesson('cross', '固定本路负载，读出反激交叉调整率', '沿用书中三路反激、同一套硬件的 16 个稳态角点。OUT1 为反馈路，电压取自各路输出防反二极管之后。',
           '选择 OUT2、20 V、本路轻载。比较四个点，再切到本路重载。看清当前组跨度、各组中的最大跨度和全部角点跨度。',
           models.cross_regulation, {'flyback': ('分别计算包络和纯交叉调整率', None),
                                     'reference': ('分别计算包络和纯交叉调整率', None)}),
    Lesson('flux', '磁密摆幅相同，峰值为什么还会上移？',
           '线性反激励磁支路，Lₘ = 800 µH，Nₚ = 60 匝，Aₑ = 120 mm²。每周期充磁 4 µs、复位 6 µs，复位电压随充磁电压调整以平衡伏秒。虚线为 240 mT 设计上限。',
           '保持 240 V，把周期起点电流从 0.8 A 调到 1.2 A。先看左图电压，再比较右图的摆幅、峰值和剩余裕量。',
           magnetic.flux_swing, {'reference': ('真实峰值磁密与摆幅不同', None),
               'principles': ('从电压积分取得摆幅，从电流峰值核对饱和', '图 10-2'),
               'flyback': ('匝数与磁通的第一步关系', None)}, MAGNETICS),
    Lesson('gap', '气隙加倍，励磁电感会减到一半吗？',
           '书中磁路算例取 60 匝、Aₑ = 120 mm²、Vₑ = 9000 mm³，ℓₑ = Vₑ/Aₑ = 75 mm。DMR44 小信号名义 μᵣ = 2400。按均匀截面和线性磁导率计算总等效气隙，虚线为 800 µH。',
           '在曲线上拖动游标，把气隙从 0.647 mm 增至 1.294 mm，再改变 μᵣ。观察哪项变化对感量的影响更大。',
           magnetic.air_gap, {'reference': ('面积乘积与磁路设计', None),
               'principles': ('从串联磁阻反推有效气隙', '图 10-3'),
               'flyback': ('磁导率怎样确定气隙', None)}, MAGNETICS),
    Lesson('winding', '交错排层后，胶带还放得下吗？',
           '教学截面采用原边 P 54 匝、主副边 S 28 匝、辅助 A 8 匝，成品线外径分别为 0.60、1.16、0.40 mm。窗口宽 20.0 mm、高 5.8 mm。图中每个椭圆代表一根完整线的截面，横纵坐标采用同一比例。',
           '把异绕组胶带设成 0.30 mm，比较两种排层。沿径向数一数有几处要垫胶带，再看表示总叠高的虚线是否超过窗口上沿。',
           magnetic.winding_window, {'reference': ('手动物理层序与交错绕制', None),
               'principles': ('股数、并绕根数与每层能放下的匝数', '图 10-7'),
               'flyback': ('按层相加检查高度', None), 'operations': ('#mag-3', None)}, MAGNETICS),
    Lesson('leakage', '副边短接哪一路，会怎样改变原边漏感读数？',
           '线性三绕组算例。原边 P、主副边 S、辅助 A 的自感分别为 100、25、9 µH，原始互感 Mₚₛ、Mₚₐ、Mₛₐ 分别为 48、28、14 µH。按同名端取电流正向，短路按理想零阻抗处理。',
           '保持互感 100%，依次试开路、仅短 S、仅短 A、S 与 A 各自短接。读左图斜率和右图电流方向，再将三对互感同时降低。',
           magnetic.shorted_windings, {'reference': ('自感互感与输入检查', None),
               'principles': ('串联、反接和短路怎样改变测得的电感','图 15-4'),
               'flyback': ('为什么不能把各对漏感相加', None), 'operations': ('#fem-3',None)}, MAGNETICS),
    Lesson('couplingcross', '只改一对绕组的耦合，副路电压为什么变？',
           '三路定频反激，250 kHz，OUT1 闭环。只改变 S1 与 S2 的耦合，其他五对均为 0.995。每档求解 16 个稳态工况，合计 400 点。使用冻结教学参数，整流与防反各降 0.7 V，OUT2 参考电压 11.6833 V。与正文中采用 0.9 V 和 0.8 V 的例子分开对照。',
           '从 X004 开始拖动 k₁₂，每格 0.00025。前两图的橙色代表同一工况的基准。读跨度时保持输入和 OUT2 电阻不变，只让另两路负载变化。最下方的曲线可直接点选耦合，实线和虚线分别对应 OUT2 轻载和重载。',
           magnetic.coupling_cross, {'reference': ('只改一对互感的三路反激算例', None),
               'flyback': ('只改一对互感的三路反激算例', None),
               'principles': ('二极管换流与周期电荷闭合', None)}, MAGNETICS),
    Lesson('heating', '磁密摆幅和散热条件各怎样改变温升？',
           '三角磁密上升占周期 40%、下降占 60%，Vₑ = 9 cm³。沿用示例损耗系数 k = 27.49、α = 1.456、β = 2.246，单位约定为 kHz、T、mW/cm³。铜损固定 1.20 W，环境 25 °C。计算整体稳态温升。',
           '保持 100 kHz 和 20 K/W，把 ΔB 从 120 mT 调到 240 mT，比较磁芯损耗。随后只改变热阻，观察温升。也可以在曲线上拖动游标选频率。',
           magnetic.core_heating, {'reference': ('磁芯损耗的波形积分', None),
               'principles': ('从正弦材料曲线推到非正弦磁损与温升', None),
               'flyback': ('温升直接用用户热阻', None)}, MAGNETICS),
    Lesson('type2', '移动二型补偿零点，怎样改变相位裕度与阻容？',
           '单位负反馈教学对象含两个 1 kHz 实极点。普通运放输入电阻 R₁ = 10 kΩ，反馈支路为 R₂ 串 C₁ 再与 C₂ 并联。每次重新归一化增益，固定 1 kHz 穿越。相位图的横虚线对应 45° 裕度。',
           '保持有限极点 4 kHz，把零点从 300 Hz 移到 1 kHz。比较穿越处的相位，并读出实现这组零极点的 R₂、C₁ 和 C₂。',
           feedback.type_two, {'reference': ('软件当前的补偿器阶数', None),
               'principles': ('普通运放与跨导放大器的阻容反算','图 14-4'),
               'flyback': ('二型补偿器的极点到底有几个', None)}, CONTROL),
    Lesson('psrloop', '从 COMP 到 FB，再到真正的 0 dB 交越',
           '三路 MP6005 定频反激。30 V 输入，28 W、8 W、4 W 负载。两图来自同一周期工作点，实线是总环路，虚线是辅助反馈的被控对象。',
           '先看 1 kHz 处两条曲线的差值，再把游标向右移两格。实线穿越 0 dB 时，观察它在相位图上与 −135° 参考线的距离。',
           feedback.psr_loop_response, {'reference': ('#psr-15-10', None)}, CONTROL),
    Lesson('opto', 'TL431 光耦反馈的集电极极点在哪里？',
           '取无快车道反馈的原边集电极单极点，光耦本体等效电容 100 pF，交流 CTR 固定为 1。纵轴以低频跨阻为参考，集电极反相符号已计入反馈方向。',
           '固定 10 kΩ，从零开始增大外接电容。比较 10 kHz 附加的相位滞后，以及极点移动到哪里。',
           feedback.optocoupler, {'reference': ('TL431 + 光耦：无快车道', None),
               'principles': ('TL431 与光耦的两种反馈支路','图 14-6')}, CONTROL),
    Lesson('slope', '多大的补偿斜坡能压住隔周期振荡？',
           '固定频率、连续导电的理想峰值电流比较器。周期为 3 µs，上升斜率 m₁ = 1 A/µs，补偿斜坡折算到电流端。初始谷值误差 +10 mA，观察首周期和随后四个周期边界。',
           '固定下降斜率幅值 2 A/µs，依次试 0、0.5、1 和 2 A/µs 的补偿。观察隔周期误差从放大、等幅、衰减到恰好抵消。',
           feedback.current_ramp, {'reference': ('峰值电流模式：调制器与内环', None),
               'principles': ('从峰值比较器闭合电流内环','图 12-12'),
               'flyback': ('峰值电流内环是什么意思', None)}, CONTROL),
    Lesson('rhp', 'Boost 增大占空比，输出为什么会先下陷？',
           '理想 CCM Boost 的开环平均对象，12 V 升至 24 V，开关频率 100 kHz，输出电容 100 µF。占空比从 0.50 增加 0.01，取工作点的小信号响应。两张图显示同一条轨迹。',
           '先看右图前 150 µs 的反向变化，再回左图看最终方向。固定电感降低负载电阻，观察最低点及右半平面零点频率。',
           feedback.boost_inverse, {'reference': ('CCM 电压模式对象', None),
               'principles': ('Buck 与 Boost 的电压模式对象','图 12-6'),
               'sizing': ('右半平面零点限制可用带宽', None)}, CONTROL),
    Lesson('loadstep', '加载与卸载时，边沿压降和恢复时间由谁决定？',
           '12 V、24 W 教学反馈路，负载为额定电流的 10% 与 90%。对象时间常数 91.89 µs，积分增益例值 7255.2 s⁻¹，开环低频输出阻抗 100 mΩ。采用同一线性闭环计算双向理想电流阶跃。',
           '先固定增益，只改高频边沿阻抗，看 0⁺ 的电压跳变。再把阻抗固定为 20 mΩ，只改积分增益，看下冲和恢复时间。',
           feedback.load_step, {'reference': ('统一的闭环分母', None),
               'principles': ('从闭环输出阻抗求双向负载阶跃','图 14-9'),
               'operations': ('#loop-2',None)}, CONTROL),
)


def pct(value, limits, log=False):
    low, high = limits
    if log:
        value, low, high = log10(value), log10(low), log10(high)
    return 100 * (value-low) / (high-low)


class Chart:
    def __init__(self, plot):
        self.plot = plot
        self.xlim = plot.xlim or (plot.xticks[0], plot.xticks[-1])
        self.ylim = (plot.yticks[0], plot.yticks[-1])

    def x(self, value):
        return pct(value, self.xlim, self.plot.log_x)

    def y(self, value):
        return 100 - pct(value, self.ylim)

    def lines(self, lines):
        paths = []
        for series, points in lines:
            vertices = ' '.join(f'{self.x(x):.4f},{self.y(y):.4f}' for x, y in points)
            paths.append(f'<polyline class="lab-trace s{series}" points="{vertices}" vector-effect="non-scaling-stroke"/>')
        return '<svg viewBox="0 0 100 100" preserveAspectRatio="none">' + ''.join(paths) + '</svg>' if paths else ''

    def marks(self, state):
        if state.ticks:
            xs, ys = state.ticks
            for old, new in ((self.plot.xticks, xs), (self.plot.yticks, ys)):
                if any(abs(pct(a, (old[0], old[-1])) - pct(b, (new[0], new[-1]))) > 1e-7
                       for a, b in zip(old, new, strict=True)):
                    raise ValueError("替换量程必须保持网格位置")
            scaled = Chart(replace(self.plot, xticks=xs, yticks=ys))
            return scaled.marks(replace(state, ticks=()))
        parts = []
        if state.cursor is not None:
            pos = self.x(state.cursor)
            parts.append(f'<line class="lab-guide" x1="{pos:.4f}%" x2="{pos:.4f}%" y1="0%" y2="100%"/>')
        parts.append(self.lines(state.lines))
        for series, x, y, width, height in state.bundles:
            rx = width * 50 / (self.xlim[1] - self.xlim[0])
            ry = height * 50 / (self.ylim[1] - self.ylim[0])
            parts.append(f'<ellipse class="lab-bundle s{series}" cx="{self.x(x):.4f}%" cy="{self.y(y):.4f}%" '
                         f'rx="{rx:.4f}%" ry="{ry:.4f}%"/>')
        for series, x, y, text in state.points:
            position = f'x="{self.x(x):.4f}%" y="{self.y(y):.4f}%"'
            parts.append(f'<circle class="lab-dot s{series}" cx="{self.x(x):.4f}%" cy="{self.y(y):.4f}%" r="3.8"><title>{escape(text)}</title></circle>')
            if state.label_points:
                parts.append(f'<text class="lab-dot-label" {position} dy="-9" text-anchor="middle">{escape(text.split(" · ")[-1])}</text>')
        return ''.join(parts)

    def render(self, state, scrub_stops=(), caption_id=''):
        plot = self.plot
        xticks, yticks, grid = [], [], []
        for i, value in enumerate(plot.xticks):
            pos = self.x(value)
            label = plot.xlabels[i] if plot.xlabels else f'{value:g}'
            align = ' edge-first' if pos == 0 else ' edge-last' if pos == 100 else ''
            xticks.append(f'<span class="lab-tick{align}" style="left:{pos:.4f}%">{escape(label)}</span>')
            grid.append(f'<line x1="{pos:.4f}%" x2="{pos:.4f}%" y1="0%" y2="100%"/>')
        for value in plot.yticks:
            pos = self.y(value)
            yticks.append(f'<span style="top:{pos:.4f}%">{value:g}</span>')
            grid.append(f'<line x1="0%" x2="100%" y1="{pos:.4f}%" y2="{pos:.4f}%"/>')
        baseline = ''
        if plot.reference_y is not None:
            y = self.y(plot.reference_y)
            baseline = f'<line class="lab-reference" x1="0%" x2="100%" y1="{y:.4f}%" y2="{y:.4f}%"/>'
        legend = ''.join(f'<span class="lab-key s{i}">{escape(name)}</span>' for i, name in enumerate(plot.legend))
        chart_style = ''
        if plot.equal_units:
            chart_style = f' style="--lab-aspect:{self.xlim[1]-self.xlim[0]:g}/{self.ylim[1]-self.ylim[0]:g}"'
        scrubbing = ''
        if scrub_stops:
            stops = ','.join(f'{self.x(pos):.5f}' for pos in scrub_stops)
            scrubbing = f' data-scrub="{plot.scrub_control}" data-stops="{stops}"'
        return (f'<figure class="lab-chart{" lab-geometry" if plot.equal_units else ""}"{chart_style}>'
                f'<figcaption{caption_id}>{escape(plot.y)}</figcaption><div class="lab-legend">{legend}</div>'
                + '<div class="lab-coordinates"><div class="lab-y-ticks" aria-hidden="true">' + ''.join(yticks) + '</div>'
                + f'<svg class="lab-graph"{scrubbing} role="img" aria-label="{escape(plot.y)}，横轴为{escape(plot.x)}">'
                + '<g class="lab-grid">' + ''.join(grid) + '</g>' + baseline + self.lines(plot.static)
                + '<g class="lab-marks">' + self.marks(state) + '</g></svg>'
                + '<div class="lab-x-ticks" aria-hidden="true">' + ''.join(xticks) + '</div></div>'
                + f'<div class="lab-axis-title">{escape(plot.x)}</div></figure>')


def control_html(control, key, index):
    name = f'control-{key}-{index}'
    choices = control.choices
    default = escape(choices[control.initial])
    if control.slider:
        widget = (f'<input type="range" id="{name}" min="0" max="{len(choices)-1}" step="1" value="{control.initial}" '
                  f'aria-valuetext="{default}" disabled><span class="lab-limits"><span>{escape(choices[0])}</span>'
                  f'<span>{escape(choices[-1])}</span></span>')
    else:
        options = ''.join(f'<option value="{i}"' + (' selected' if i == control.initial else '') + f'>{escape(v)}</option>'
                          for i, v in enumerate(choices))
        widget = f'<select id="{name}" disabled>{options}</select>'
    return (f'<div class="lab-control"><label for="{name}">{escape(control.label)}</label>'
            f'<output for="{name}">{default}</output>{widget}</div>')


def prepare(directory):
    material = {}
    for lesson in LESSONS:
        data = lesson.calculate()
        charts = [Chart(plot) for plot in data.plots]
        default_index = 0
        for control in data.controls:
            default_index = default_index*len(control.choices) + control.initial
        initial = data.frames[default_index]
        controls = ''.join(control_html(c, lesson.key, i) for i, c in enumerate(data.controls))
        figures = []
        for i, chart in enumerate(charts):
            stops = []
            j = chart.plot.scrub_control
            if j is not None:
                stride = prod(len(c.choices) for c in data.controls[j+1:])
                ctrl = data.controls[j]
                stops = [data.frames[default_index+(n-ctrl.initial)*stride].plots[i].cursor for n in range(len(ctrl.choices))]
            # Number new charts/metrics separately to keep saved links to later paragraphs valid.
            caption_id = f' id="text-{lesson.key}-plot-{i}"' if i >= 2 else ''
            figures.append(chart.render(initial.plots[i], stops, caption_id))
        metrics = ''
        for i, (label, value) in enumerate(zip(data.metrics, initial.values, strict=True)):
            key = f'text-{lesson.key}-metric-{i}'
            dt, dd = (f' id="{key}"', f' id="{key}-value"') if i >= 4 else ('', '')
            metrics += f'<div><dt{dt}>{escape(label)}</dt><dd{dd}>{escape(value)}</dd></div>'
        material[lesson.key] = (f'<p class="lab-conditions">{escape(lesson.conditions)}</p><p class="lab-prompt">{escape(lesson.try_it)}</p>'
                                + '<div class="lab-controls">' + controls + '</div><div class="lab-plots">' + ''.join(figures) + '</div>'
                                + f'<dl class="lab-metrics">{metrics}</dl><p class="lab-calculation" aria-live="polite">{escape(initial.calculation)}</p>'
                                + '<button type="button" class="lab-reset" disabled>恢复算例初值</button>'
                                + '<noscript><p>当前显示默认工况。启用 JavaScript 可调节参数。</p></noscript>')
        frames = [dict(marks=[chart.marks(layer) for chart, layer in zip(charts, frame.plots, strict=True)],
                       **({'ticks': [layer.ticks for layer in frame.plots]} if any(layer.ticks for layer in frame.plots) else {}),
                       values=frame.values, calculation=frame.calculation) for frame in data.frames]
        payload = dict(choices=[c.choices for c in data.controls], initial=[c.initial for c in data.controls], frames=frames)
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        (directory / f'lab-{lesson.key}.js').write_text(
            'globalThis.powerHelpLabs ??= {};\n' + f'globalThis.powerHelpLabs.{lesson.key} = {encoded};\n', encoding='utf-8')
    return material


def insert_lessons(book, outline, content, material):
    """Match semantic titles independently of chapter numbering; retain Word markup verbatim."""
    positions = {match[1]: match.start() for match in re.finditer(r'<h[2-6]\b[^>]*\bid="([^"]+)"[^>]*>', content)}
    additions, expanded, keys = [], [], []
    for index, (level, anchor, title) in enumerate(outline):
        expanded.append((level, anchor, title))
        name = re.sub(r'^\s*\d+(?:\.\d+)*\s+', '', title).strip()
        for lesson in LESSONS:
            target = lesson.placements.get(book.slug)
            if not target or target[0] not in (name, '#' + anchor):
                continue
            end = positions[outline[index+1][1]] if index+1 < len(outline) else len(content)
            if target[1]:
                for caption in re.finditer(r'<p class="caption">.*?</p>', content[positions[anchor]:end], re.S):
                    caption_text = re.sub(r'<[^>]+>', '', caption[0]).strip()
                    if re.match(re.escape(target[1]) + r'(?:\s|$)', caption_text):
                        end = positions[anchor] + caption.end()
                        break
            key = 'lab-' + lesson.key
            sublevel = min(level+1, 3)
            tag = f'h{sublevel+1}'
            lesson_title = '交互图 · ' + lesson.title
            related = []
            if lesson.key in ('leakage','couplingcross','cross'):
                for other in ('leakage','couplingcross','cross'):
                    if other == lesson.key:
                        continue
                    item = next(l for l in LESSONS if l.key == other)
                    page = '' if book.slug in item.placements else 'reference.html'
                    related.append(f'<a href="{page}#lab-{other}">{escape(item.title)}</a>')
            links = '<p class="lab-related">' + '　·　'.join(related) + '</p>' if related else ''
            block = (f'<section class="lab" data-lesson="{lesson.key}" data-src="{key}.js" aria-labelledby="{key}">'
                     f'<{tag} id="{key}">{escape(lesson_title)}</{tag}>' + material[lesson.key] + links + '</section>')
            additions.append((end, block))
            expanded.append((sublevel, key, lesson_title))
            keys.append(lesson.key)
    expected = [l.key for l in LESSONS if book.slug in l.placements]
    if sorted(keys) != sorted(expected):
        raise ValueError(f'{book.title} 教学图章节匹配有误。匹配到 {keys}，预期 {expected}')
    for at, block in reversed(sorted(additions)):
        content = content[:at] + block + content[at:]
    return expanded, content, keys
