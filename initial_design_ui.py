"""Desktop specification-to-design preview. All Tk access stays on the UI thread."""
import queue
import threading
import tkinter as tk
from tkinter import ttk

from design_engine.initial_design import describe, form_options, generate


LLC_BRIDGES = {'半桥': 1., '全桥': 2.}


def suggest_topology(low,high,out,isolated=False):
    """Only recommend a direction. The sizing engine verifies actual limits."""
    import math
    if not all(math.isfinite(x) and x>0 for x in (low,high,out)) or low>high:
        raise ValueError('请核对正的输入范围和输出电压。')
    if isolated:
        return 'FLYBACK','隔离单路可从定频反激开始。若采用谐振变换，可手动选择 LLC 并复核增益范围。'
    if low>out:
        return 'BUCK',f'最低输入 {low:g} V 高于输出 {out:g} V，优先核对 Buck 的压差和最大占空比。'
    if high<out:
        return 'BOOST',f'最高输入 {high:g} V 低于输出 {out:g} V，优先核对 Boost 的低线峰值电流。'
    return None,'输入覆盖目标电压，单一降压或升压方向不够。请另选非反相升降压方案，当前向导未接入该拓扑。'


def show(app, *, on_create=None):
    from calculation_scheduler import CalculationCancelled
    from scrollable_results import ScrollableResults
    source = None if on_create else app._topo_key()
    try:
        options = form_options(app._config_dict()) if source in ('BUCK','BOOST','FLYBACK','LLC') else form_options()
    except (ValueError, KeyError, tk.TclError):
        options = form_options()
        source = '未完整读取的原工程'
    win = tk.Toplevel(app.root)
    win.title('生成电源设计初版')
    win.transient(app.root.winfo_toplevel())
    win.grab_set()
    w,h=app.root.winfo_width(),app.root.winfo_height()
    width=min(max(910,w-60) if w>500 else 1100,1250,win.winfo_screenwidth()-55)
    height=min(max(580,h-85) if h>450 else 825,895,win.winfo_screenheight()-110)
    win.geometry(f'{width}x{height}')
    bar = ttk.Frame(win,padding=(12,8))
    bar.pack(side='bottom',fill='x')
    scroll_area=ScrollableResults(win)
    scroll_area.pack(fill='both',expand=True)
    panel = ttk.Frame(scroll_area.content,padding=(12,6))
    panel.pack(fill='both',expand=True)
    panel.columnconfigure(1,weight=1)
    panel.columnconfigure(3,weight=1)
    conclusion = tk.StringVar(win)
    ttk.Label(panel, textvariable=conclusion, style='ResultConclusion.TLabel', wraplength=620,
              justify='left').grid(row=0, columnspan=4, sticky='ew')
    advice=tk.StringVar(win)
    prompt=ttk.Label(panel,textvariable=advice,wraplength=width-70,justify='left',
                     font=('Microsoft YaHei UI',11),foreground='#15536d')
    prompt.grid(row=1,columnspan=4,sticky='ew',pady=(2,8))
    panel.bind('<Configure>',lambda event:prompt.configure(wraplength=max(300,event.width-50)),add='+')
    variants=options['variants']
    topology=tk.StringVar(win,options['topology'])
    mode=tk.StringVar(win)
    conduction=tk.StringVar(win)
    ttk.Label(panel,text='拓扑').grid(row=2,column=0,sticky='w')
    topology_box=ttk.Combobox(panel,textvariable=topology,values=list(variants),state='readonly',width=9)
    topology_box.grid(row=2,column=1,sticky='ew',padx=(0,10))
    controller_label = ttk.Label(panel,text='控制器参考')
    controller_label.grid(row=2,column=2,sticky='w')
    controller=ttk.Combobox(panel,textvariable=mode,state='readonly')
    controller.grid(row=2,column=3,sticky='ew')
    form=ttk.Frame(panel)
    form.grid(row=3,columnspan=4,sticky='ew',pady=4)
    form.columnconfigure(1,weight=1)
    form.columnconfigure(3,weight=1)
    entries = {}
    locks = {}
    ratio_widgets=[]
    lock_row = ttk.Frame(panel)
    lock_row.grid(row=4,columnspan=4,sticky='w',pady=5)
    names = dict(L='锁定 L',inductor_dcr='锁定 DCR',input_capacitors='锁定输入电容组',
                 output_capacitors='锁定输出电容组',rail_banks='锁定各路输出电容组',
                 llc_lr='锁定 Lr',llc_cr='锁定 Cr',llc_lm='锁定 Lm')
    output = tk.Text(panel,height=7,width=50,wrap='char',font=('Microsoft YaHei UI',11),state='disabled')
    output.grid(row=5,columnspan=4,sticky='nsew')
    scroll = ttk.Scrollbar(panel,orient='vertical',command=output.yview)
    scroll.grid(row=5,column=4,sticky='ns')
    output.configure(yscrollcommand=scroll.set)
    panel.rowconfigure(5,weight=1)
    mailbox = queue.Queue()
    stop = threading.Event()
    active_job = None
    candidate = None
    revision = 0

    def display(text):
        heading, _, details = text.partition('\n')
        conclusion.set(heading)
        output.configure(state='normal')
        output.delete('1.0','end')
        output.insert('1.0',details)
        output.configure(state='disabled')

    def invalidate(*_):
        nonlocal candidate,revision
        revision += 1
        if active_job is not None:
            active_job.set()
        candidate = None
        apply_button.state(['disabled'])
        display('规格有修改，待重新校核\n点击「生成并校核」更新预览。')

    def close():
        stop.set()
        win.destroy()

    def update_conduction(*_):
        for widget in ratio_widgets:
            if conduction.get()=='DCM': widget.grid_remove()
            else: widget.grid()
        invalidate()

    def switch_topology(*_):
        selected=topology.get()
        hint={'BUCK':'非隔离降压，输出须低于最低输入。','BOOST':'非隔离升压，输出须高于最高输入。',
              'FLYBACK':'隔离、需要多绕组时可选定频反激。','LLC':'隔离谐振变换，先选半桥或全桥，再校核增益范围。'}[selected]
        if on_create:
            prefix='采用后会建立独立单电源工程。'
        elif source not in variants:
            prefix=f'当前 {source} 暂不能直接生成初版。下方为独立的 {selected} 默认规格，采用会替换原单元。'
        elif source!=selected:
            prefix=f'{source} → {selected}。切换后显示新拓扑默认规格，采用会替换原单元。'
        else:
            prefix='已读取当前规格。采用后可从“自动设计”菜单撤回。'
        advice.set(prefix+' '+hint)
        choice=variants[selected]
        ratio_widgets.clear()
        for frame in (form,lock_row):
            for widget in frame.winfo_children():
                widget.destroy()
        entries.clear()
        locks.clear()
        controller.configure(values=list(choice['modes'].values()))
        controller_label.configure(text='控制方式' if selected=='LLC' else '控制器参考')
        mode.set(choice['modes'][choice['mode']])
        for i,(key,label,_,_) in enumerate(choice['fields']):
            row,col=divmod(i,2)
            col*=2
            caption=ttk.Label(form,text='原边桥式' if key=='bridge' else label)
            caption.grid(row=row,column=col,sticky='w',padx=(4,5),pady=3)
            v=choice['values'][key]
            if key=='bridge':
                bridge = next(label for label, value in LLC_BRIDGES.items() if value==v)
                entries[key]=tk.StringVar(win,bridge)
                editor=ttk.Combobox(form,textvariable=entries[key],values=tuple(LLC_BRIDGES),
                                    state='readonly',width=10)
            else:
                entries[key]=tk.StringVar(win,'' if v is None else f"{v:g}")
                editor=ttk.Entry(form,textvariable=entries[key],width=10,
                                 state='readonly' if key=='fs' and 'conduction' in choice else 'normal')
            editor.grid(row=row,column=col+1,sticky='ew')
            if key=='il_ratio' and 'conduction' in choice: ratio_widgets.extend((caption,editor))
            entries[key].trace_add('write',invalidate)
        if 'conduction' in choice:
            row=(len(choice['fields'])+1)//2
            ttk.Label(form,text='额定负载导通模式').grid(row=row,column=0,sticky='w')
            conduction.set(choice['conduction'])
            ttk.Combobox(form,textvariable=conduction,values=('CCM','DCM'),state='readonly',width=9).grid(row=row,column=1,sticky='w')
            ttk.Label(form,text=choice['hint'],wraplength=600).grid(row=row+1,columnspan=4,sticky='w')
        for index, key in enumerate(choice['locks']):
            locks[key]=tk.BooleanVar(win)
            lock = ttk.Checkbutton(lock_row,text=names[key],variable=locks[key])
            if selected=='LLC':
                row,col=divmod(index,3)
                lock.grid(row=row,column=col,sticky='w',padx=(0,9))
            else:
                lock.pack(side='left')
            locks[key].trace_add('write',invalidate)

    def apply():
        if candidate is not None:
            if on_create:
                if on_create(candidate):
                    close()
                return
            if hasattr(app,'_remember_design'):
                app._remember_design()
            app._apply_config(candidate)
            app._geometry_source=app._report_source_name=None
            app.request_update()
            app.status_var.set(f"已采用 {candidate['topology']} 初版。可从自动设计菜单撤回。")
            close()

    def start():
        nonlocal candidate,active_job
        candidate = None
        apply_button.state(['disabled'])
        try:
            choice=variants[topology.get()]
            def value(k, scale):
                text = entries[k].get().strip()
                if not text:
                    return None
                return (LLC_BRIDGES[text] if k=='bridge' else float(text)) * scale

            request = {k:value(k, scale)
                       for k,_,scale,_ in choice['fields']
                       if not (k=='il_ratio' and 'conduction' in choice and conduction.get()=='DCM')}
            request.update(topology=topology.get(),control_mode=next(k for k,v in choice['modes'].items() if v==mode.get()),
                           locked={k:choice['locks'][k] for k,v in locks.items() if v.get()})
            if 'conduction' in choice:
                request.update(conduction=conduction.get(),windings=choice.get('windings',{}))
        except (ValueError, KeyError):
            display('规格待修正\n请填写有效数字。最小负载电流可留空。')
            return
        ticket = revision
        active_job = threading.Event()
        cancel_job = active_job
        generate_button.state(['disabled'])
        display('正在生成与校核…\n正在选取器件参数并复算各输入与负载工况。')
        def work():
            try:
                result = generate(request,cancelled=lambda:stop.is_set() or cancel_job.is_set())
                mailbox.put((result,describe(result)))
            except CalculationCancelled:
                mailbox.put((None,'规格有修改，待重新校核\n点击「生成并校核」更新预览。'))
            except Exception as exc:
                mailbox.put((None,'未能生成初版\n'+str(exc)))

        def poll():
            nonlocal candidate,active_job
            try:
                result,note = mailbox.get_nowait()
            except queue.Empty:
                if not stop.is_set():
                    win.after(65,poll)
                return
            generate_button.state(['!disabled'])
            active_job=None
            if ticket == revision:
                candidate = result
                display(note)
                scroll_area.canvas.yview_moveto(1)
                if result is not None:
                    apply_button.state(['!disabled'])
        threading.Thread(target=work,daemon=True).start()
        win.after(65,poll)

    def basis():
        from design_engine.sizing_basis import DOCUMENT
        from help_library import open_word
        open_word(DOCUMENT,'自动计算参数依据',win)
    ttk.Button(bar,text='查看选值依据',command=basis).pack(side='left')
    if on_create:
        def recommend(isolated):
            try:
                target,reason=suggest_topology(*(float(entries[k].get()) for k in ('vin_min','vin_max','vout')),
                                               isolated=isolated)
            except (ValueError,KeyError,OverflowError):
                advice.set('请先填写有效的最低输入、最高输入和输出端口电压。')
                return
            if target and target!=topology.get():
                common={k:v.get() for k,v in entries.items()
                        if k in ('vin_min','vin_max','vout','iout','imin','ripple','pm')}
                topology.set(target)
                for k,text in common.items():
                    if k in entries:
                        entries[k].set(text)
                reason+=' 已保留输入输出规格。请核对新拓扑的频率与控制方式。'
            advice.set(reason)
        menu=tk.Menu(bar,tearoff=False)
        menu.add_command(label='非隔离单路',command=lambda:recommend(False))
        menu.add_command(label='隔离单路',command=lambda:recommend(True))
        menu.add_command(label='隔离多路',command=lambda:advice.set(
            '多路反激需先配置反馈路、匝数和各路负载。请从首页打开三路反激副本，修改各路需求后再从自动设计生成初版。'))
        ttk.Menubutton(bar,text='推荐拓扑',menu=menu,width=8).pack(side='left',padx=6)
    ttk.Button(bar,text='关闭',command=close).pack(side='right')
    apply_button = ttk.Button(bar,text='采用此初版',command=apply,state='disabled')
    apply_button.pack(side='right',padx=5)
    generate_button = ttk.Button(bar,text='生成并校核',command=start)
    generate_button.pack(side='right')
    mode.trace_add('write',invalidate)
    conduction.trace_add('write',update_conduction)
    topology.trace_add('write',switch_topology)
    switch_topology()
    win.protocol('WM_DELETE_WINDOW',close)
    win.bind('<Escape>',lambda _e:close())
    display('待生成初版\n先核对输入电压、输出和负载范围，再生成初版。采用前不会改动当前工程。')
    return win
