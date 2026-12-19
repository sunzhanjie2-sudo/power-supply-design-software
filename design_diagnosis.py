"""Desktop review companion. Perturbations never modify the live editor."""
import math
import queue
import threading
import tkinter as tk
from copy import deepcopy
from tkinter import ttk

from design_trials import capacitor_trial, compensation_trial


def _number(value, scale=1.):
    return '待核对' if value is None or not math.isfinite(value) else f'{value*scale:.2f}'


def _trial_lines(data):
    if 'rail' in data:
        failed = [p for p in data['points'] if p['status']=='review']
        complete = data['points'] and all(p['status']=='pass' for p in data['points'])
        yield ('超限 · 先检查下列红色项','bad') if failed else (
            ('所列试算项满足','good') if complete else ('有项目待复核','warn'))
        yield (f"OUT{data['rail']} 共 {data['count']} 颗电容同时变化。总容量 "
               f"{data['total']*1e6:.4g} → {data['changed']*1e6:.4g} μF。ESR 和 ESL 保持不变。",'')
        for p in data['points']:
            if p['unit']=='V':
                unit, scale = 'mV', 1000
            else:
                unit, scale = '°', 1
            a,b = p['before'],p['after']
            delta = f'，变化 {(b-a)*scale:+.2f} {unit}' if a is not None and b is not None else ''
            label = '满足' if p['status']=='pass' else '超限' if p['status']=='review' else '待复核'
            yield (f"{p['voltage']:g} V　{p['name']}　{label}",
                   {'pass':'good','review':'bad'}.get(p['status'],'warn'))
            yield (f"{_number(a,scale)} → {_number(b,scale)} {unit}{delta}。要求 "
                   f"{p['comparison']} {_number(p['limit'],scale)} {unit}。",'')
            if p['reason'] and b is None:
                yield str(p['reason']),'warn'
        yield '这里只检查所列指标。同向变化用于核对有效容量，不代表发生概率。完整边界见硬件容差。','hint'
    else:
        yield '补偿阻容回代 · 同一套阻容，两端电压共用','title'
        parts=data['parts']
        label = '参考 CTR' if data.get('ctr_ac') else '光耦 CTR'
        yield (f"{label} {parts['CTR']:.2%} → {data['changed']:.2%}。"
               f"上拉 {parts['Rpullup']/1e3:.3g} kΩ，光耦电容 {parts['Copto']*1e12:.3g} pF。",'')
        if data.get('ctr_ac'):
            left, right = data['ctr_ac']
            yield f"按设定温度重新求偏置。环路增量 CTR {left:.2%} → {right:.2%}。",''
        if data['rounded']:
            from power_stage import fmt_eng
            yield '标准值试配 · 补偿电阻取 E24，电容取 E12。反馈分压与偏置电阻保持原值。','hint'
            for key,value in data['preferred'].items():
                unit='F' if key.startswith('C') else 'Ω'
                yield f"{key}　{fmt_eng(parts[key],unit)} → {fmt_eng(value,unit)}",''
        for point in data['points']:
            yield f"{point['voltage']:g} V　交越频率与最小相位裕度",'title'
            for key,name in [('target','环路页设定'),('nominal','阻容回代'),('preferred','标准值回代'),
                             ('changed','标准值与 CTR 变化' if data['rounded'] else '调整 CTR')]:
                if key not in point:
                    continue
                reading=point[key]
                state='good' if reading['passes'] else 'warn' if reading['pm'] is None else 'bad'
                yield (f"{name}　{_number(reading['fc'])} Hz　{_number(reading['pm'])}°　"
                       +{'good':'满足','warn':'待复核','bad':'超限'}[state],state)
        if data.get('ctr_ac'):
            yield '相位裕度须大于 45°。温度与 VCE 固定，三温复核请用环路页的标准阻容选配。','hint'
        else:
            yield '相位裕度须大于 45°。回代使用当前补偿页生成或输入的阻容，未计入偏置点、饱和和温度对 CTR 的联动。','hint'
        for note in data['notes']:
            yield note,'hint'


