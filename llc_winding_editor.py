"""Live winding cross-section and manufacturability on the LLC magnetics tab."""
import tkinter as tk
from tkinter import ttk

from llc_winding import STYLES, SLOTTED, proposed_layout
from winding_layout import assess_winding_window, transformer_windings


class WindingDialog(tk.Toplevel):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor=editor
        self.app=editor.app
        self.title('LLC 集成绕法设计')
        self.transient(editor.winfo_toplevel())
        self.columnconfigure(0,weight=1)
        self.rowconfigure(0,weight=1)
        from scrollable_results import ScrollableResults
        view=ScrollableResults(self)
        view.grid(row=0,column=0,sticky='nsew')
        body=view.content
        body.configure(padding=14)
        body.columnconfigure(1,weight=1)
        self.geometry(f'{min(790,max(340,self.winfo_screenwidth()-40))}x{min(710,max(245,self.winfo_screenheight()-90))}')
        self.status=ttk.Label(body,style='ResultConclusion.TLabel',wraplength=580)
        self.status.grid(row=0,column=0,columnspan=2,sticky='ew',pady=(0,10))
        ttk.Label(body,text='绕组结构').grid(row=1,column=0,sticky='w',padx=(0,14))
        saved=self.app._llc_winding_structure or {}
        self.choice=tk.StringVar(self,STYLES[saved.get('style','split')])
        ttk.Combobox(body,textvariable=self.choice,values=list(STYLES.values()),state='readonly',width=27).grid(row=1,column=1,sticky='ew')
        self.fields={}
        defaults=(('divider_m','轴向隔板厚度 / mm',saved.get('divider_m',.0008)*1e3),
                  ('left_fraction','左槽占可分配宽度 / %',saved.get('left_fraction',.5)*100),
                  ('primary_right_turns','与副边同槽的原边匝数',saved.get('primary_right_turns',max(1,int(self.app.get_param('Np') or 6)//6))))
        for i,(key,label,value) in enumerate(defaults,2):
            var=tk.StringVar(self,format(value,'.10g'))
            name=ttk.Label(body,text=label)
            entry=ttk.Entry(body,textvariable=var,width=12)
            name.grid(row=i,column=0,sticky='w',pady=3)
            entry.grid(row=i,column=1,sticky='w')
            self.fields[key]=(var,name,entry)
        self.canvas=tk.Canvas(body,height=190,width=520,bg='#f5f8fc',highlightthickness=1,highlightbackground='#d5e0ee')
        self.canvas.grid(row=5,column=0,columnspan=2,sticky='nsew',pady=10)
        self.details=ttk.Label(body,wraplength=560,justify='left',style='Muted.TLabel')
        self.details.grid(row=6,column=0,columnspan=2,sticky='ew')
        actions=ttk.Frame(self,padding=(8,5))
        actions.grid(row=1,column=0,sticky='e')
        ttk.Button(actions,text='取消',command=self.destroy).pack(side='left',padx=6)
        self.apply_button=ttk.Button(actions,text='采用绕法并重新计算',command=self.apply)
        self.apply_button.pack(side='left')
        self.layout=self.candidate=self.job=None
        for var in [self.choice]+[item[0] for item in self.fields.values()]:
            var.trace_add('write',self.schedule)
        self.canvas.bind('<Configure>',lambda _e:self.draw())
        def wrap(event):
            width=max(170,event.width-32)
            if int(self.status.cget('wraplength'))!=width:
                self.status.configure(wraplength=width)
                self.details.configure(wraplength=width)
        body.bind('<Configure>',wrap)
        self.bind('<Escape>',lambda _e:self.destroy())
        self.grab_set()
        self.refresh()

    def schedule(self,*_):
        if self.job:
            self.after_cancel(self.job)
        self.candidate=None
        self.apply_button.state(['disabled'])
        self.job=self.after(120,self.refresh)

    def destroy(self):
        if self.job:
            self.after_cancel(self.job)
            self.job=None
        super().destroy()

    def wires(self):
        wires=[]
        for key,turns,side in (('P','Np','p'),('OUT1','Ns','s')):
            row=dict(id=key,name=key,turns=self.app.get_param(turns),strands=self.app.get_param('n_strand_'+side),
                     bare_diameter=self.app.get_param('d_wire_'+side),parallel_wires=self.app.get_param('parallel_wires_'+side))
            wires.append(row)
        if all(row[k]>0 for row in wires for k in ('turns','strands','bare_diameter')):
            return wires
        latest=self.app._last or {}
        if self.app._snapshot_valid and latest.get('p')==self.app.get_params():
            resolved=transformer_windings(latest['res'])
            if resolved:
                return resolved
        raise ValueError('当前匝数或线径使用自动选值，请先完成本工况设计计算，再预览绕法')

    def refresh(self):
        if self.job:
            self.after_cancel(self.job)
            self.job=None
        style=next(k for k,v in STYLES.items() if v==self.choice.get())
        spec={'style':style}
        self.candidate=self.layout=None
        try:
            for key,(var,name,entry) in self.fields.items():
                shown=style in SLOTTED and (key!='primary_right_turns' or style=='partial')
                if shown:
                    name.grid(); entry.grid()
                else:
                    name.grid_remove(); entry.grid_remove()
            if style in SLOTTED:
                spec.update(divider_m=float(self.fields['divider_m'][0].get())/1000,
                            left_fraction=float(self.fields['left_fraction'][0].get())/100)
            if style=='partial':
                spec['primary_right_turns']=int(self.fields['primary_right_turns'][0].get())
            current=self.app._winding_config()['winding_config']
            wires=self.wires()
            if spec==current.get('llc_winding'):
                cfg,layout=current,assess_winding_window(wires,current)
            else:
                cfg,layout=proposed_layout(wires,current,spec)
            self.layout=layout
            if not layout.get('fits'):
                raise ValueError(next(iter(layout['warnings']),'请核对窗口尺寸'))
            self.candidate=cfg
            p,s=(next(w for w in wires if w['id']==key) for key in ('P','OUT1'))
            self.status.configure(text=f"窗口可容纳 · 原边 {p['turns']:g} 匝 / 副边 {s['turns']:g} 匝 · 径向余量 {layout['height_margin']*1e3:.3g} mm")
            from llc_magnetic_model import describe_layout
            from winding_length import resolve_winding_lengths
            name=self.app.get_param('core_choice')
            lengths=resolve_winding_lengths(name,{'MLT':0.},wires,cfg)['windings']
            mlt=(lengths['P']['mlt_m']+lengths['OUT1']['mlt_m'])/2
            estimate=describe_layout(layout,p['turns']/s['turns'],mlt) if mlt>0 else None
            note=(f"{estimate['sequence']}\n等安匝反接电感约 {estimate['energy_H']*1e6:.3g} µH（二维窗口初估）。" if estimate else '')
            note+=f"谐振腔目标 Lr 为 {self.app.get_param('llc_lr')*1e6:.3g} µH。定值时采用同结构场解矩阵或副边短路实测值。"
            if current.get('turn_positions') and current!=cfg:
                note+=' 应用将按新排布重新分配已手调的匝位。'
            if self.app._llc_magnetic_config.get('source','target')!='target' and cfg!=current:
                note+=' 更换绕法后将恢复目标初估，原绕组的电感数据保留在参数配置里。'
            self.details.configure(text=note)
        except (ValueError,TypeError,ArithmeticError,tk.TclError) as exc:
            self.candidate=None
            self.status.configure(text='请核对绕制输入')
            self.details.configure(text=str(exc))
        self.apply_button.state(['!disabled'] if self.candidate else ['disabled'])
        self.draw()

    def draw(self):
        c=self.canvas
        c.delete('all')
        a=self.layout
        if not a or not a.get('configured'):
            return
        w,h=c.winfo_width(),c.winfo_height()
        if w<60 or h<60:
            return
        cfg=a['config']; width,height=cfg['window_width'],cfg['window_height']
        scale=min((w-44)/width,(h-58)/max(height,a['required_height']))
        x0=(w-width*scale)/2; y0=h-20
        def box(x,y,dx,dy):
            return x0+x*scale,y0-(y+dy)*scale,x0+(x+dx)*scale,y0-y*scale
        c.create_rectangle(*box(0,0,width,height),fill='white',outline='#677b90')
        colors={'P':'#984f27','OUT1':'#215ca4'}
        for p in a.get('cross_sections',[]):
            shape=c.create_rectangle if p['profile_type']=='rectangle' else c.create_oval
            shape(*box(*(p[k] for k in ('x','y','width','height'))),fill=colors[p['winding_id']],outline='white',width=1)
        labels=[(width/2,'原边 P  ·  副边 S')]
        if zones:=a.get('compartments'):
            l,r=zones['left'],zones['right']
            c.create_rectangle(*box(l[1],0,r[0]-l[1],height),fill='#d2bc94',outline='#a18a64')
            labels=[(sum(v)/2,txt+f' {(v[1]-v[0])*1e3:.3g} mm') for v,txt in ((l,'左槽 P'),(r,'右槽 P + S' if cfg['llc_winding']['style']=='partial' else '右槽 S'))]
        for x,label in labels:
            c.create_text(x0+x*scale,y0-height*scale-12,text=label,fill='#233e57')

    def apply(self):
        self.refresh()
        if self.candidate is None:
            return
        if self.candidate!=self.app._winding_config()['winding_config']:
            self.app._load_winding_config({'winding_config':self.candidate})
            self.editor.release_old_measurement()
            self.editor._apply(dict(self.app._llc_magnetic_config,mode='integrated',source='target'))
        self.destroy()
