"""Transformer-only thermal evidence shared by the offline and joint reports."""
from __future__ import annotations

import base64
from html import escape
import hashlib
import math
from pathlib import Path

import numpy as np


def _cut(xyz, cells, temperatures, phi):
    """Intersect each solid tetrahedron with the radial plane through the peak."""
    direction = np.array([math.cos(phi), math.sin(phi), 0.])
    distance = xyz @ np.array([-direction[1], direction[0], 0.]) - 1e-11
    d = distance[cells]
    selected = (d.min(axis=1) < 0) & (d.max(axis=1) >= 0)
    conn, d = cells[selected], d[selected]
    data = np.column_stack((xyz @ direction*1000, xyz[:, 2]*1000, temperatures))
    i, j = np.triu_indices(4, 1)
    crosses = (d[:, i] < 0) != (d[:, j] < 0)
    patches = []
    for n in (3, 4):
        rows, edges = np.where(crosses & (crosses.sum(axis=1) == n)[:,None])
        if not len(rows):
            continue
        a, b = conn[rows, i[edges]], conn[rows, j[edges]]
        f = distance[a]/(distance[a]-distance[b])
        values = (data[a]+(data[b]-data[a])*f[:, None]).reshape(-1,n,3)
        delta = values-values.mean(axis=1, keepdims=True)
        order = np.argsort(np.arctan2(delta[:,:,1],delta[:,:,0]), axis=1)
        values = np.take_along_axis(values,order[:,:,None],axis=1)
        patches.append(values[:, :3])
        if n == 4:
            patches.append(values[:, [0,2,3]])
    return np.concatenate(patches)


def render_maps(directory, report, xyz, cells, bodies, temperatures):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.tri import Triangulation
    from matplotlib.ticker import MaxNLocator
    solid = cells[bodies >= 2]
    nodes = np.unique(solid)
    lo = min(t[nodes].min() for t in temperatures.values())
    hi = max(t[nodes].max() for t in temperatures.values())
    low, high = math.floor(lo), max(math.ceil(hi), math.floor(lo)+1)
    cmap = LinearSegmentedColormap.from_list('heat',['#193460','#096daa','#20bdb2','#fece54','#f36c34','#a40e39'])
    core = xyz[np.unique(cells[bodies == 2])]
    middle = core[np.abs(core[:, 2]-np.median(core[:, 2])) < .15*np.ptp(core[:, 2])]
    # The long axis through the return limbs makes an open PQ window legible.
    xy = (middle if len(middle) else core)[:, :2]
    major = np.linalg.eigh(xy.T@xy)[1][:,-1]
    ref = round(math.degrees(math.atan2(major[1],major[0]))/15)*15 % 180
    scale = 1050*np.max(np.abs(xyz[nodes]))
    for row in report['cases']:
        x, y, z = row['hotspot']['xyz_mm']
        phi = math.atan2(y, x)
        row['plane_deg'] = math.degrees(phi)
        fig = Figure(figsize=(11.0, 4.9), dpi=170, facecolor='white')
        FigureCanvasAgg(fig)
        for i, angle in enumerate((math.radians(ref),phi)):
            ax = fig.add_axes([.067+i*.406,.14,.365,.77])
            tri = _cut(xyz, solid, temperatures[row['case']], angle)
            a, b, t = tri.reshape(-1,3).T
            mesh = Triangulation(a, b, np.arange(len(a)).reshape(-1,3))
            pc = ax.tripcolor(mesh, t, shading='gouraud', cmap=cmap, vmin=low, vmax=high)
            ax.set_aspect('equal')
            ax.set_facecolor('#f2f6fa')
            ax.set(xlim=(-scale,scale),ylim=(-scale,scale),xlabel='r  /  mm')
            ax.set_title(f"{'B' if i else 'A'}     {math.degrees(angle):.1f}°",color='#163852',fontweight='bold')
            if not i:
                ax.set_ylabel('Z  /  mm')
        ax.plot(math.hypot(x,y), z, marker='o', markersize=8, markeredgecolor='white',
                markerfacecolor='none', markeredgewidth=2)
        ax.plot(math.hypot(x,y), z, marker='+', markersize=10, color='#142738', markeredgewidth=1.35)
        cax = fig.add_axes([.88,.21,.023,.65])
        cb = fig.colorbar(pc, cax=cax)
        cb.locator = MaxNLocator(nbins=5)
        cb.update_ticks()
        cax.set_title('°C', pad=12)
        for axes in fig.axes:
            axes.tick_params(colors='#385067', labelsize=10)
            for spine in axes.spines.values():
                spine.set_color('#c8d5df')
        name = f"T1-{row['case']}.png"
        target = directory/name
        fig.savefig(target, dpi=170)
        fig.clear()
        row.update(image=name, image_sha256=hashlib.sha256(target.read_bytes()).hexdigest())


