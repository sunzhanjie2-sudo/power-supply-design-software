"""Compare the current production MP6005 return ratio with a saved LTspice FRA audit."""
import argparse
import csv
import hashlib
import html
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from design_api import load_spec
from design_engine.service import calculate_parameters


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def calculated(spec, fraction=0., cap_factor=1.):
    p = load_spec(spec)
    p['psr_sample_fraction'] = fraction
    for cap in p['outputs'][1]['output_capacitors']:
        cap['C'] *= cap_factor
    case = calculate_parameters(p, analysis='endpoints', include_loop=True,
                                include_cross_regulation=False).runtime_bundle()['cases'][0]
    if case['error'] or case['loop_error']:
        raise ValueError(case['error'] or case['loop_error'])
    return case


def db(value):
    return 20*np.log10(abs(value))


def table(headers, records):
    head = ''.join(f'<th scope="col">{html.escape(str(x))}</th>' for x in headers)
    rows = ''.join('<tr>'+''.join(f'<td>{html.escape(str(x))}</td>' for x in row)+'</tr>' for row in records)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'


def compare(source, destination):
    spec_file = ROOT/'examples/MP6005_PSR_FLYBACK.json'
    spec, audit = read(spec_file), read(source/'audit.json')
    checksum = hashlib.sha256(spec_file.read_bytes()).hexdigest()
    if checksum != audit['source_config_sha256']:
        raise ValueError('当前算例与 LTspice 保存的硬件配置指纹不同')
    runs = ('nominal','half','late_1k','single_1k','out2_double_1k')
    conditions = {name:read(source/name/'conditions.json') for name in runs}
    for name,c in conditions.items():
        status = read(source/name/'execution.json')
        if not status['valid'] or status['return_code'] != 0 or c['input_sha256'] != checksum:
            raise ValueError(f'{name} 的运行状态或硬件指纹无效')
    if destination.resolve() == source.resolve():
        raise ValueError('新旧报告须保存到不同目录，以保留原始复核记录')
    destination.mkdir(parents=True,exist_ok=True)

    case = calculated(spec)
    loop, models = case['result']['loop'], case['models']
    current = models[2]
    old_rows = []
    with (source/'fra.csv').open(encoding='utf-8-sig',newline='') as stream:
        for row in list(csv.reader(stream))[1:]:
            if row[1]=='总环路':
                old_rows.append([float(row[j]) for j in (0,2,3,4,5,6,7)])
    old = np.array(old_rows)
    freq = old[:,0]
    calculated_gain = np.asarray(current(2j*np.pi*freq)).ravel()
    phases = np.degrees(np.unwrap(np.angle(calculated_gain)))
    with (destination/'FRA对照.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['频率 / Hz','原计算 / dB','原相位 / °','新计算 / dB','新相位 / °',
                         '2 mV / dB','2 mV / °','1 mV / dB','1 mV / °'])
        writer.writerows(np.round(np.column_stack((old[:,:3], db(calculated_gain), phases, old[:,3:])),5))
    plt.rcParams.update({'font.family':['Microsoft YaHei','DejaVu Sans'],'axes.unicode_minus':False})
    fig,axes = plt.subplots(2,1,sharex=True,figsize=(9.1,5.5),layout='constrained')
    dense = np.geomspace(freq.min(),freq.max(),300)
    response = np.asarray(current(2j*np.pi*dense)).ravel()
    for i,axis in enumerate(axes):
        axis.semilogx(dense, db(response) if not i else np.degrees(np.unwrap(np.angle(response))),
                      color='#125c83',lw=2.5,label='改进后计算')
        axis.plot(freq,old[:,1+i],'--',color='#657784',label='原计算')
        axis.plot(freq,old[:,3+i],'o',ms=5,color='#bd5624',label='LTspice 2 mV')
        axis.plot(freq,old[:,5+i],'+',ms=8,color='#178677',label='LTspice 1 mV')
        axis.axvspan(3000,24000,color='#85898c',alpha=.08)
        axis.grid(alpha=.2,which='both')
        axis.spines[['top','right']].set_visible(False)
    axes[0].axhline(0,color='#555',lw=.7)
    axes[0].set_ylabel('环路增益 / dB')
    axes[0].legend(ncol=4,frameon=False,fontsize=9)
    axes[1].set_ylabel('环路相位 / °')
    axes[1].set_xlabel('频率 / Hz')
    fig.savefig(destination/'bode.png',dpi=150)
    plt.close(fig)

    measures = [audit['runs'][name]['fc_and_pm'][0] for name in runs[:2]]
    fc, pm = loop['fc'],loop['min_pm']
    bench_fraction = conditions['nominal']['aperture'] + conditions['nominal']['aperture_width_fraction']
    matched = calculated(spec, bench_fraction)['result']['loop']
    rows = [('原计算',f"{audit['original_fc_Hz']:.1f}",f"{audit['original_pm_deg']:.2f}"),
            ('改进后计算 · 自动采样',f'{fc:.1f}',f'{pm:.2f}'),
            (f'改进后计算 · 与网表同为 {bench_fraction:.1%} 保持',f"{matched['fc']:.1f}",f"{matched['min_pm']:.2f}")]
    rows += [(f'LTspice · 每频点 {amplitude} mV',f"{v['fc']:.1f}",f"{v['pm']:.2f}")
             for amplitude,v in zip((2,1),measures)]
    calc, spice = {}, {}
    for name in runs[2:]:
        c = conditions[name]
        frac = c['aperture'] + c['aperture_width_fraction']
        model = calculated(spec,frac,c['out2_cap_factor'])['models'][2]
        s = model(2j*np.pi*1000)
        calc[name] = np.array([db(s), np.angle(s,deg=True)])
        measured = read(source/name/'lockin_1k.json')['loop']
        spice[name] = np.array([measured['db'],measured['deg']])
    def delta(a,b):
        cv, sv = calc[b]-calc[a], spice[b]-spice[a]
        return (f'{cv[0]:+.3f}',f'{sv[0]:+.3f}',f'{cv[1]:+.2f}',f'{sv[1]:+.2f}')
    sensitivities = [
        ('OUT2：320 → 640 µF，保持于 83.5%',*delta('single_1k','out2_double_1k')),
        ('保持时刻：93.5% → 83.5%，各路 320 µF',*delta('late_1k','single_1k'))]
    s = 2j*np.pi*1000
    held_phase = np.angle(models[0](s)/models[0]._psr_ports(s,squeeze=False)[0,0],deg=True)
    old_url=quote(Path(os.path.relpath(source/'index.html',destination)).as_posix(),safe='/')
    page=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>MP6005 原边反馈环路 · 改进复核</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#edf2f5;color:#1b3040;font:16px/1.7 "Microsoft YaHei",sans-serif}}main{{max-width:990px;margin:auto;padding:38px clamp(16px,4vw,54px);background:#fff}}h1,h2{{line-height:1.35}}h2{{font-size:1.25em;margin:1.8em 0 .5em}}.lead{{border-left:5px solid #13796b;background:#ecf6f2;padding:12px 17px}}img{{width:100%;height:auto}}.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}th,td{{padding:8px 11px;border-bottom:1px solid #d5e0e6;text-align:right}}th:first-child,td:first-child{{text-align:left}}th{{background:#e9f0f5}}caption,small{{color:#566b76}}a{{color:#145b81}}@media print{{body{{background:white}}main{{padding:0}}tr,img{{break-inside:avoid}}}}</style>
