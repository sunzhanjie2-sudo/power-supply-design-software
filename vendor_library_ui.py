"""The local supplier library, opened from the component table."""
import copy
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser
import zipfile

import vendor_library as bank


def _confirm(parent, name, part, choices):
    """No default acceptance for unknown files, aliases or pin orders."""
    sheet = tk.Toplevel(parent)
    sheet.title('确认厂家模型与端序')
    sheet.transient(parent)
    body = ttk.Frame(sheet, padding=18)
    body.pack(fill='both', expand=True)
    body.columnconfigure(0, weight=1)
    ttk.Label(body, text=part['manufacturer']+'  ·  '+name).grid(sticky='w')
    ttk.Label(body, wraplength=600, text='此文件没有匹配的预置摘要。请对照厂家的原始文件，确认所选声明对应该订货型号和器件类型。仅选择可信来源的独立 SPICE 文本。').grid(sticky='ew', pady=10)
    choices.sort(key=lambda c: (name.split('-')[0].casefold() not in c[1].casefold(), c[1]))
    select = ttk.Combobox(body, width=60, state='readonly', values=[
        f"{sub}  ·  {'.MODEL D' if kind=='vendor_diode_card' else '.SUBCKT'}  ·  {file}"
        for file, sub, kind, _ in choices])
    select.grid(sticky='ew')
    select.current(0)
    ttk.Label(body, text='按模型声明顺序填写端子，用空格分隔。MOS 用 D、G、S，二极管用 A、K。').grid(sticky='w', pady=(12,4))
    pins = ttk.Entry(body)
    pins.grid(sticky='ew')
    ok = tk.BooleanVar(sheet, False)
    result = []
    def save():
        if not ok.get():
            return
        _, sub, _, data = choices[select.current()]
        try:
            bank.install(name, data, sub, pins.get().upper().replace('/',' ').split(), confirmed=True)
        except (ValueError,OSError) as exc:
            messagebox.showerror('请核对模型', str(exc), parent=sheet)
            return
        result.append(True)
        sheet.destroy()
    def reset(event=None):
        ok.set(False)
        pins.delete(0,'end')
        if choices[select.current()][2]=='vendor_diode_card':
            pins.insert(0,'A K')
    select.bind('<<ComboboxSelected>>', reset)
    reset()
    ttk.Checkbutton(body, variable=ok, text='已核对厂家、完整型号、极性和端序，同意更新本机同型号的绑定。').grid(sticky='w', pady=12)
    actions = ttk.Frame(body)
    actions.grid(sticky='e')
    ttk.Button(actions, text='取消', command=sheet.destroy).pack(side='left')
    ttk.Button(actions, text='确认入库', command=save).pack(side='left', padx=6)
    sheet.grab_set()
    parent.wait_window(sheet)
    return bool(result)


def _case_line(case, ref):
    stats = case['devices'][ref]
    mos = ref.startswith('Q')
    peak = max(x['peak_A' if mos else 'forward_A'] for x in stats.values())
    voltage = max(0., max(x['max_V'] for x in stats.values()))
    later = max(0., max(x['later_max_V'] for x in stats.values()))
    v, i = ('VDS（按沟道极性）', '|ID|') if mos else ('VR', 'IF')
    phases = f' · {len(stats)} 相取最大' if len(stats)>1 else ''
    return (f"{case['voltage']:g} V  ·  {case['end_s']*1e6:.4g} µs  ·  "
            f"{v} 峰值 {voltage:.4g} V（后半窗 {later:.4g} V） ·  {i} 峰值 {peak:.4g} A{phases}")