def _bias_dialog(parent,network):
    """DC screen under user-specified bias and temperature-dependent datasheet limits."""
    from design_trials import opto_bias
    from scrollable_results import ScrollableResults
    top=tk.Toplevel(parent)
    top.transient(parent)
    top.title('TL431 与光耦 · 直流偏置校核')
    top.geometry(f'{min(990,top.winfo_screenwidth()-65)}x{min(750,top.winfo_screenheight()-110)}')
    parts=network['parts']
    style=('Microsoft YaHei UI',-18)
    bar=ttk.Frame(top,padding=8)
    bar.pack(side='bottom',fill='x')
    result=tk.Text(top,height=7,font=style,wrap='char',state='disabled',pady=6,padx=10)
    result.pack(side='bottom',fill='x')
    result.tag_configure('warning',foreground='#a33219')
    result.tag_configure('ok',foreground='#006954')
    area=ScrollableResults(top)
    area.pack(fill='both',expand=True)
    form=area.content
    for i in (1,3):
        form.columnconfigure(i,weight=1)
    help_text=(f"当前网络　R_LED = {parts['R_LED']:.5g} Ω　R_pullup = {parts['Rpullup']:.5g} Ω。"
               "同一温度下，按手册中实际 LED 电流和 VCE 对应的 CTR 范围填写。假设 COMP 输入直流电流可忽略。"
               "并联电阻跨接 LED，未装时留空。")
    ttk.Label(form,text=help_text,wraplength=875,font=style,foreground='#16456b').grid(
        row=0,columnspan=4,sticky='ew',padx=12,pady=10)
    fast=network['network']=='tl431f'
    fields=[('vdd','上拉电源 / V'),('supply','反馈端电压 / V' if fast else '独立偏置电源 / V'),
            ('comp_min','所需 COMP 下限 / V'),('comp_max','所需 COMP 上限 / V'),
            ('ctr_min','直流 CTR 下限 / %'),('ctr_max','直流 CTR 上限 / %'),
            ('vf','LED 正向压降 / V'),('rbias','LED 并联电阻 / Ω'),
            ('ika_min','阴极电流下限 / mA'),('ika_max','阴极电流上限 / mA'),
            ('vka_min','阴极电压下限 / V'),('vka_max','阴极电压上限 / V'),
            ('vce_min','所需最小 VCE / V'),('if_max','LED 电流上限 / mA')]
    edits={}
    def display(lines):
        result.configure(state='normal')
        result.delete('1.0','end')
        for line,tag in lines:
            result.insert('end',line+'\n',tag)
        result.configure(state='disabled')
    for i,(k,label) in enumerate(fields):
        row,col=divmod(i,2)
        ttk.Label(form,text=label,font=style).grid(row=row+1,column=col*2,sticky='w',padx=(12,4))
        v=tk.StringVar(top)
        if fast and k=='supply':
            v.set(f"{parts['Vout']:.5g}")
        edits[k]=v
        ttk.Entry(form,textvariable=v,font=style,width=10).grid(row=row+1,column=col*2+1,sticky='ew',padx=8,pady=4)
        v.trace_add('write',lambda *_:display([('输入已变，请重新核对。','')]))
    def calculate():
        data={}
        try:
            for key,label in fields:
                value=edits[key].get().strip()
                if key=='rbias' and not value:
                    data[key]=None
                    continue
                try:
                    data[key]=float(value)*(.01 if key.startswith('ctr') else .001 if 'mA' in label else 1.)
                except ValueError:
                    raise ValueError('请填写数字 · '+label) from None
            rows=opto_bias(parts,**data)
        except ValueError as exc:
            display([(str(exc),'warning')])
            return
        lines=[]
        for r in rows:
            problems='、'.join(r['issues'])
            lines.append((f"COMP {r['comp']:g} V　CTR {r['ctr']:.1%}　LED {r['led']*1e3:.3g} mA　"
                          f"阴极 {r['ika']*1e3:.3g} mA / {r['vka']:.3g} V　"+(problems or '所列项满足'),
                          'warning' if problems else 'ok'))
        display(lines)
    display([('按一个温度点填写绝对值。计算所需的 LED 电流和阴极电压，再与允许范围比较。',''),
             ('此处采用恒定正向压降，结果只用于偏置筛查，未写入验收。','')])
    ttk.Button(bar,text='核对直流偏置',command=calculate).pack(side='left')
    ttk.Button(bar,text='关闭',command=top.destroy).pack(side='right')
    return top


