"""Edit one TL431 optocoupler model with a preview at the same physical R_LED."""
import csv
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, font, ttk

from optocoupler import DEFAULTS, check_bias, operating_point, read_curve, settings
from scrollable_results import ScrollableResults

_FIELDS = (
    ('cold_C', '低温 / ℃'), ('temp_C', '标称温度 / ℃'), ('hot_C', '高温 / ℃'),
    ('pullup_V', '上拉电源 / V'), ('vce_V', '集电极 VCE / V'), ('r_bias_ohm', 'LED 并联电阻 / Ω'),
    ('ika_min_A', '阴极电流下限 / mA'), ('vka_min_V', '阴极电压下限 / V'), ('vka_max_V', '阴极电压上限 / V'),
    ('if_max_A', 'LED 电流上限 / mA'), ('ika_max_A', '阴极电流上限 / mA'),
    ('bias_V', '独立偏置电源 / V'),
)
_MODES = ('固定 CTR', 'VO617A 典型曲线', '自定义曲线')


def open_model(app, parent=None):
    if not app._comp_key().startswith('tl431') or app._topo_key() == 'LLC':
        return
    return ModelEditor(app, parent or app.root.winfo_toplevel())


class ModelEditor:
    def __init__(self, app, parent):
        self.app = app
        self.original = app._comp_state()
        self.revision = getattr(app, '_design_load_revision', 0)
        self.key = app._comp_key()
        config = self.original.get('opto') or {}
        self.custom = {k:config[k] for k in ('source','rows') if k in config}
        self.win = win = tk.Toplevel(parent)
        win.title('光耦模型 · TL431 反馈')
        win.transient(parent)
        win.bind('<Escape>', lambda _: win.destroy())
        win.grab_set()
        line = font.nametofont('TkDefaultFont').metrics('linespace')
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        w, h = min(sw-56, max(910,line*43)), min(sh-106,max(740,line*35))
        win.geometry(f'{w}x{h}+{(sw-w)//2}+{max(0,(sh-h)//2-30)}')
        footer = ttk.Frame(win, padding=8)
        footer.pack(fill='x', side='bottom')
        ttk.Button(footer, text='保存模型设置', command=self.save, style='Accent.TButton').pack(side='right')
        ttk.Button(footer, text='取消', command=win.destroy).pack(side='right', padx=6)
        self.feedback = ttk.Label(footer, foreground='#A44113')
        self.feedback.pack(side='left', expand=True, fill='x')
        self.feedback.bind('<Configure>',lambda e:self.feedback.configure(wraplength=max(160,e.width-10)))
        scroll = ScrollableResults(win)
        scroll.pack(fill='both', expand=True)
        body = scroll.content
        body.configure(padding=12)
        bar = ttk.Frame(body)
        bar.pack(fill='x', pady=(0,8))
        self.mode = tk.StringVar(value=_MODES[{'VO617A':1,'table':2}.get(config.get('model'),0)])
        for mode in _MODES:
            ttk.Radiobutton(bar, text=mode, value=mode, variable=self.mode,
                            command=self.refresh).pack(side='left', padx=6)
        ttk.Button(bar, text='导入 CSV', command=self.load).pack(side='right')
        self.status = tk.Label(body, anchor='w', justify='left', padx=10, pady=7, bg='#E8F4F7',
                               fg='#0A526A', font='TkDefaultFont')
        self.status.pack(fill='x')
        form = ttk.Frame(body)
        form.pack(fill='x', pady=8)
        self.fields = {}
        self.entries = {}
        for i, (key, title) in enumerate(_FIELDS):
            if key == 'bias_V' and self.key == 'tl431f':
                continue
            col, row = i%3, i//3*2
            form.columnconfigure(col, weight=1, uniform='bias')
            ttk.Label(form, text=title).grid(row=row, column=col, padx=6, sticky='w')
            val = config.get(key, DEFAULTS[key])
            if key.endswith('_A'):
                val *= 1000
            var = self.fields[key] = tk.StringVar(value=str(val))
            entry = self.entries[key] = ttk.Entry(form, textvariable=var, width=9)
            entry.grid(row=row+1, column=col, sticky='ew', padx=6, pady=(1,6))
            var.trace_add('write', self._changed)
        columns = ('温度', 'IF / mA', 'VF / V', '直流 CTR', '增量 CTR', 'IKA / mA', 'VKA / V')
        self.table = ttk.Treeview(body, columns=columns, show='headings', height=3, selectmode='none')
        for name in columns:
            self.table.heading(name, text=name)
            self.table.column(name, width=117, anchor='center')
        self.table.tag_configure('fail', foreground='#A44113')
        self.table.tag_configure('nominal', background='#DCF4EF', foreground='#006456')
        self.table.pack(fill='x')
        self.plot = tk.Canvas(body, background='white', height=max(185,line*7), highlightthickness=0)
        self.plot.pack(fill='x', pady=5)
        self.plot.bind('<Configure>', lambda _: self.draw())
        self.help = ttk.Label(body, justify='left', text=(
            '参考 CTR 沿用补偿网络输入，1 表示 100%。VO617A 以 25 ℃、5 mA、VCE = 5 V 为参考。'
            '集电极电压取控制器工作点，原边上拉电源须按实际电路填写。每行共用标称温度下的 LED 串联电阻。'
            '并联电阻填 0 表示不装。独立偏置网络按稳压后的电压计算。\n'
            'CSV 首行用 temp_C,if_mA,ctr_ratio,vf_V。每行填温度、电流、相对参考 CTR 的倍数及正向压降。'
            '多维表在 temp_C 后加 vce_V。各电压组用相同温度和电流点，每温度至少三个电流点。'))
        self.help.pack(fill='x')
        def resize(event):
            for label in (self.status, self.help):
                label.configure(wraplength=max(200,event.width-60))
        body.bind('<Configure>', resize)
        self.pending = None
        self._custom_vce = self.fields['vce_V'].get()
        self._last_mode = self.mode.get()
        win.bind('<Destroy>', self._dispose)
        self.refresh()

    def _dispose(self, event):
        if event.widget is self.win and self.pending:
            self.win.after_cancel(self.pending)
            self.pending = None

    def _changed(self, *_):
        if self.pending:
            self.win.after_cancel(self.pending)
        self.pending = self.win.after(180, self.refresh)

    def load(self):
        path = filedialog.askopenfilename(parent=self.win, filetypes=[('CSV 曲线','*.csv')])
        if not path:
            return
        try:
            with open(path, encoding='utf-8-sig', newline='') as f:
                self.custom = dict(rows=read_curve(f), source=Path(path).name)
        except (ValueError, OSError, csv.Error) as exc:
            self.feedback.configure(text=f'导入失败。{exc}')
            return
        self.mode.set(_MODES[2])
        self.refresh()

    def refresh(self):
        from compensation_report import compensation_snapshot
        from voltage_nodes import output_drop
        mode = self.mode.get()
        if self._last_mode == _MODES[2] and mode != _MODES[2]:
            self._custom_vce = self.fields['vce_V'].get()
        if mode == _MODES[1] and self.fields['vce_V'].get() != '5':
            self.fields['vce_V'].set('5')
        elif mode == _MODES[2] and self._last_mode != _MODES[2]:
            self.fields['vce_V'].set(self._custom_vce)
        self._last_mode = mode
        if self.pending:
            self.win.after_cancel(self.pending)
            self.pending = None
        self.feedback.configure(text='')
        self.table.delete(*self.table.get_children())
        self.preview = []
        self.draw()
        for key, entry in self.entries.items():
            entry.configure(state='disabled' if mode == _MODES[0] or
                            (key=='vce_V' and mode == _MODES[1]) else 'normal')
        if mode == _MODES[0]:
            self.status.configure(text='固定 CTR 沿用原补偿公式。选择曲线后可对照低温、标称和高温工作点。')
            return dict(self.original, opto=None)
        try:
            raw = {k:float(v.get()) for k,v in self.fields.items()}
            for k in ('ika_min_A','ika_max_A','if_max_A'):
                raw[k] /= 1000
            if mode == _MODES[1]:
                raw.update(model='VO617A', vce_V=5.)
            else:
                raw.update(model='table', **self.custom)
            cfg, _ = settings(raw)
            state = dict(self.original, opto=cfg)
            p = self.app.get_params()
            op = dict(V_out=p['V_out'], V_feedback=p['V_out']+output_drop(p))
            if self.app._snapshot_valid and self.app._last and self.app._last['p']==p:
                op = self.app._last['op']
            network = compensation_snapshot(p, op, state)
            parts = network['parts']
            issues = [] if network['component_values_valid'] else ['原阻容不可实现，请重新选配']
            for name in ('cold_C', 'temp_C', 'hot_C'):
                trial = dict(cfg, temp_C=cfg[name])
                b = operating_point(trial, parts['CTR'], parts['Rpullup'])
                b = check_bias(trial, b, self.key, parts['Vout'], parts['R_LED'])
                issues.extend(b['issues'])
                self.preview.append(b)
            for i, b in enumerate(self.preview):
                self.table.insert('', 'end', values=(f"{b['temp_C']:g} ℃", f"{b['if_A']*1e3:.3f}",
                    f"{b['vf_V']:.3f}", f"{b['ctr_dc']:.1%}", f"{b['ctr_ac']:.1%}",
                    f"{b['ika_A']*1e3:.3f}", f"{b['vka_V']:.2f}"),
                    tags=('fail' if b['issues'] else 'nominal' if i==1 else 'normal',))
            check = '、'.join(dict.fromkeys(issues)) if issues else '所列偏置满足设定范围'
            self.status.configure(text=f"{check}。IC = {b['ic_A']*1e3:.3f} mA，R_LED = {parts['R_LED']:.4g} Ω。"
                                  f"\n{b['source']}。环路使用增量 CTR，保存设置后请重新选配或反推。")
            self.draw()
            return state
        except (ValueError, KeyError, IndexError, TypeError, ArithmeticError, tk.TclError) as exc:
            self.preview = []
            self.status.configure(text=f'请核对曲线及补偿输入。{exc}')
            return None

    def draw(self):
        c = self.plot
        c.delete('all')
        if not self.preview:
            c.pack_forget()
            return
        if not c.winfo_manager():
            c.pack(fill='x', pady=5, before=self.help)
        w, h = c.winfo_width(), c.winfo_height()
        if w < 200:
            return
        top = max(max(b['ctr_dc'], b['ctr_ac']) for b in self.preview)
        for i, b in enumerate(self.preview):
            x = w*(i+.5)/3
            for side, field, color, label in [(-1,'ctr_dc','#3B67AE','直流'), (1,'ctr_ac','#087C72','增量')]:
                center = x + side*w*.072
                y = h*.75 - h*.51*b[field]/top
                c.create_rectangle(center-w*.058,y,center+w*.058,h*.75, fill=color, outline='')
                c.create_text(center,y-3, text=f"{b[field]:.1%}", fill=color, anchor='s')
                c.create_text(center,h*.77, text=label, fill=color, anchor='n')
            c.create_text(x,h*.97, text=f"{b['temp_C']:g} ℃", fill='#17365D', anchor='s')

    def save(self):
        app = self.app
        if self.revision != getattr(app,'_design_load_revision',0) or app._comp_state()!=self.original:
            self.feedback.configure(text='补偿输入已变化，请关闭后重新打开。')
            return
        state = self.refresh()
        if state is None:
            return
        app._apply_comp_state(state)
        picker = getattr(app,'_comp_picker',None)
        if picker:
            picker.cancel()
            picker.status.set('光耦已设为' + self.mode.get() + '。请重新选配。')
        if state['dir']=='rev':
            app.comp_result.set('光耦设置已保存。点“反推并写入环路页”更新已有阻容对应的增益。')
        else:
            app._run_comp_calc()
        self.win.destroy()
