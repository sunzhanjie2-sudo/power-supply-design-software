"""Desktop editor for staged, portable device tables. Tk stays on the UI thread."""
from copy import deepcopy
import csv
from hashlib import sha256
from pathlib import Path
from queue import Queue, Empty
from threading import Event, Thread
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

import numpy as np

import device_lut as lut
from device_lut_models import active, targets, part_group
import vendor_library as vendor

FONT=('Microsoft YaHei UI',10)
BOLD=(*FONT,'bold')
INK='#112C48'
TEAL='#00776E'
BLUE='#185BB4'
BG='#F1F5FA'
WHITE='#FFFFFF'
HINTS={
    'rds':'导通电阻按周期电流平方加权。P 沟道填写电压和电流的绝对值。',
    'vf':'使用正向电流波形逐点计算 If × Vf。零电流不耗能。工作点和换流继续使用原压降。',
    'eon':'只导入含 Eoss、未含二极管恢复损耗的开通能量。总栅阻含驱动、外部和内部电阻。需停用 Coss 表。',
    'eoff':'只导入关断耗散能量。总栅阻含驱动、外部和内部电阻。请核对换流回路和测试条件。',
    'coss':'栅压取 0 V，沿漏源电压从零积分求 Eoss。QR 计算至谷底残压。需停用 Eon 表。',
    'crss':'仅查关断点 Crss，栅压取 0 V。米勒电荷仍由栅电荷模型给出。',
    'ciss':'仅查关断点 Ciss，栅压取 0 V。栅极驱动损耗仍沿用 Qg。',
    'qrr':'取关断前正向样本、反向电压和指定换流斜率。恢复损耗按每周期一次估计。',
    'cap':'按端电压、温度与开关基频求等效容量。保留 ESL。请先停用本颗电容的阻抗曲线。',
    'esr':'按端电压、温度与开关基频求等效 ESR。频谱逐次查值请使用阻抗曲线。',
    'ind':'外购电感按平均电流幅值、温度和开关基频求电感量。饱和额定值另行核对。',
}


def _label(parent,text,**options):
    return tk.Label(parent,text=text,**dict(dict(font=FONT,bg=parent.cget('bg'),fg=INK,anchor='w',
        justify='left',bd=0),**options))


def _button(parent,text,command,primary=False):
    return ttk.Button(parent,text=text,command=command,style='GridMain.TButton' if primary else 'Grid.TButton')


def _entry(parent,value,readonly=False):
    field=ttk.Entry(parent,width=10,font=FONT)
    field.insert(0,str(value))
    if readonly:
        field.state(['readonly'])
    return field


def _window(parent,title):
    top=tk.Toplevel(parent,bg=WHITE)
    top.title(title)
    top.transient(parent)
    top.grab_set()
    return top


def open_editor(app,ref=None,parent=None):
    host=parent or app.root
    try:
        params=app.get_params(check_curve_sources=False)
        positions=targets(params)
    except Exception as exc:
        messagebox.showerror('请先检查器件输入',str(exc),parent=host)
        return None
    return Editor(host,app,params,positions,ref)