def show(app):
    old=getattr(app,'_diagnosis_window',None)
    if old is not None and old.winfo_exists():
        old.lift()
        return old
    window=tk.Toplevel(app.root)
    app._diagnosis_window=window
    window.title('工程验收 · 风险与试算')
    window.transient(app.root.winfo_toplevel())
    window.geometry(f'{min(1080,window.winfo_screenwidth()-80)}x{min(780,window.winfo_screenheight()-110)}')
    window.rowconfigure(1,weight=1)
    window.columnconfigure(0,weight=1)
    bar=ttk.Frame(window,padding=(12,10))
    bar.grid(row=0,column=0,sticky='ew')
    view=tk.Text(window,font=('Microsoft YaHei UI',-19),wrap='char',state='disabled',padx=18,pady=12,
                 bg='#ffffff',fg='#20394e',spacing1=5,spacing3=4,relief='flat',width=40,height=6)
    view.grid(row=1,column=0,sticky='nsew')
    scrollbar=ttk.Scrollbar(window,command=view.yview)
    scrollbar.grid(row=1,column=1,sticky='ns')
    view.configure(yscrollcommand=scrollbar.set)
    for tag,color in [('title','#123e72'),('good','#007466'),('warn','#995605'),('bad','#b52e20'),('hint','#51697c')]:
        view.tag_configure(tag,foreground=color,font=('Microsoft YaHei UI',-18 if tag=='hint' else -21,
                                                      'normal' if tag=='hint' else 'bold'))
    def render(lines):
        view.configure(state='normal')
        view.delete('1.0','end')
        for line,tag in lines:
            view.insert('end',line+'\n',tag)
        view.yview_moveto(0)
        view.configure(state='disabled')

    stop=threading.Event()
    window.bind('<Destroy>',lambda event:stop.set() if event.widget is window else None,add='+')
    target = {}
    def overview():
        panel=app.acceptance_panel
        panel.refresh()
        snap=panel.snapshot
        target.clear()
        bias_button.state(['disabled'])
        if not snap:
            render([('当前设计未完成计算，请核对输入后重试。','warn')])
            return
        summary=snap['summary']
        lines=[(summary['label']+'　·　'+summary['evidence_line'],'good' if summary['state']=='pass' else 'warn')]
        if not snap['calculation_matched']:
            lines.append(('双端点计算待完成。请返回验收页查看进度。','warn'))
        lines.append(('01　启动与调节条件','title'))
        for label,check in snap['working_points'].items():
            if label=='Vinmax' and check['input_V']==snap['working_points']['Vinmin']['input_V']:
                continue
            lines.append((f"{label}　输入 {check['input_V']:g} V　防反后 {check['bus_V']:.4g} V",'title'))
            for item in check['checks']:
                lines.append(('✓ '+item['detail'],'good') if item['ok'] else ('× '+item['detail'],'bad'))
                if not item['ok']:
                    target.setdefault('setting',item['key'])
                    lines.append((item['action'],''))
            if not check['checks']:
                lines.append(('当前配置未覆盖独立启动判定，需核对控制器供电、使能与限流。','warn'))
        lines.append(('02　最应先查的三项 · 取各项最紧端点','title'))
        ranked={}
        for item in snap['priorities']:
            ranked.setdefault(item['id'],item)
        for item in list(ranked.values())[:3]:
            target.setdefault('metric',item['id'])
            lines.append((f"{item['name']}　{item['endpoint']}　余量 {item['margin']:.4g} {item['unit']}"
                          f"（{item['relative']:.2%}）",'bad' if item['relative']<0 else ''))
        if not ranked:
            lines.append(('尚无可比较的有效余量。先核对规格和计算工况。','warn'))
        lines.append(('03　证据和模型适用范围','title'))
        for key,label in [('calculation','计算'),('simulation','仿真'),('measurement','实测')]:
            item=snap['coverage_by_source'][key]
            lines.append((f"{label}　有效 {item['valid']}　超限 {item['failed']}　已过期 {item['stale']}",''))
        lines.extend((note,'hint') for note in snap['evidence_notes'] if note not in summary['blockers'])
        render(lines)

    def jump(destination):
        window.destroy()
        if destination=='setting':
            app._open_simulation_center('circuit',comparison=True)
            center=getattr(app,'_simulation_center',None)
            panel=center.panels.get('circuit') if center else None
            if panel and target.get('setting'):
                panel.focus_setting(target['setting'])
        elif destination=='metric':
            panel=app.acceptance_panel
            if target.get('metric') and target['metric'] not in panel.rows:
                panel.result_filter.set('全部验收项')
                panel.refresh()
            row=panel.rows.get(target.get('metric'))
            if row:
                tree=panel.trees[row['group']]
                tree.selection_set(row['id'])
                tree.see(row['id'])
                panel._set_selection(row,reset=True)
                panel.open_evidence()
        else:
            app.nb.select(app.tab_tolerance)

    def inputs():
        return deepcopy((app._current_spec(),app._comp_state()))
    def run():
        try:
            spec,network=inputs()
            signature=repr((spec,network))
            percent=float(amount.get())
            mode=selector.current()
        except (ValueError,TypeError,tk.TclError) as exc:
            render([('请核对设计输入及百分数。'+str(exc),'warn')])
            return
        mailbox=queue.Queue()
        def work():
            try:
                result=(capacitor_trial(spec,percent,stop.is_set) if mode==0 else
                        compensation_trial(spec,network,percent,stop.is_set,preferred=mode==2))
                mailbox.put((list(_trial_lines(result)),result))
            except Exception as exc:
                mailbox.put(([('试算待复核','warn'),(str(exc),'')],None))
        def poll():
            if stop.is_set():
                return
            try:
                lines,result=mailbox.get_nowait()
            except queue.Empty:
                window.after(80,poll)
                return
            for control in (review,start,amount,selector):
                control.state(['!disabled'])
            try:
                changed=app._closing or signature!=repr(inputs())
            except Exception:
                changed=True
            if changed:
                render([('工程已更改，旧试算已作废。请重新试算。','warn')])
            else:
                if result and 'parts' in result:
                    target.update(network=result,signature=signature)
                    bias_button.state(['!disabled'])
                changed_item='反馈路有效容量' if mode==0 else '光耦 CTR'
                render([(f"仅试算　·　{changed_item} 调至原值的 {percent:g}%　·　原工程未更改",'title')]+lines)
        bias_button.state(['disabled'])
        for control in (review,start,amount,selector):
            control.state(['disabled'])
        render([('正在按相同硬件复算两个端点…','title'),('关闭窗口可取消。','hint')])
        threading.Thread(target=work,daemon=True).start()
        window.after(80,poll)

    compact=('Microsoft YaHei UI',-19)
    review=ttk.Button(bar,text='当前风险',command=overview)
    review.pack(side='left',padx=(0,10))
    selector=ttk.Combobox(bar,values=('反馈路有效容量','光耦 CTR','标准阻容与光耦 CTR'),width=20,state='readonly',font=compact)
    selector.pack(side='left')
    selector.current(0)
    amount=ttk.Entry(bar,width=6,font=compact)
    amount.insert(0,'90')
    amount.pack(side='left',padx=(8,2))
    ttk.Label(bar,text='% 原值',font=compact).pack(side='left')
    start=ttk.Button(bar,text='试算并对比',command=run)
    start.pack(side='left',padx=10)
    footer=ttk.Frame(window,padding=10)
    footer.grid(row=2,column=0,sticky='ew')
    for label,act in [('仿真配置','setting'),('首项证据','metric'),('硬件容差','boundary')]:
        ttk.Button(footer,text=label,width=-1,command=lambda dest=act:jump(dest)).pack(side='left',padx=6)
    def bias():
        try:
            unchanged=repr(inputs())==target.get('signature')
        except (ValueError,TypeError,tk.TclError):
            unchanged=False
        if not unchanged:
            render([('工程已更改，请重新试算光耦。','warn')])
            return
        _bias_dialog(window,target['network'])
    bias_button=ttk.Button(footer,text='光耦偏置',command=bias,width=-1)
    bias_button.pack(side='left',padx=6)
    ttk.Button(footer,text='关闭',width=-1,command=window.destroy).pack(side='right')
    overview()
    return window