def summary(report):
    if report.get('status') != 'complete':
        return '变压器热仿真未完成。'+str(report.get('error') or '缺少热场证据')
    row = min(report['cases'], key=lambda c:c['margin_K'])
    hot = row['hotspot']
    verdict = '超出限值' if row['margin_K'] < 0 else '裕量'
    line = (f"{row['vin_V']:g} V，{hot['label']} 最热，{hot['peak_C']:.2f} °C。"
            f"温升 {hot['rise_K']:.2f} K，限值 {row['limit_K']:g} K，{verdict} {abs(row['margin_K']):.2f} K。")
    return line + ' '.join(report.get('export_errors', []))


def tables(report):
    cases = report['cases']
    headers = ['变压器本体']+[f"{c['vin_V']:g} V" for c in cases]
    metrics = [('磁芯损耗 / W', lambda r:f"{r['core_W']:.4g}"),
               ('绕组铜损 / W', lambda r:f"{r['copper_W']:.4g}"),
               ('本体总损耗 / W', lambda r:f"{r['total_W']:.4g}"),
               ('磁芯最高温度 / °C', lambda r:f"{r['parts'][0]['peak_C']:.2f}"),
               ('绕组最高温度 / °C', lambda r:f"{max(p['peak_C'] for p in r['parts'][1:]):.2f}"),
               ('最热部位', lambda r:r['hotspot']['label']),
               ('热点温升 / K', lambda r:f"{r['hotspot']['rise_K']:.2f}"),
               ('温升限值 / K', lambda r:f"{r['limit_K']:g}"),
               ('热点裕量 / K', lambda r:f"{r['margin_K']:+.2f}"),
               ('整件热阻估算温升 / K', lambda r:f"{r['lumped_rise_K']:.2f}"),
               ('散热量 / W', lambda r:f"{r['removed_W']:.5g}"),
               ('热平衡绝对误差 / W', lambda r:f"{r['balance_W']:.2g}")]
    yield '输入端点对照', headers, [[label]+[fmt(c) for c in cases] for label,fmt in metrics]
    for c in cases:
        yield f"{c['vin_V']:g} V 输入下的分层温度", ['部位','匝数','损耗 / mW','平均 / °C','最高 / °C','温升 / K'], [
            [p['label'],p['turns'] or '—', f"{p['power_W']*1e3:.4g}",f"{p['mean_C']:.2f}",
             f"{p['peak_C']:.2f}", f"{p['rise_K']:.2f}"] for p in c['parts']]


def conditions(r):
    c = r['options']
    design = ' · '.join(str(item) for item in (r.get('topology'),r['core'],r.get('material')) if item)
    return [
        f"{design}。热源取自{r['basis']}的变压器稳态损耗。环境 {c['ambient_C']:g} °C，综合表面换热系数 "
        f"{c['h_W_m2K']:g} W/(m²·K)，等效外露面积 {r['area_m2']*1e4:.2f} cm²。",
        f"导热系数均以 W/(m·K) 计。磁芯 {c['core_W_mK']:g}，线束沿线 {c['axial_W_mK']:g}、横向 "
        f"{c['cross_W_mK']:g}，绕组包络内绝缘与空隙等效 {c['insulation_W_mK']:g}，其余静止空气 {c['air_W_mK']:g}。"
        "这些是可调的工程假设，需用实际材料和冷却条件校准。",
        f"三维稳态有限元，复用磁场网格的 {r['nodes']:,} 个节点、{r['elements']:,} 个四面体。"
        "磁芯损耗按体积均布。按等效匝长拆分每个绕组的铜损，在该层线束体内均布。表中平均值按体积加权。",
        "沿六个正交方向检查遮挡，在可见面按投影加权换热。空气域外边界绝热，空气仅在本体各处之间导热。"
        "绝缘、胶带和层内空隙按等效介质处理，未单独建模骨架、引脚、灌封或风道。",
        f"采用单向耦合，损耗取自当前电气模型，未按温度迭代电阻。整件热阻 {r['cases'][0]['resistance_K_W']:g} K/W "
        "仅用于估算对照。热点温升按本工程限值单独比较，网格独立性和实物测温待验证。"]


def operating_point(c):
    lines = []
    if c.get('frequency_Hz'):
        lines.append(f"开关频率 {c['frequency_Hz']/1000:.2f} kHz")
    for w in c.get('outputs', []):
        lines.append(f"{w['name']}　{w['voltage_V']:.4g} V / {w['power_W']:.4g} W")
    return '　·　'.join(lines)


