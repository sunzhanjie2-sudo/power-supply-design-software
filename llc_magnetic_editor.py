"""LLC transformer selection and two-port data entry on the desktop magnetics page."""
import tkinter as tk
from tkinter import filedialog, ttk

from llc_magnetic_model import SOURCES, magnetic_model, read_field_matrix


MODES = {'external': '外置谐振电感', 'integrated': 'T1 磁集成'}
FIELDS = {'lp_H': '原边自感 Lpp（副边开路）', 'ls_H': '副边自感 Lss（原边开路）',
          'short_H': '原边短路电感 Lsc（副边短接）', 'mutual_H': '同名端互感 M'}


class LLCMagneticEditor(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(8,4))
        self.app = app
        self.mode = tk.StringVar(self)
        self.heading = ttk.Label(self, text='LLC 磁件结构', style='Param.TLabel')
        self.heading.grid(row=0,column=0,sticky='w',padx=(0,8))
        self.selector = ttk.Combobox(self, textvariable=self.mode, state='readonly',
                                     values=tuple(MODES.values()), width=12)
        self.selector.grid(row=0,column=1,sticky='w')
        self.selector.bind('<<ComboboxSelected>>', self.select)
        self.configure_button = ttk.Button(self,text='配置磁集成参数…',command=self.edit)
        self.configure_button.grid(row=0,column=2,padx=8)
        self.winding_button = ttk.Button(self,text='设计集成绕法…',command=self.edit_winding)
        self.winding_button.grid(row=0,column=3)
        self.reading = ttk.Label(self, style='Muted.TLabel', wraplength=580, justify='left')
        self.reading.grid(row=1,column=0,columnspan=4,sticky='w',pady=(3,0))
        self.full_reading = self.short_reading = ''
        self.columnconfigure(1,weight=1)
        self.bind('<Configure>',self._layout)
        self.dialog = None
        self.winding_dialog = None
        self.measured_layout = None

    def _layout(self, event):
        width = max(1,event.width-16)
        compact = width < 640
        self.configure_button.configure(text='配置参数…' if compact else '配置磁集成参数…')
        controls = self.selector.winfo_reqwidth() + self.configure_button.winfo_reqwidth()+8
        show_heading = width >= controls+self.heading.winfo_reqwidth()+8
        if show_heading:
            self.heading.grid()
        else:
            self.heading.grid_remove()
        separate = width < controls
        self.selector.grid_configure(row=0,column=int(show_heading),columnspan=1,sticky='w')
        self.configure_button.grid_configure(row=int(separate),column=0 if separate else int(show_heading)+1,
                                             columnspan=1,sticky='w',padx=(0,0) if separate else (8,0))
        lastcol=int(show_heading)+2
        separate_winding = separate or width < controls+self.winding_button.winfo_reqwidth()+8+(self.heading.winfo_reqwidth()+8 if show_heading else 0)
        self.winding_button.grid_configure(row=1+int(separate) if separate_winding else 0,
            column=0 if separate_winding else lastcol,columnspan=2 if separate_winding else 1,sticky='w',pady=(2,0))
        self.reading.grid_configure(row=1+int(separate)+int(separate_winding))
        self.reading.configure(wraplength=width,text=self.short_reading if compact else self.full_reading)

    def parameters(self):
        return {key:self.app.get_param(key) for key in ('llc_lr','llc_lm','llc_lr_leakage_H','Np','Ns','N')}

    def sync(self):
        cfg = self.app._llc_magnetic_config
        self.mode.set(MODES[cfg.get('mode','external')])
        self.configure_button.state(['!disabled'] if cfg.get('mode') == 'integrated' else ['disabled'])
        self.winding_button.state(['!disabled'] if cfg.get('mode') == 'integrated' else ['disabled'])
        try:
            m = magnetic_model(dict(self.parameters(), llc_magnetic_config=cfg))
            label = (f"T1 承担全部 Lr · {SOURCES[m['source']]} · Lr {m['lr']*1e6:.4g} µH"
                     f" · Lm {m['lm']*1e6:.4g} µH · k {m['k']:.5f}" if m['integrated'] else
                     f"T1 漏感 {m['leakage_H']*1e6:.4g} µH + 外置电感 {m['external_H']*1e6:.4g} µH"
                     f" = 谐振腔 Lr {m['lr']*1e6:.4g} µH")
            source = {'external':'外置方案','target':'目标初估','lcr':'LCR 测量','matrix':'电感矩阵'}[m['source']]
            short = f"{source} · Lr {m['lr']*1e6:.4g} µH"
            if m['source'] in ('lcr','matrix'):
                label+=f" · Lr 目标 {m['target_lr']*1e6:.4g} µH（偏差 {100*(m['lr']/m['target_lr']-1):+.1f}%）"
                short+=f" / 目标 {m['target_lr']*1e6:.4g} µH"
            if m['source']=='target' and cfg.get('previous_winding_data'):
                label+=' · 绕制已修改，待采用同结构电感数据'
                short+=' · 绕制已修改'
        except (ValueError, ArithmeticError, tk.TclError) as exc:
            label = short = '请核对磁件输入。'+str(exc)
        self.full_reading, self.short_reading = label, short
        self.reading.configure(text=short if self.winfo_width()<656 else label)

    def edit_winding(self):
        from llc_winding_editor import WindingDialog
        if self.winding_dialog is not None and self.winding_dialog.winfo_exists():
            self.winding_dialog.lift()
        else:
            self.winding_dialog=WindingDialog(self)
        return self.winding_dialog

    def _apply(self, cfg):
        self.app._llc_magnetic_config = cfg
        self.remember_layout()
        self.app._parameter_context_changed()

    def _layout_inputs(self):
        cfg=self.app._winding_config()['winding_config']
        wire=tuple(self.app.get_param(k) for k in ('core_choice','Np','Ns','n_strand_p','n_strand_s',
                   'parallel_wires_p','parallel_wires_s','d_wire_p','d_wire_s'))
        return cfg,wire

    def remember_layout(self):
        cfg=self.app._llc_magnetic_config
        self.measured_layout=None
        if (self.app._topo_key()=='LLC' and self.app._llc_winding_structure and
                cfg.get('mode')=='integrated' and cfg.get('source') in ('lcr','matrix')):
            self.measured_layout=self._layout_inputs()

    def release_old_measurement(self):
        cfg=self.app._llc_magnetic_config
        if cfg.get('source') in ('lcr','matrix'):
            cfg['previous_winding_data']=cfg.pop('origin','') or SOURCES[cfg['source']]
            cfg['source']='target'
        self.measured_layout=None

    def check_layout(self):
        if self.measured_layout is not None and self.app._topo_key()=='LLC' and not self.app._building:
            if self.measured_layout != self._layout_inputs():
                self.release_old_measurement()
                self.sync()

    def select(self, _event=None):
        mode = next(key for key,label in MODES.items() if label == self.mode.get())
        self._apply(dict(self.app._llc_magnetic_config, mode=mode))

    def edit(self):
        if self.dialog is not None and self.dialog.winfo_exists():
            self.dialog.lift()
            return self.dialog
        cfg = self.app._llc_magnetic_config.copy()
        win = self.dialog = tk.Toplevel(self)
        win.title('LLC 集成变压器 · 参数来源')
        win.transient(self.winfo_toplevel())
        body = ttk.Frame(win,padding=14)
        body.pack(fill='both',expand=True)
        body.columnconfigure(1,weight=1)
        source = tk.StringVar(win,value=SOURCES[cfg.get('source','target')])
        ttk.Label(body,text='电感数据来源').grid(row=0,column=0,sticky='w',padx=(0,8))
        picker = ttk.Combobox(body,textvariable=source,values=tuple(SOURCES.values()),state='readonly',width=28)
        picker.grid(row=0,column=1,sticky='ew')
        help_text = ttk.Label(body,wraplength=480,justify='left',style='Muted.TLabel')
        help_text.grid(row=1,column=0,columnspan=3,sticky='ew',pady=9)
        widgets, variables = {}, {}
        for i,(key,name) in enumerate(FIELDS.items(),2):
            saved = cfg.get(key)
            try:
                reading = format(float(saved)*1e6,'.15g') if saved is not None else ''
            except (TypeError,ValueError):
                reading = ''
            var = variables[key] = tk.StringVar(win,value=reading)
            trio = (ttk.Label(body,text=name), ttk.Entry(body,textvariable=var,width=19), ttk.Label(body,text='µH'))
            for col,w in enumerate(trio):
                w.grid(row=i,column=col,pady=3,sticky='ew',padx=(0,6))
            widgets[key] = trio
        status = ttk.Label(body,wraplength=480,justify='left',style='ResultConclusion.TLabel')
        status.grid(row=6,column=0,columnspan=3,sticky='ew',pady=8)
        footer=ttk.Frame(body)
        footer.grid(row=7,column=0,columnspan=3,sticky='ew')

        def key_source():
            return next(key for key,val in SOURCES.items() if val == source.get())

        def update(_event=None):
            src = key_source()
            shown = () if src == 'target' else ('lp_H','ls_H','short_H' if src == 'lcr' else 'mutual_H')
            for key,group in widgets.items():
                for widget in group:
                    widget.grid() if key in shown else widget.grid_remove()
            if src == 'target':
                p = self.parameters()
                msg = (f"采用功率级的目标 Lr {p['llc_lr']*1e6:.4g} µH 和 Lm {p['llc_lm']*1e6:.4g} µH。"
                       "初选按原副边折算漏感对称；绕制后可切换为测量或场解数据。")
            elif src == 'lcr':
                msg = '在相同测试频率和幅值下测三次。测原边短路电感时，在变压器引脚处短接副边。'
            else:
                msg = '填写 P、OUT1 两端口的自感和互感，或导入场解 results.json、L_ports_H.csv（文件单位 H）。'
            help_text.configure(text=msg)
            note=cfg.get('origin','') if src=='matrix' else ''
            if src!='target' and cfg.get('previous_winding_data'):
                note='输入框保留了上一绕法的电感数据。请填写或导入当前绕组的读数。'
            status.configure(text=note)
        def apply():
            try:
                src = key_source()
                new = dict(cfg,mode='integrated',source=src)
                if src != 'target':
                    for key in ('lp_H','ls_H','short_H' if src=='lcr' else 'mutual_H'):
                        new[key] = float(variables[key].get())*1e-6
                    new.pop('previous_winding_data',None)
                if src != 'matrix' or any(not _same_number(new.get(k),cfg.get(k)) for k in ('lp_H','ls_H','mutual_H')):
                    new.pop('origin',None)
                magnetic_model(dict(self.parameters(),llc_magnetic_config=new))
            except (ValueError,tk.TclError,ArithmeticError) as exc:
                status.configure(text='输入需复核。'+str(exc))
                return
            self._apply(new)
            win.destroy()
        def import_matrix():
            path = filedialog.askopenfilename(parent=win,title='导入变压器双绕组电感矩阵',
                        filetypes=[('电感矩阵','*.json *.csv'),('全部文件','*.*')])
            if not path:
                return
            try:
                imported=read_field_matrix(path)
            except (OSError,ValueError) as exc:
                status.configure(text='导入失败。'+str(exc))
                return
            cfg.update(imported)
            cfg.pop('previous_winding_data',None)
            for key in ('lp_H','ls_H','mutual_H'):
                variables[key].set(format(cfg[key]*1e6,'.15g'))
            source.set(SOURCES['matrix'])
            update()
        ttk.Button(footer,text='导入场解矩阵…',command=import_matrix).pack(side='left')
        ttk.Button(footer,text='应用并重新计算',command=apply).pack(side='right')
        ttk.Button(footer,text='取消',command=win.destroy).pack(side='right',padx=6)
        picker.bind('<<ComboboxSelected>>',update)
        win.bind('<Escape>',lambda _e:win.destroy())
        update()
        win.grab_set()
        return win


def _same_number(a,b):
    import math
    return a == b or (isinstance(a,(int,float)) and isinstance(b,(int,float)) and math.isclose(a,b,rel_tol=1e-13))