class Library(tk.Toplevel):
    def __init__(self, manager):
        super().__init__(manager)
        self.manager = manager
        self.transient(manager.winfo_toplevel())
        self.title('原厂器件模型库 · MOS 与二极管')
        self.geometry(f'{min(1180,self.winfo_screenwidth()-40)}x{min(750,self.winfo_screenheight()-100)}')
        self.minsize(720, 490)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.busy = self.closing = False
        self.all_parts = tk.BooleanVar(self, False)
        self.note = tk.StringVar(self, '选择位号查看模型、端序和验证工况。')
        main = ttk.Frame(self, padding=12)
        main.pack(fill='both', expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(2, weight=3)
        main.rowconfigure(3, weight=1)
        top = ttk.Frame(main)
        top.grid(row=0,column=0,sticky='ew')
        self.summary = ttk.Label(top, style='ResultConclusion.TLabel')
        self.summary.pack(side='left', fill='x', expand=True)
        ttk.Checkbutton(top, text='全部型号', variable=self.all_parts, command=self.reload).pack(side='right')
        ttk.Button(top, text='刷新工程', command=self.reload).pack(side='right',padx=8)
        ttk.Label(main, text='L4 仅覆盖当前模型的短时开关验证。常规仿真、设计计算与验收沿用工程设置。',
                  style='Muted.TLabel').grid(row=1,column=0,sticky='w',pady=7)
        box = ttk.Frame(main)
        box.grid(row=2,column=0,sticky='nsew')
        box.columnconfigure(0,weight=1)
        box.rowconfigure(0,weight=1)
        cols = ('位号','订货型号','状态','器件','制造商','模型声明')
        self.tree = tree = ttk.Treeview(box, columns=cols, show='headings', selectmode='browse', height=8)
        for key, width in zip(cols,(86,196,180,90,202,200)):
            tree.heading(key,text=key,anchor='w')
            tree.column(key,width=width,minwidth=width,anchor='w')
        tree.tag_configure('verified', foreground='#006957', background='#e5f6f1')
        tree.tag_configure('review', foreground='#9f331f', background='#fff0e6')
        tree.tag_configure('missing', foreground='#99520b')
        tree.grid(row=0,column=0,sticky='nsew')
        for axis,row,col,orient,stick in (('y',0,1,'vertical','ns'),('x',1,0,'horizontal','ew')):
            scroll = ttk.Scrollbar(box,orient=orient,command=getattr(tree,axis+'view'))
            scroll.grid(row=row,column=col,sticky=stick)
            tree.configure(**{axis+'scrollcommand':scroll.set})
        tree.bind('<<TreeviewSelect>>',self.detail)
        area = ttk.Frame(main)
        area.grid(row=3,column=0,sticky='nsew',pady=8)
        self.text = tk.Text(area, wrap='char',font=('Microsoft YaHei UI',10),height=7,relief='flat',
                            padx=10,pady=6,bg='#f1f6fc',fg='#142d48')
        bar = ttk.Scrollbar(area,command=self.text.yview)
        self.text.configure(yscrollcommand=bar.set)
        bar.pack(side='right',fill='y')
        self.text.pack(side='left',fill='both',expand=True)
        note = ttk.Label(main,textvariable=self.note,justify='left')
        note.grid(row=4,column=0,sticky='ew',pady=(0,8))
        main.bind('<Configure>',lambda e:note.configure(wraplength=max(250,e.width-12)))
        actions = ttk.Frame(main)
        actions.grid(row=5,column=0,sticky='ew')
        self.link = ttk.Button(actions,text='原厂来源 ↗',command=self.source)
        self.importer = ttk.Button(actions,text='导入原厂文件…',command=self.import_model)
        self.run = ttk.Button(actions,text='验证当前工程两端…',command=self.start)
        self.cancel = ttk.Button(actions,text='取消验证',state='disabled',command=self.stop)
        for button in (self.link,self.importer,self.run,self.cancel):
            button.pack(side='left',padx=(0,6))
        ttk.Button(actions,text='关闭',command=self.close).pack(side='right')
        self.reload()

    def reload(self):
        try:
            self.params = self.manager.context()[0]
            self.matches = bank.positions(self.params)
            self.saved = bank.proof(self.params,matches=self.matches)
        except (ValueError,OSError) as exc:
            self.params,self.matches,self.saved = {},{},{}
            self.note.set('请核对工程参数。'+str(exc))
        self.parts = bank.catalog()
        self.reviews = bank.voltage_reviews(self.params,self.saved)
        all_parts = self.all_parts.get()
        old = self.tree.focus()
        self.tree.delete(*self.tree.get_children())
        self.entries = {}
        if all_parts:
            for name, part in self.parts.items():
                ready = bank.available(part)
                self.entries[name] = ('',name,part,'已入库' if ready else (
                    '文件缺失或已变' if part.get('sha256') else '待补原厂文件'),ready)
        else:
            for ref,x in self.matches.items():
                self.entries[ref] = (ref,x['model'],x['part'],x['status'],x['ready'])
        ready_count = sum(v[-1] for v in self.entries.values())
        summary = '全部型号' if all_parts else '当前工程'
        summary += f'  ·  已入库 {ready_count}/{len(self.entries)}'
        if not all_parts:
            summary += f'  ·  L4 复核 {ready_count if self.saved else 0} 个位号'
            if self.reviews:
                summary += f'  ·  电压待复核 {len(self.reviews)}'
        self.summary.configure(text=summary)
        for key,(ref,name,part,status,ready) in self.entries.items():
            part = part or {}
            verified = bool(ref and self.saved and ready)
            kind = {'nmos':'N-MOS','pmos':'P-MOS','diode':'二极管'}.get(part.get('kind'),'—')
            if verified:
                status = 'L4 · 电压待复核' if ref in self.reviews else 'L4 · 短时验证'
            tag = 'review' if ref in self.reviews else 'verified' if verified else 'ready' if ready else 'missing'
            self.tree.insert('', 'end', iid=key, values=(ref or '—',name or '待填写',status,
                kind,part.get('manufacturer','—'),part.get('subcircuit','—')),tags=(tag,))
        if self.entries:
            key = next((k for k in (old,self.manager.current) if k in self.entries),next(iter(self.entries)))
            self.tree.focus(key)
            self.tree.selection_set(key)
            self.tree.see(key)
        self.detail()

    def detail(self, event=None):
        ref,name,part,_,ready = self.entries.get(self.tree.focus(),('',None,None,None,False))
        self.link.configure(state='normal' if part else 'disabled')
        self.importer.configure(state='normal' if part and not self.busy else 'disabled')
        can_run = (not self.busy and any(m['ready'] for m in self.matches.values())
                   and not (self.params.get('parasitic_config') or {}).get('vendor_models'))
        self.run.configure(state='normal' if can_run else 'disabled')
        lines = [self.reviews[ref]] if ref in self.reviews else []
        if part:
            lines.append(f"{name}  ·  端序 {' / '.join(part['pins'])}  ·  {part['note']}")
            if self.saved and ref and ready:
                cases = self.saved['cases']
                lines.append('27 °C  ·  '+cases[0]['scope']+'。峰值含初值和开关尖峰，仅供核对激励。')
                lines.extend(_case_line(c,ref) for c in cases)
            elif ref and ready:
                lines.append('当前工程尚无匹配的两端记录。点击「验证当前工程两端」可生成新记录。')
            if part.get('sha256'):
                lines.append('SHA-256  '+part['sha256'])
            lines.append('来源  '+part['source_url'])
        else:
            lines.append('请在 BOM 中核对制造商与完整订货型号。可切换到全部型号查看已支持的器件。')
        if (self.params.get('parasitic_config') or {}).get('vendor_models'):
            lines.append('本工程已有独立模型绑定，请使用原开关应力复核，或在副本中解除绑定后使用统一库。')
        lines.append('本机模型目录  '+str(bank.directory()))
        self.text.configure(state='normal')
        self.text.delete('1.0','end')
        self.text.insert('end','\n'.join(lines))
        self.text.configure(state='disabled')

    def source(self):
        part = self.entries[self.tree.focus()][2]
        webbrowser.open(part['source_url'])

    def import_model(self):
        _,name,part,_,_ = self.entries[self.tree.focus()]
        path = filedialog.askopenfilename(parent=self,title='选择 '+name+' 原厂 SPICE 或 ZIP 文件',
                   filetypes=[('SPICE 与压缩包','*.lib *.mod *.txt *.cir *.zip *.sp *.sub *.prm'),('所有文件','*')])
        if not path:
            return
        try:
            choices = list(bank.candidates(name,path))
            if not choices:
                raise ValueError('未找到可用的独立模型。请核对文件是否加密、引用外部文件或端子数不同。')
            standard = bank._standard()[name]
            match = next((c for c in choices if c[1]==standard.get('subcircuit')
                          and bank._hash(c[3])==standard.get('sha256')),None)
            if match and not part.get('local'):
                bank.install(name,match[3],match[1],standard['pins'])
            elif not _confirm(self,name,part,choices):
                return
            self.note.set(name+' 已导入。切换到相应工程，运行两端验证后查看 L4。')
            self.refresh_design()
        except (ValueError,OSError,RuntimeError,zipfile.BadZipFile,NotImplementedError) as exc:
            messagebox.showerror('模型未导入',str(exc),parent=self)

    def refresh_design(self):
        self.reload()
        if self.params and not self.manager._stale:
            self.manager.refresh()
            if self.manager.on_library_change:
                self.manager.on_library_change()

    def start(self):
        if self.busy:
            return
        self.reload()
        if self.run.instate(['disabled']):
            return
        params = copy.deepcopy(self.params)
        dest = filedialog.askdirectory(parent=self,title='选择保存目录 · 包含本地原厂模型、网表、日志与 RAW')
        if not dest:
            return
        messages = self.messages = queue.SimpleQueue()
        stop = self.cancelled = threading.Event()
        self.busy = True
        self.cancel.configure(state='normal')
        self.detail()
        self.note.set('正在准备当前工程的独立验证目录…')
        def work():
            from calculation_scheduler import CalculationCancelled
            try:
                from vendor_validation import validate
                target = validate(params,dest,cancelled=stop.is_set,
                                  progress=lambda msg:messages.put(('progress',msg)))
                messages.put(('done','原厂模型复核已完成。记录保存在 '+str(target)))
            except CalculationCancelled:
                messages.put(('cancel','已取消本次验证。'))
            except Exception as exc:
                messages.put(('failed','本次验证未完成。'+str(exc)))
        threading.Thread(target=work,name='vendor-validation',daemon=True).start()
        self.after(120,self.poll)

    def poll(self):
        while True:
            try:
                event,text = self.messages.get_nowait()
            except queue.Empty:
                self.after(120,self.poll)
                return
            self.note.set(text)
            if event!='progress':
                self.busy = False
                self.cancel.configure(state='disabled')
                self.refresh_design()
                if self.closing:
                    self.destroy()
                return

    def stop(self):
        if self.busy:
            self.cancelled.set()
            self.note.set('正在停止本次验证…')
            self.cancel.configure(state='disabled')

    def close(self):
        if self.busy:
            self.closing = True
            self.stop()
        else:
            self.destroy()

    def destroy(self):
        if getattr(self,'busy',False):
            self.cancelled.set()
        super().destroy()