<main><h1>MP6005 原边反馈反激环路复核</h1><p class="lead"><strong>额定工况的交越与相位裕度已与两档开关仿真接近。</strong><br>改进后为 {fc/1000:.3f} kHz、{pm:.2f}°。采样窗移动造成的相位变化仍被低估。</p>
<p>输入 30 V，三路额定阻性负载 28 W、8 W、4 W，250 kHz，CCM。新旧计算使用同一份算例、绕组和 COMP 阻容。仿真数据取自此前保存的独立 LTspice 行为网表。</p>
<h2>1　额定工况</h2>{table(('方法','交越频率 / Hz','相位裕度 / °'),rows)}
<p>主输出到采样 FB 的相位在 1 kHz 由原计算的 −0.72° 变为 {held_phase:+.2f}°，2 mV 仿真为 +21.07°。自动保持时刻为全周期的 {loop['model']['sample_fraction']:.2%}，原网表关窗于 93.5%。</p>
<img src="bode.png" alt="250 Hz 至 24 kHz 的新旧计算与两档注入的环路增益及相位"><p><small>灰色区自 3 kHz 起，两档激励的相位开始分散。各点原值见 <a href="FRA对照.csv">完整频点表</a>。</small></p>
<h2>2　改变单一参数</h2><p>以下均为 1 kHz、5 mV 单音，每行只改变所列条件。相位差按调整后的相位减去调整前的相位计算。</p>
{table(('改动','计算 Δ增益 / dB','仿真 Δ增益 / dB','计算 Δ相位 / °','仿真 Δ相位 / °'),sensitivities)}
<h2>3　计算如何改变</h2><p>原模型将主输出乘以静态辅助匝比并附加延迟。如今先解各绕组的周期电流与各路电荷平衡，再从副边实际导通区间的绕组电流斜率求辅助感应电压。在采样 FB 处闭环，每路电容及 ESR 独立影响换流和端口响应。</p>
<p>手册规定原边关断后有 300 ns 消隐。默认保持瞬间取消隐结束至副边截止区间的 90%，可用实测时刻替换。一个周期内电容内部电压按常量处理，钳位电压和 Rreg 电流取工作点值。开关瞬间的振铃、取样窗带宽及内部开关时序仍会影响相位。PFM 需另行验证。</p>
<p><a href="{old_url}">原始验证报告与开关网表</a>　<a href="https://www.monolithicpower.com/en/documentview/productdocument/index/version/2/document_type/Datasheet/lang/en/sku/MP6005GK/#page=16">MPS MP6005 手册，第 16 页</a></p></main></html>'''
    (destination/'index.html').write_text(page,encoding='utf-8')
    print(f'{fc:.4f} Hz, {pm:.4f} degrees. {destination/"index.html"}')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    compare(args.source,args.destination)