def interpretation(c):
    hot = c['hotspot']
    delta = hot['rise_K']-c['lumped_rise_K']
    source = max(c['parts'], key=lambda p:p['power_W'])
    return (f"按上表各行比较，{source['label']} 损耗最高（{source['power_W']*1000:.4g} mW）。"
            f"热点位于 {hot['label']}，温度 {hot['peak_C']:.2f} °C。"
            f"热点温升比整件热阻估算{'高' if delta >= 0 else '低'} {abs(delta):.2f} K。"
            "散热路径也会影响峰值温度。实物复核时，先测环境和磁芯表面，再核对热点附近的绕组温度。")


def caption(c):
    pos = '，'.join(f'{v:.2f}' for v in c['hotspot']['xyz_mm'])
    return (f"{c['vin_V']:g} V 输入。A 为磁芯参考剖面，B 穿过热点。十字处 XYZ 坐标为（{pos}）mm。"
            "角度从 +X 轴向 +Y 轴计，横轴为有向径向距离。")


def write_html(directory, r):
    from transformer_sim_report import _table
    level = 'over' if r['exceeded'] else 'within'
    tags = {'over':'热点温升超限','within':'热点温升在限值内'}
    first, *parts = list(tables(r))
    body = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
            '<title>变压器热仿真报告</title><style>'+STYLE+'</style><main>',
            '<header><small>开关电源设计　/　T1　三维稳态热仿真</small><h1>变压器热仿真报告</h1>',
            f'<div class="verdict {level}"><strong>{tags[level]}</strong>　{escape(summary(r))}</div>',
            f'<p>{escape(conditions(r)[0])}</p></header>',
            '<nav><a href="#compare">端点对照</a><a href="#layers">温度场与绕组分层</a><a href="#model">模型与证据</a></nav>',
            '<section id="compare"><h2>01　输入端点对照</h2>'+_table(first[1],first[2])+'</section>',
            '<section id="layers"><h2>02　温度场与绕组分层</h2>',
            '<p>各工况使用同一温标。浅灰区为剖面外或间隙，图中只显示磁芯与线束。</p>']
    for row,(name,cols,values) in zip(r['cases'],parts):
        data = base64.b64encode((directory/row['image']).read_bytes()).decode('ascii')
        body.extend([f'<article><h3>{escape(name)}</h3><p>{escape(operating_point(row))}</p>',
            f'<figure><img alt="变压器三维温度场剖面" src="data:image/png;base64,{data}">',
            f'<figcaption>{escape(caption(row))}</figcaption></figure>',_table(cols,values),
            '<p>'+escape(interpretation(row))+'</p></article>'])
    body.append('</section><section id="model"><h2>03　模型与证据</h2>')
    body.extend('<p>'+escape(line)+'</p>' for line in conditions(r)[1:])
    body.extend(['<p>铁氧体导热系数的量级参考 <a href="https://www.tdk-electronics.tdk.com/download/187138/dbcde584d155cc270f5d5dbf1efec233/pdf-generaldefinitions.pdf#page=17">TDK《Ferrites and accessories》通用定义第 8 节</a>。具体牌号以实物资料为准。</p>',
        '<p><a href="T1-temperature.vtu">三维温度场 VTU</a>　<a href="thermal.json">损耗、热点与计算记录 JSON</a></p>',
            '<p>用 ParaView 打开 VTU，按 body 过滤。1 为空气与等效绝缘，2 为磁芯，从 3 起为各物理层。</p>',
        '<small>几何 SHA-256　'+escape(r['geometry_sha256'])+'<br>场解 SHA-256　'+escape(r['field_result_sha256'])+'</small></section></main></html>'])
    if r.get('documents'):
        body.insert(5,'<p>'+'　'.join(f'<a href="{escape(name)}">{kind} 热报告</a>'
                      for kind,name in r['documents'].items())+'</p>')
    (directory/'变压器热仿真报告.html').write_text(''.join(body), encoding='utf-8')


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#edf2f6;color:#19324a;font:16px/1.66 "Microsoft YaHei",sans-serif}
main{max-width:1040px;margin:26px auto;background:white;padding:0 5% 44px;border-top:7px solid #0b7378}
header{padding:30px 0 0}h1{font-size:2rem;margin:8px 0 18px}h2{margin-top:32px;font-size:1.38rem}
h3{color:#08646a}nav{display:flex;gap:22px;flex-wrap:wrap;padding:13px 0;border-block:1px solid #d8e1ea}
a{color:#065b86}.verdict{padding:15px 18px;border-left:5px solid;background:#e9f6f4;color:#08605a}
.over{color:#962e1c;background:#fff2ed}.table{overflow:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:7px 14px;text-align:right;white-space:nowrap;border-bottom:1px solid #dae4eb}
th{background:#e4eef6}th:first-child,td:first-child{text-align:left}
#compare tbody tr:nth-child(7),#compare tbody tr:nth-child(9){background:#f1f6fb;font-weight:bold}
figure{margin:0 auto 16px;text-align:center}img{width:100%;max-width:760px}small,figcaption{color:#52697d;overflow-wrap:anywhere}
section{scroll-margin:1rem}article{margin:26px 0}p,figcaption{font-family:Cambria,"SimSun",serif}
@media print{body{background:white;font-size:10.5pt}main{padding:0;margin:0}nav{display:none}
article,figure,tr{break-inside:avoid}h2,h3{break-after:avoid}img{max-height:86mm;object-fit:contain}a{color:inherit}}
"""


def verified_image(report, row, archive_directory=None):
    """Only load the picture matching the recorded heat solve, even after moving a run."""
    if not row.get('image') or Path(row['image']).name != row['image']:
        return None
    folder = (Path(archive_directory)/'变压器热仿真' if archive_directory
              else Path(report.get('report_path','')).parent)
    try:
        blob = (folder/row['image']).read_bytes()
    except OSError:
        return None
    return blob if hashlib.sha256(blob).hexdigest() == row.get('image_sha256') else None


def word_section(doc, report, archive_directory, *, standalone=False):
    from docx_layout import figure, paragraph, table
    from report_architecture import conclusion_line
    if not standalone:
        doc.add_heading('变压器本体热仿真', level=2)
    if report.get('status') != 'complete':
        paragraph(doc, summary(report))
        return
    conclusion_line(doc, summary(report), 'review' if report['exceeded'] else 'pass')
    paragraph(doc, conditions(report)[0])
    first, *others = list(tables(report))
    table(doc, first[1], first[2], [3.1]+[4/len(report['cases'])]*len(report['cases']))
    if standalone:
        doc.add_heading('热源、散热条件与模型范围', level=2)
        for line in conditions(report)[1:]:
            paragraph(doc, line, True)
    for index,(row,(label, headers, values)) in enumerate(zip(report['cases'],others),1):
        heading = doc.add_heading(label, level=2 if standalone else 3)
        heading.paragraph_format.page_break_before = True
        if operating_point(row):
            paragraph(doc,operating_point(row))
        blob = verified_image(report,row,archive_directory)
        if blob:
            figure(doc, blob, (f'图 {index}　' if standalone else '')+caption(row), width=6.25)
        else:
            paragraph(doc,'热场剖面图缺失或校验未通过，保留原始温度表。')
        table(doc,headers,values,[1.8,.6,1.2,1.2,1.2,1.1])
        paragraph(doc,interpretation(row))
    if not standalone:
        doc.add_heading('热源、散热条件与模型范围', level=3)
        for note in conditions(report)[1:]:
            paragraph(doc, note, True)


def export_documents(directory, report):
    def word(path):
        from docx_layout import new_document
        doc = new_document('变压器热仿真报告', f"{report['core']}　稳态三维热传导　磁芯与绕组", '变压器本体热仿真')
        word_section(doc,report,None,standalone=True)
        doc.save(path)
    def excel(path):
        from xlsx_report_writer import save_workbook
        save_workbook(path,[excel_sheet(report,None)])
    report['documents'] = {}
    for name,ext,writer in [('Word','docx',word),('Excel','xlsx',excel)]:
        target = directory/('变压器热仿真报告.'+ext)
        try:
            writer(target)
            report['documents'][name] = target.name
        except Exception as error:
            report.setdefault('export_errors',[]).append(f'{name} 热报告未写入。{error}')


def excel_sheet(report, archive_directory):
    from engineering_workbook import band,note,page,picture,table,verdict
    sheet = page('场解·变压器热仿真','变压器本体热仿真','磁芯与绕组 · 三维稳态热传导')
    ok = report.get('status') == 'complete'
    i = verdict(sheet,5,summary(report),state='review' if not ok else 'fail' if report['exceeded'] else 'pass')
    if not ok:
        return sheet
    for j,(name,headers,rows) in enumerate(tables(report)):
        i = band(sheet,i+1,name)
        spans = (3,2,3) if len(headers)==3 else (4,4) if len(headers)==2 else (2,1,2,1,1,1)
        def numeric(v):
            try:
                return float(v)
            except (TypeError,ValueError):
                return v
        i = table(sheet,i,headers,[[line[0],*map(numeric,line[1:])] for line in rows],spans=spans)
        if j:
            row = report['cases'][j-1]
            if operating_point(row):
                i = note(sheet,i,operating_point(row))
            blob = verified_image(report,row,archive_directory)
            i = picture(sheet,i,blob,caption(row)) if blob else note(sheet,i,'热场图缺失或校验未通过。')
            i = note(sheet,i,interpretation(row))
    for line in conditions(report):
        i = note(sheet,i,line)
    return sheet