class Editor(tk.Toplevel):
    def __init__(self,host,app,params,positions,ref):
        super().__init__(host,bg=BG)
        self.title('多维模型与特性库')
        self.transient(host)
        self.previous_grab=self.grab_current()
        self.app,self.params,self.positions=app,params,positions
        self.bank=deepcopy(app._device_luts)
        self.key=None
        self.pending=None
        self.cancelled=None
        self.axes=[]
        self.protocol('WM_DELETE_WINDOW',self.close)
        self.bind('<Escape>',lambda event:self.close() if event.widget.winfo_toplevel()==self else None)
        self.bind('<Destroy>',self._closed,add='+')
        style=ttk.Style(self)
        for name,bg,fg in [('Grid.TButton','#E5EEF9',INK),('GridMain.TButton',BLUE,WHITE)]:
            style.configure(name,font=BOLD,padding=(7,6),background=bg,foreground=fg)
            style.map(name,background=[('active',TEAL)],foreground=[('active',WHITE),('disabled','#8799AE')])
        style.configure('Grid.Treeview',font=FONT,rowheight=round(self.winfo_fpixels('21p')))
        style.configure('Grid.Treeview.Heading',font=BOLD)
        top=tk.Frame(self,bg=INK,padx=16,pady=11)
        top.pack(fill='x')
        _label(top,'多维模型与特性库',font=('Microsoft YaHei UI',14,'bold'),fg=WHITE).pack(side='left')
        _button(top,'导入说明',self.guide).pack(side='right')
        _label(top,'按位号使用  ·  按料号复用',fg='#BAE9EE').pack(side='right',padx=12)
        footer=tk.Frame(self,bg=WHITE,padx=12,pady=10)
        footer.pack(side='bottom',fill='x')
        self.action=_button(footer,'应用并入库',self.apply,True)
        self.action.pack(side='right')
        _button(footer,'关闭',self.close).pack(side='right',padx=7)
        self.disable=_button(footer,'停用本项',self.deactivate)
        self.disable.pack(side='right')
        self.note=_label(footer,'',fg=TEAL,wraplength=520)
        self.note.pack(side='left',fill='x',expand=True)
        self.note.bind('<Configure>',lambda e:self.note.configure(wraplength=max(120,e.width-10)))
        body=tk.Frame(self,bg=BG,padx=12,pady=10)
        body.pack(fill='both',expand=True)
        body.rowconfigure(0,weight=1)
        body.columnconfigure(1,weight=1)
        left=tk.Frame(body,bg=WHITE)
        left.grid(row=0,column=0,sticky='ns',padx=(0,10))
        self.tree=ttk.Treeview(left,columns=('part','status'),show='headings',selectmode='browse',
                               height=9,style='Grid.Treeview')
        self.tree.heading('part',text='位号与特性')
        self.tree.heading('status',text='项目状态')
        scale=min(1.5,self.winfo_fpixels('1i')/96)
        self.tree.column('part',width=round(185*scale),minwidth=120)
        self.tree.column('status',width=round(78*scale),anchor='center',minwidth=55)
        self.tree.tag_configure('on',foreground=TEAL,font=BOLD)
        self.tree.tag_configure('old',foreground='#A34817')
        bar=ttk.Scrollbar(left,command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right',fill='y')
        self.tree.pack(fill='both',expand=True)
        self.tree.bind('<<TreeviewSelect>>',self.select)
        main=tk.Frame(body,bg=WHITE,padx=14,pady=10)
        main.grid(row=0,column=1,sticky='nsew')
        self.title_line=_label(main,'',font=('Microsoft YaHei UI',13,'bold'))
        self.title_line.pack(fill='x')
        self.help=_label(main,'',wraplength=630,fg='#445D72')
        self.help.pack(fill='x',pady=(4,8))
        self.help.bind('<Configure>',lambda e:self.help.configure(wraplength=max(180,e.width-5)))
        bar=tk.Frame(main,bg=WHITE)
        bar.pack(fill='x')
        self.inputs=[]
        for col,(text,cmd) in enumerate((('导入 CSV / Excel',self.import_file),('分条导入',self.traces),
                          ('本机模型库',self.reuse),('原厂提取',self.sweep))):
            btn=_button(bar,text,cmd)
            btn.grid(row=0,column=col,padx=2,sticky='ew')
            bar.columnconfigure(col,weight=1)
            self.inputs.append(btn)
        self.info=_label(main,'',fg=TEAL,font=BOLD,wraplength=620)
        self.info.pack(fill='x',pady=(10,3))
        self.info.bind('<Configure>',lambda e:self.info.configure(wraplength=max(180,e.width-4)))
        self.source=_label(main,'',fg='#486075',wraplength=620)
        self.source.pack(fill='x')
        self.source.bind('<Configure>',lambda e:self.source.configure(wraplength=max(180,e.width-4)))
        bottom=tk.Frame(main,bg=WHITE)
        bottom.pack(fill='x',side='bottom',pady=(6,0))
        self.export=_button(bottom,'导出数据',self.save_csv)
        self.export.pack(side='right')
        _button(bottom,'下载模板',lambda:self.save_csv(True)).pack(side='right',padx=5)
        self.temp=tk.StringVar(self,'25')
        self.slope=tk.StringVar(self,'')
        self.fields=tk.Frame(bottom,bg=WHITE)
        self.fields.pack(side='left',fill='x')
        _label(self.fields,'温度 / °C').grid(row=0,column=0)
        ttk.Entry(self.fields,textvariable=self.temp,font=FONT,width=7).grid(row=0,column=1,padx=5)
        self.slope_box=tk.Frame(self.fields,bg=WHITE)
        _label(self.slope_box,'换流 / (A/µs)').pack(side='left')
        ttk.Entry(self.slope_box,textvariable=self.slope,font=FONT,width=6).pack(side='left',padx=5)
        self.coords=tk.Frame(main,bg=WHITE)
        self.coords.pack(fill='x',pady=4)
        self.value=_label(main,'',fg=BLUE,font=BOLD)
        self.value.pack(fill='x')
        self.graph=tk.Canvas(main,bg=WHITE,highlightthickness=0,width=100,height=90)
        self.graph.pack(fill='both',expand=True)
        self.graph.bind('<Configure>',self.draw)
        self.temp.trace_add('write',lambda *_:self.draw())
        self.slope.trace_add('write',lambda *_:self.draw())
        self.geometry(f"{min(round(scale*1100),self.winfo_screenwidth()-40)}x{min(round(scale*690),self.winfo_screenheight()-90)}")
        self.minsize(min(self.winfo_screenwidth()-40,round(920*scale)),
                     min(self.winfo_screenheight()-90,round(585*scale)))
        self.available=[r+':'+k for r,ks in positions.items() for k in ks]
        self.refresh_tree()
        ref=part_group(params,ref)[0]
        initial=next((k for k in self.bank if k.startswith(str(ref)+':') and self.bank[k]['enabled']),None)
        initial=initial or next((k for k in self.available if k.startswith(str(ref)+':')),None) or self.available[0]
        self.tree.selection_set(initial)
        self.tree.see(initial)
        self.select()
        self.grab_set()

    def guide(self):
        messagebox.showinfo('多维模型 · '+self.prop.name,
            f"{self.ref}  ·  {HINTS[self.kind]}\n\n"
            "① 完整表格\n每行一个工况，使用 UTF-8 CSV 或单表 XLSX。首行列名和单位如下。\n"
            +', '.join(self.prop.header)+'\n\n'
            "② 分条导入\n每条曲线用两列 "+', '.join(self.prop.header[-2:])+"。"
            "依次填写 "+', '.join(self.prop.axes[:-1])+"。各条曲线须使用相同的横坐标。\n\n"
            "③ 原厂提取\n仅支持 MOS 导通电阻和二极管压降。核对本机 LTspice、模型端序和允许的扫描范围。\n\n"
            "④ 启用与核对\n试查曲线，设定温度后点「应用并入库」。试查点只供预览，计算时使用电路实际工况。"
            "每个坐标组合需有且只有一行。超出表格范围时，补充数据或点「停用本项」。保存工程后可离线复算。",
            parent=self)

    def refresh_tree(self):
        for key in list(dict.fromkeys(self.available+list(self.bank))):
            ref,kind=key.split(':')
            row=self.bank.get(key)
            enabled=row and row['enabled']
            tag='old' if key not in self.available else 'on' if enabled else ''
            values=(ref+'  '+lut.PROPS[kind].name.split('（')[0],
                    ('单工况' if row.get('preset')=='curve' else '已启用') if enabled else '已保存' if row else '未绑定')
            if self.tree.exists(key):
                self.tree.item(key,values=values,tags=(tag,))
            else:
                self.tree.insert('','end',iid=key,values=values,tags=(tag,))

    def select(self,event=None):
        selection=self.tree.selection()
        if not selection or self.key==selection[0]:
            return
        if self.cancelled is not None:
            self.tree.selection_set(self.key)
            return
        if self.pending and not messagebox.askyesno('尚未应用','切换计算项会放弃这次导入，继续吗？',parent=self):
            self.tree.selection_set(self.key)
            return
        self.table=None
        self.key=selection[0]
        self.ref,self.kind=self.key.split(':')
        self.prop=lut.PROPS[self.kind]
        self.bom=(self.params.get('component_management') or {}).get('items',{}).get(self.ref,{})
        self.current=self.bank.get(self.key)
        self.pending=None
        self.title_line.configure(text=self.ref+'  ·  '+self.prop.name+'    '+str(self.bom.get('model') or ''))
        group='整桥共用。' if self.params['topology']=='LLC' and self.ref in ('Q1','D1') else ''
        self.help.configure(text=group+HINTS[self.kind])
        if self.kind=='qrr':
            self.slope_box.grid(row=0,column=2)
        else:
            self.slope_box.grid_remove()
        self.slope.set(str((self.current or {}).get('slope','')))
        self.preview((self.current or {}).get('table'))

    def preview(self,table):
        self.table=table
        self.axes=[]
        for child in self.coords.winfo_children():
            child.destroy()
        for i in range(5):
            self.coords.columnconfigure(i,weight=0)
        stale=self.key not in self.available
        for j,button in enumerate(self.inputs):
            button.state(['disabled'] if stale or (j==3 and self.kind not in ('rds','vf')) else ['!disabled'])
        self.disable.state(['!disabled'] if self.current and self.current['enabled'] else ['disabled'])
        self.export.state(['!disabled'] if table else ['disabled'])
        self.action.state(['!disabled'] if table and not stale else ['disabled'])
        if stale:
            self.note.configure(text='当前拓扑未使用此位号，请停用旧绑定。')
        elif self.pending:
            self.note.configure(text='预览中，应用后才会改变本工程。')
        elif self.current and self.current['enabled'] and self.current.get('preset')=='curve':
            self.note.configure(text='当前计算只用 25 °C 曲线。下方预览整表，应用将切换此项到多维特性。')
        else:
            self.note.configure(text='图中可试查不同工况。温度和换流斜率随工程保存。')
        if not table:
            self.info.configure(text='表头与单位')
            self.source.configure(text=', '.join(self.prop.header))
            self.value.configure(text='每行一个工况，须覆盖各坐标取值的全部组合。',fg=BLUE)
            self.draw()
            return
        self.info.configure(text=f"{table['manufacturer']}  ·  {table['model']}  ·  {table['version']}  ·  {table['source']}  ·  {len(table['values'])} 点")
        self.source.configure(text=table['evidence'][:125]+('…' if len(table['evidence'])>125 else ''))
        lower,upper=table['axes'][0][0],table['axes'][0][-1]
        temp=next((b['temperature_C'] for k,b in self.bank.items()
                   if b['enabled'] and k.startswith(self.ref+':')), (self.current or {}).get('temperature_C',25.))
        self.temp.set(f'{min(upper,max(lower,temp)):g}')
        for col,(key,a) in enumerate(zip(self.prop.axes[1:],table['axes'][1:])):
            self.coords.columnconfigure(col,weight=1,uniform='coords')
            _label(self.coords,lut.LABELS[key]).grid(row=0,column=col,sticky='ew',padx=2)
            default=a[len(a)//2]
            if key=='Vgs_V' and self.kind not in ('ciss','crss','coss'):
                default=abs(self.params.get('Vgs',default))
            if key=='di_dt_A_us':
                if not self.slope.get():
                    self.slope.set(str(default))
                var=self.slope
            else:
                var=tk.StringVar(self,str(default))
            entry=ttk.Combobox(self.coords,width=7,font=FONT,textvariable=var,values=[str(v) for v in a[:300]])
            entry.grid(row=1,column=col,sticky='ew',padx=2)
            _label(self.coords,f'{a[0]:.5g}～{a[-1]:.5g}',fg='#506379').grid(row=2,column=col,sticky='ew',padx=2)
            entry.bind('<<ComboboxSelected>>',self.draw)
            entry.bind('<KeyRelease>',self.draw)
            for event in ('<MouseWheel>','<Button-4>','<Button-5>'):
                entry.bind(event,lambda _:'break')
            self.axes.append(var)
        self.draw()

    def draw(self,event=None):
        c=self.graph
        c.delete('all')
        w,h=c.winfo_width(),c.winfo_height()
        if not getattr(self,'table',None):
            if not self.key or w<100:
                return
            c.create_text(w/2,h/2,text='选择已有数据，或从原厂模型提取' if self.kind in ('rds','vf')
                          else '导入一张特性表，或为每条曲线标明工况',fill='#506379',font=FONT,width=w-10)
            return
        if len(self.axes)+1!=len(self.prop.axes):
            return
        t=self.table
        try:
            coords=[lut.number(v.get()) for v in [self.temp]+self.axes]
            y=lut.lookup(t,*coords)/self.prop.factor
            a=t['axes'][-1]
            x=np.array(a)
            z=lut.lookup(t,*coords[:-1],x)/self.prop.factor
            self.value.configure(text=f"试查  {self.prop.name}  {y:.6g} {self.prop.unit}     ·     温度范围 {t['axes'][0][0]:g}～{t['axes'][0][-1]:g} °C",fg=BLUE)
        except ValueError as exc:
            self.value.configure(text=str(exc)[:90],fg='#A73527')
            return
        if w<180 or h<90:
            return
        lo,hi=z.min(),z.max()
        padding=max((hi-lo)*.12,abs(hi)*.002,1e-10)
        y0,y1=max(0.,lo-padding),hi+padding
        def px(v):
            return 78+(v-x[0])/(x[-1]-x[0])*(w-105) if x[0]!=x[-1] else (w+50)/2
        def py(v):
            return h-34-(v-y0)/(y1-y0)*(h-62)
        for coord in np.linspace(y0,y1,4):
            yc=py(coord)
            c.create_line(78,yc,w-25,yc,fill='#DCE5EF')
            c.create_text(70,yc,text=f'{coord:.4g}',anchor='e',fill=INK,font=FONT)
        c.create_text(78,10,text=self.prop.column,anchor='w',fill=INK,font=FONT)
        c.create_text((w+50)/2,h-12,text=lut.LABELS[self.prop.axes[-1]],fill=INK,font=FONT)
        c.create_text(78,h-12,text=f'{x[0]:.5g}',anchor='w',fill=INK,font=FONT)
        c.create_text(w-25,h-12,text=f'{x[-1]:.5g}',anchor='e',fill=INK,font=FONT)
        if len(x)>1:
            idx=np.linspace(0,len(x)-1,min(len(x),1400),dtype=int)
            c.create_line(*[a for j in idx for a in (px(x[j]),py(z[j]))],fill=BLUE,width=2)
        if len(x)<90:
            for u,v in zip(x,z):
                xx,yy=px(u),py(v)
                c.create_oval(xx-3,yy-3,xx+3,yy+3,fill=BLUE,outline='')
        xx,yy=px(coords[-1]),py(y)
        c.create_line(xx,yy,xx,h-34,fill=TEAL,dash=(4,2))
        c.create_oval(xx-6,yy-6,xx+6,yy+6,fill=TEAL,outline=WHITE,width=2)

    def stage(self,table):
        self.pending=table
        self.preview(table)

    def apply(self):
        try:
            b=lut.bind(self.table,lut.number(self.temp.get()),slope=self.slope.get() if self.kind=='qrr' else None)
            if self.current and 'preset' in self.current and not self.pending:
                b['preset']='multi'
            trial={**self.bank,self.key:b}
            changed=[k for k,v in trial.items() if k.startswith(self.ref+':') and v['enabled']
                     and v['temperature_C']!=b['temperature_C']]
            for k in changed:
                trial[k]=dict(trial[k],temperature_C=b['temperature_C'])
            active(dict(self.params,device_luts=trial))
            if changed and not messagebox.askyesno('统一器件温度',
                    f"{self.ref} 其余 {len(changed)} 项也将使用 {b['temperature_C']:g} °C。继续吗？",parent=self):
                return
            lut.store(b['table'])
        except Exception as exc:
            messagebox.showerror('未应用多维模型',str(exc),parent=self)
            return
        self.bank=trial
        self.publish('已启用并入库。请保存工程以保留绑定。')

    def deactivate(self):
        self.bank[self.key]['enabled']=False
        self.publish('已恢复原模型，已导入的数据仍随工程保留。')

    def publish(self,text):
        self.current=self.bank[self.key]
        self.pending=None
        self.app._device_luts=deepcopy(self.bank)
        self.app._curve_sources_changed()
        self.refresh_tree()
        self.preview(self.current['table'])
        self.note.configure(text=self.ref+' · '+text)

    def save_csv(self,template=False):
        path=filedialog.asksaveasfilename(parent=self,title='保存 CSV',filetypes=[('CSV','*.csv')],
            defaultextension='.csv',initialfile=self.ref+'_'+self.kind+('_模板' if template else '')+'.csv')
        if not path:
            return
        try:
            if template:
                with open(path,'w',newline='',encoding='utf-8-sig') as f:
                    csv.writer(f).writerow(self.prop.header)
            else:
                lut.write_csv(path,self.table)
        except Exception as exc:
            messagebox.showerror('未保存',str(exc),parent=self)

    def metadata(self,run,synthetic=False):
        sheet=_window(self,'为数据标明来源')
        entries={}
        for i,(key,label,default) in enumerate([('manufacturer','厂商',''),('model','完整料号',''),
                                                ('version','版本','1'),('source','数据来源','规格书')]):
            _label(sheet,label).grid(row=i,column=0,padx=12,pady=6,sticky='w')
            if key=='source':
                widget=ttk.Combobox(sheet,state='readonly',values=['规格书','实测','仿真','合成示例'],font=FONT)
                widget.current(3 if synthetic else 0)
                widget.bind('<MouseWheel>',lambda _:'break')
            else:
                widget=_entry(sheet,self.bom.get(key) or default)
            widget.grid(row=i,column=1,padx=10,pady=6,sticky='ew')
            entries[key]=widget
        def apply():
            try:
                table=run({k:w.get() for k,w in entries.items()})
                self.stage(table)
                sheet.destroy()
                self.grab_set()
            except Exception as exc:
                messagebox.showerror('未导入',str(exc),parent=sheet)
        _button(sheet,'校验并预览',apply,True).grid(row=4,columnspan=2,pady=12)
        sheet.protocol('WM_DELETE_WINDOW',lambda:(sheet.destroy(),self.grab_set()))

    def import_file(self):
        path=filedialog.askopenfilename(parent=self,title='载入完整特性表',filetypes=[('CSV / Excel','*.csv *.xlsx')])
        if path:
            self.metadata(lambda fields:lut.read_table(path,self.kind,**fields),
                          any(s in Path(path).name.lower() for s in ('合成','示例','synthetic')))

    def traces(self):
        rows=[]
        files=[]
        labels=self.prop.axes[:-1]
        while True:
            path=filedialog.askopenfilename(parent=self,title='选择单条曲线 · 表头 '+','.join(self.prop.header[-2:]),
                                           filetypes=[('CSV / Excel','*.csv *.xlsx')])
            if not path:
                return
            conditions=simpledialog.askstring('标明固定工况',Path(path).name+'\n按以下顺序输入工况，用英文逗号分隔\n'
                                            +', '.join(labels),parent=self)
            if not conditions:
                self.grab_set()
                return
            try:
                values=conditions.replace('，',',').split(',')
                if len(values)!=len(labels):
                    raise ValueError('需要 '+str(len(labels))+' 个条件')
                rows.extend(lut.read_rows(path,self.kind,dict(zip(labels,values))))
                files.append(Path(path).name)
            except Exception as exc:
                messagebox.showerror('曲线格式错误',str(exc),parent=self)
                return
            if not messagebox.askyesno('曲线分组',f'已有 {len(files)} 条曲线。继续添加下一条吗？',parent=self):
                break
        self.metadata(lambda fields:lut.build(self.kind,rows,evidence='分组曲线 · '+' / '.join(files),**fields),
                      any(s in name.lower() for name in files for s in ('合成','示例','synthetic')))

    def reuse(self):
        try:
            choices=list(lut.library(self.kind,self.bom.get('model') or ''))
        except Exception as exc:
            messagebox.showerror('模型库校验失败',str(exc),parent=self)
            return
        if not choices:
            messagebox.showinfo('本机模型库','本机还没有匹配该料号和计算项的特性表。请导入文件或提取原厂模型。',parent=self)
            return
        sheet=_window(self,'选择已入库的特性表')
        combo=ttk.Combobox(sheet,state='readonly',font=FONT,width=72,values=[
            f"{t['manufacturer']} · {t['model']} · {t['version']} · {t['source']} · {len(t['values'])} 点 · {lut.digest(t)[:8]}"
            for t in choices])
        combo.current(0)
        combo.bind('<MouseWheel>',lambda _:'break')
        combo.pack(padx=16,pady=14)
        def select():
            self.stage(choices[combo.current()])
            sheet.destroy()
            self.grab_set()
        _button(sheet,'载入预览',select,True).pack(pady=(0,14))
        sheet.protocol('WM_DELETE_WINDOW',lambda:(sheet.destroy(),self.grab_set()))

    def sweep(self):
        Sweep(self)

    def close(self):
        if self.pending and not messagebox.askyesno('尚未应用','放弃本次导入并关闭吗？',parent=self):
            return
        self.destroy()

    def _closed(self,event):
        if event.widget==self:
            if self.cancelled:
                self.cancelled.set()
            if self.previous_grab and self.previous_grab.winfo_exists():
                self.previous_grab.grab_set()


class Sweep(tk.Toplevel):
    """The worker receives only plain data, an event and a message queue."""
    def __init__(self,editor):
        super().__init__(editor,bg=WHITE)
        self.title('原厂特性提取 · LTspice 直流扫描')
        self.transient(editor)
        self.grab_set()
        self.editor=editor
        self.mos=editor.kind=='rds'
        self.models={k:v for k,v in vendor.catalog().items() if (v['kind']!='diode')==self.mos and vendor.available(v)}
        self.custom=[]
        self.stop_event=None
        self.protocol('WM_DELETE_WINDOW',self.close)
        box=tk.Frame(self,bg=WHITE,padx=16,pady=12)
        box.pack(fill='both',expand=True)
        box.columnconfigure(1,weight=1)
        _label(box,'强制电流，读取端电压',font=BOLD).grid(row=0,columnspan=2,sticky='w')
        _label(box,'温度使用 LTspice 的 .temp 设置。请确认模型支持温度变化且允许提取。'
               '填入正数幅值，多个工况用逗号分隔。',wraplength=540).grid(row=1,columnspan=2,pady=6,sticky='ew')
        _label(box,'本机原厂库').grid(row=2,column=0,sticky='w')
        self.pick=ttk.Combobox(box,state='readonly',font=FONT,width=48,values=list(self.models))
        self.pick.grid(row=2,column=1,sticky='ew',padx=6)
        self.pick.bind('<<ComboboxSelected>>',self.choose)
        self.add=_button(box,'选择其他独立模型或 ZIP…',self.select_file)
        self.add.grid(row=3,column=1,sticky='w',pady=5,padx=6)
        self.details=_label(box,'',wraplength=530,fg=TEAL)
        self.details.grid(row=4,columnspan=2,sticky='ew')
        self.manual=tk.Frame(box,bg=WHITE)
        self.manual.columnconfigure(1,weight=1)
        self.sub=ttk.Combobox(self.manual,state='readonly',font=FONT,width=37)
        self.channel=ttk.Combobox(self.manual,state='readonly',font=FONT,
                                  values=['nmos','pmos'] if self.mos else ['diode'])
        self.channel.current(0)
        self.fields={}
        for i,(key,title) in enumerate([('model','订货料号'),('manufacturer','制造商'),('source_url','厂家 HTTPS 来源'),
                                        ('pins','端子顺序 D G S' if self.mos else '端子顺序 A K')]):
            self.fields[key]=_entry(self.manual,editor.bom.get(key) or '')
            _label(self.manual,title).grid(row=i,column=0,sticky='w')
            self.fields[key].grid(row=i,column=1,sticky='ew',pady=2)
        for i,(title,widget) in enumerate([('模型声明',self.sub),('类型',self.channel)],4):
            _label(self.manual,title).grid(row=i,column=0,sticky='w')
            widget.grid(row=i,column=1,sticky='ew',pady=2)
        self.temp=_entry(box,'25, 75, 125')
        currents='0.001, 0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 12'
        if not self.mos:
            currents='0.000001, 0.00001, 0.0001, '+currents
        elif editor.params.get('topology')=='BUCK':
            amps=editor.params['P_out']/editor.params['V_out']/max(1,editor.params.get('buck_phases',1))
            if amps>=10:
                currents+=', '+', '.join(str(n) for n in (15,18,21,24,27,30,36,45,60,80,100) if n<2*amps+5)
        self.current=_entry(box,currents)
        vgs=abs(editor.params['Vgs'])
        self.gates=_entry(box,', '.join(f'{x:g}' for x in sorted({vgs, .8*vgs} if vgs>=10 else {vgs})))
        for combo in (self.pick,self.sub,self.channel):
            combo.bind('<MouseWheel>',lambda _:'break')
        for i,(label,widget) in enumerate([('温度 / °C',self.temp),('电流 / A',self.current),('栅源电压 / V',self.gates)],6):
            if widget==self.gates and not self.mos:
                continue
            _label(box,label).grid(row=i,column=0,sticky='w')
            widget.grid(row=i,column=1,padx=6,pady=4,sticky='ew')
        self.note=_label(box,'核对料号与适用工况。扫描完成后可在上级窗口预览。',wraplength=540,fg=BLUE)
        self.note.grid(row=9,columnspan=2,sticky='ew',pady=10)
        self.go=_button(box,'开始扫描',self.start,True)
        self.go.grid(row=10,column=1,sticky='e')
        self.cancel=_button(box,'关闭',self.close)
        self.cancel.grid(row=10,column=0,sticky='w')
        part=(editor.bom.get('model') or '').casefold()
        self.pick.set(next((k for k in self.models if k.casefold()==part),''))
        self.choose()

    def choose(self,event=None):
        self.custom=[]
        self.manual.grid_remove()
        m=self.models.get(self.pick.get())
        self.details.configure(text=(f"{m['manufacturer']} · {m['subcircuit']} · {m['kind']} · {' / '.join(m['pins'])}"
                                     if m else '请选择已核对的原厂库或本地独立模型。'))
        self.go.state(['!disabled'] if m else ['disabled'])

    def select_file(self):
        path=filedialog.askopenfilename(parent=self,title='请选择可信的原厂文件',
                        filetypes=[('SPICE 与 ZIP','*.lib *.mod *.txt *.cir *.zip *.sp *.sub *.prm')])
        if not path:
            return
        try:
            choices=list(vendor.candidates(None,path,pin_count=3 if self.mos else 2))
            if not choices:
                raise ValueError('未找到匹配的独立明文子电路或二极管模型卡。其他格式请用兼容软件扫描后导入 CSV。')
        except Exception as exc:
            messagebox.showerror('模型未载入',str(exc),parent=self)
            return
        self.pick.set('')
        self.custom=choices
        self.sub.configure(values=[x[1]+' · '+x[0] for x in choices])
        self.sub.current(0)
        self.manual.grid(row=5,columnspan=2,sticky='ew',pady=5)
        self.details.configure(text='请对照厂家资料确认模型和端序，使用空格分隔。')
        self.go.state(['!disabled'])

    def start(self):
        if self.stop_event:
            return
        try:
            raw=None
            if self.custom:
                fields={k:e.get().strip() for k,e in self.fields.items()}
                _,sub,_,raw=self.custom[self.sub.current()]
                channel=self.channel.get()
                model=dict(part_number=fields['model'],manufacturer=fields['manufacturer'],
                    pins=fields['pins'].upper().replace('/',' ').split(),source_url=fields['source_url'],
                    subcircuit=sub,sha256=sha256(raw).hexdigest())
            else:
                name=self.pick.get()
                part=self.models[name]
                channel=part['kind']
                model=vendor.entry(name,part)
            expected=self.editor.bom.get('model') or ''
            if expected and expected.casefold()!=model['part_number'].casefold():
                raise ValueError('型号与 BOM 不一致，请选择 '+expected)
            def parse(entry):
                return [lut.number(s) for s in entry.get().replace('，',',').split(',')]
            args=(channel,parse(self.temp),parse(self.current),parse(self.gates) if self.mos else [])
        except Exception as exc:
            messagebox.showerror('请核对扫描参数',str(exc),parent=self)
            return
        self.go.state(['disabled'])
        self.add.state(['disabled'])
        self.cancel.configure(text='取消任务')
        for field in (self.pick,self.sub,self.channel,self.temp,self.current,self.gates,*self.fields.values()):
            field.state(['disabled'])
        self.stop_event=self.editor.cancelled=stop=Event()
        self.messages=q=Queue()
        self.note.configure(text='正在准备模型和扫描工况…')

        def worker():
            try:
                from tempfile import TemporaryDirectory
                from device_lut_spice import extract
                with TemporaryDirectory(prefix='pd_lut_') as directory:
                    if raw is not None:
                        path=Path(directory)/'device.lib'
                        path.write_bytes(raw)
                        model['path']=str(path)
                    data=extract(model,*args,cancelled=stop.is_set,progress=lambda text:q.put(('note',text)))
                q.put(('done',data))
            except Exception as exc:
                q.put(('error',str(exc)))
        Thread(target=worker,daemon=True).start()
        self.after(100,self.poll)

    def poll(self):
        try:
            status,data=self.messages.get_nowait()
        except Empty:
            self.after(100,self.poll)
            return
        if status=='note':
            self.note.configure(text=data)
            self.after(100,self.poll)
            return
        stopped=self.stop_event.is_set()
        self.editor.cancelled=self.stop_event=None
        if status=='error' and not stopped:
            self.go.state(['!disabled'])
            self.add.state(['!disabled'])
            self.cancel.configure(text='关闭')
            for field in (self.pick,self.sub,self.channel,self.temp,self.current,self.gates,*self.fields.values()):
                field.state(['!disabled'])
            self.note.configure(text='提取未完成，原数据保留。')
            messagebox.showerror('提取未完成',data,parent=self)
            return
        if not stopped:
            self.editor.stage(data)
        self.close()

    def close(self):
        if self.stop_event:
            self.stop_event.set()
            self.note.configure(text='正在取消扫描…')
            return
        self.destroy()
        self.editor.grab_set()
