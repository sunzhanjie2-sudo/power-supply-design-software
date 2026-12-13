"""Shared, evidence-driven model grade editor for the input pane and the BOM."""
import re
import tkinter as tk
from tkinter import messagebox, ttk

from component_management import component_registry, normalize_management
from model_credibility import LEVELS, bind, check_vendor_file, grades, _curve_sources
from model_precision_ui import wrap
from scrollable_results import ScrollableResults

MODES = {'curve': '已启用的规格书曲线', 'fit': '多工况拟合记录', 'bank': '原厂库 · 两端短时验证',
         'vendor': '工程单独绑定的原厂文件', 'identified': '实测辨识记录'}
LABELS = {'model': '器件型号', 'source': '来源 / 版本', 'scope': '适用工况', 'record': '核对记录',
          'validation': '独立实测编号', 'metric': '验证指标与工况', 'error_pct': '最大误差 / %',
          'limit_pct': '允许误差 / %'}
INDEPENDENT = ('validation', 'metric', 'error_pct', 'limit_pct')


def _assess(p, config, ref):
    proposed = dict(p, component_management=config)
    rows = component_registry(proposed)
    grades(proposed, rows, config['items'])
    return next(row['credibility'] for row in rows if row['ref'] == ref)


def proposal(p, ref, mode, target, values):
    """Prepare an atomic edit; compute the actual level before touching the live BOM."""
    config = normalize_management(p.get('component_management'))
    item = config['items'].setdefault(ref, {})
    if not mode:
        item.pop('model_evidence', None)
    else:
        model = values.get('model', '').strip()
        if not model or len(model) > 1000:
            raise ValueError('请填写器件型号，最多 1000 字。')
        item['model'] = model
        fields = {'kind': 'vendor' if mode == 'bank' else mode}
        if mode == 'bank':
            import vendor_library
            checked = vendor_library.qualified_grades(p, component_registry(p)).get(ref)
            if not checked or target != 5:
                raise ValueError('请在原厂模型库完成当前工程的两端验证。')
            fields.update(source=checked['source'], scope=checked['scope'], record=checked['bank_record'])
        elif mode == 'vendor':
            fields.update(check_vendor_file(p, ref))
            fields['scope'] = values.get('scope', '').strip()
        else:
            for key in ('source', 'scope', 'record'):
                if key != 'record' or mode != 'curve':
                    fields[key] = values.get(key, '').strip()
        if target == 5:
            for key in INDEPENDENT:
                fields[key] = values.get(key, '').strip()
        for key, text in LABELS.items():
            if key in fields and not fields[key]:
                raise ValueError('请填写'+text+'。')
        if target == 5:
            try:
                for key in ('error_pct', 'limit_pct'):
                    fields[key] = float(fields[key])
            except ValueError as exc:
                raise ValueError('误差和允许值请填写百分数，例如 2.5。') from exc
        item['model_evidence'] = bind(dict(p, component_management=config), ref, fields)
    config = normalize_management(config)
    return config, _assess(p, config, ref)


class GradeEditor(tk.Toplevel):
    def __init__(self, manager):
        ref = manager.current
        p, _ = manager.context()
        row = manager.rows[ref]
        self.grade = row['credibility']
        self.prior = self.grade['evidence']
        self.is_chip = row['kind'] in ('mos', 'diode')
        self.has_curve = ref in _curve_sources(p)
        self.can_check = p.get('topology') == 'QR-FLYBACK' and (
            ref in ('Q1', 'D1') or ref.startswith('D_O') and ref[3:].isdigit())
        self.bound = bool((p.get('parasitic_config', {}).get('vendor_models') or {}).get(
            'D_O1' if ref == 'D1' else ref)) and self.can_check
        config = normalize_management(p.get('component_management'))
        config['items'].get(ref, {}).pop('model_evidence', None)
        self.automatic = _assess(p, config, ref) if self.prior else self.grade
        super().__init__(manager)
        self.manager, self.ref = manager, ref
        self.transient(manager.winfo_toplevel())
        self.title(ref+' · 配置模型可信度')
        self.bind('<Escape>', lambda _e: self.destroy())
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        top = ttk.Frame(self, padding=(14, 10, 14, 0))
        top.grid(row=0, column=0, sticky='ew')
        identity = ' · '.join(filter(None, (ref, row.get('model'), row['role'])))
        wrap(ttk.Label(top, text=identity, style='Margin.TLabel', wraplength=580)).pack(fill='x')
        wrap(ttk.Label(top, text='当前 '+self.grade['label']+'   |   '+self.grade['basis'],
                       style='ResultConclusion.TLabel', wraplength=580, padding=5)).pack(fill='x', pady=5)
        self.target = tk.IntVar(self, self.grade['level'])
        choices = ttk.Frame(top)
        choices.pack(fill='x')
        for i, title in LEVELS.items():
            choices.columnconfigure(i-1, weight=1, uniform='grade')
            ttk.Radiobutton(choices, text=f'L{i}\n{title}', variable=self.target, value=i, width=1,
                            style='LoopView.Toolbutton', command=self.choose
                            ).grid(row=0, column=i-1, sticky='ew', padx=1)
        wrap(ttk.Label(top, text='选择要配置的等级。保存时按实际依据评定，器件降额另行核对。',
                       style='Muted.TLabel', wraplength=580)).pack(fill='x', pady=(5, 0))
        self.scroll = ScrollableResults(self)
        self.scroll.grid(row=1, column=0, sticky='nsew', padx=(14, 5), pady=6)
        form = self.scroll.content
        form.columnconfigure(1, weight=1)
        self.method = ttk.Combobox(form, state='readonly', width=20)
        self.method.bind('<<ComboboxSelected>>', self._layout)
        self.method_label = ttk.Label(form, text='模型依据')
        self.method_label.grid(row=0, column=0, sticky='w', padx=(0, 8), pady=4)
        self.method.grid(row=0, column=1, sticky='ew', pady=4)
        self.instructions = wrap(ttk.Label(form, style='Guide.TLabel', padding=7, wraplength=560, justify='left'))
        self.instructions.grid(row=1, column=0, columnspan=2, sticky='ew', pady=4)
        self.values, self.fields = {}, {}
        self._drafts = {}
        self._base = self.prior.get('kind')
        if self._base == 'vendor' and self.prior.get('record','').startswith('原厂库 · '):
            self._base = 'bank'
        if self._base:
            self._drafts[self._base] = dict(self.prior)
        self.mode = None
        for i, (key, label) in enumerate(LABELS.items(), 2):
            var = self.values[key] = tk.StringVar(self)
            tag = ttk.Label(form, text=label)
            options = {}
            if key.endswith('_pct'):
                options = dict(validate='key', validatecommand=(
                    self.register(lambda s: re.fullmatch(r'[0-9]*\.?[0-9]*', s) is not None), '%P'))
            entry = ttk.Entry(form, width=18, textvariable=var, **options)
            tag.grid(row=i, column=0, sticky='w', padx=(0, 12), pady=4)
            entry.grid(row=i, column=1, sticky='ew', pady=4)
            self.fields[key] = (tag, entry)
        self.origin = tk.StringVar(self)
        self.source_tag = ttk.Label(form, text='已核对来源')
        self.source_tag.grid(row=10, column=0, sticky='w', padx=(0, 12), pady=4)
        self.source_text = ttk.Entry(form, width=16, state='readonly', textvariable=self.origin)
        self.source_text.grid(row=10, column=1, sticky='ew', pady=4)
        self.values['model'].set(row.get('model') or '')
        if row.get('model'):
            self.fields['model'][1].configure(state='readonly')
        self.check_button = ttk.Button(form, text='核对原厂文件与端序…', command=self._check)
        self.check_button.grid(row=11, column=0, columnspan=2, sticky='ew', pady=5)
        footer = ttk.Frame(self, padding=(14, 0, 14, 10))
        footer.grid(row=2, column=0, sticky='ew')
        self.status = wrap(ttk.Label(footer, wraplength=580, justify='left', style='Muted.TLabel'))
        self.status.pack(fill='x', pady=(0, 4))
        bar = ttk.Frame(footer)
        bar.pack(fill='x')
        if self.prior:
            ttk.Button(bar, text='清除登记', style='Compact.TButton', command=self.clear).pack(side='left')
        self.save_button = ttk.Button(bar, text='核对并保存', style='Accent.TButton', command=self.save)
        self.save_button.pack(side='right')
        ttk.Button(bar, text='取消', width=5, command=self.destroy).pack(side='right', padx=6)
        self.bank_button = None
        if self.is_chip:
            self.bank_button = ttk.Button(bar, text='原厂模型库…', style='Compact.TButton', command=self.library)
        if self.prior:
            self.target.set(5 if self.prior.get('validation') else {'curve': 2, 'fit': 3}.get(self._base, 4))
        self.scale = abs(int(self.tk.call('font', 'configure', 'TkDefaultFont', '-size')))
        self.choose()
        self.grab_set()

    def _resize(self, lines):
        w = min(self.winfo_screenwidth()-40, max(650, 44*self.scale))
        h = min(self.winfo_screenheight()-95, max(385, 160+14*self.scale)+lines*(self.scale+23))
        if self.winfo_ismapped():
            self.geometry(f'{self.winfo_width()}x{min(h, self.winfo_screenheight()-self.winfo_rooty()-50)}')
            return
        owner = self.manager.winfo_toplevel()
        x = max(12, min(self.winfo_screenwidth()-w-16, owner.winfo_rootx()+(owner.winfo_width()-w)//2))
        y = max(32, min(self.winfo_screenheight()-h-55, owner.winfo_rooty()+owner.winfo_height()//8))
        self.geometry(f'{w}x{h}+{x}+{y}')
        self.minsize(min(w, 610), min(h, 365))

    def choose(self):
        target = self.target.get()
        modes = []
        if target == 2:
            modes = ['curve']
        elif target == 3:
            modes = ['fit']
        elif target >= 4:
            if self.is_chip:
                modes = ['bank']
                if self.can_check:
                    modes.append('vendor')
            modes.append('identified')
        preferred = next((k for k in (self.mode, self._base, 'vendor' if self.bound else None)
                          if k in modes), None)
        self.modes = modes
        self.method.configure(values=[MODES[key] for key in modes])
        if modes:
            self.method.current(modes.index(preferred) if preferred else 0)
        self._layout()

    def _layout(self, _event=None):
        selected = self.modes[self.method.current()] if self.modes else None
        if self.mode != selected:
            if self.mode:
                self._drafts[self.mode] = {k: v.get() for k, v in self.values.items()}
            draft = self._drafts.get(selected, {})
            for key, var in self.values.items():
                if key != 'model':
                    var.set(str(draft.get(key, '')))
        self.mode = selected
        target = self.target.get()
        fields = set()
        for widget in (self.method_label, self.method):
            widget.grid() if len(self.modes) > 1 else widget.grid_remove()
        self.check_button.grid_remove()
        auto = self.automatic
        if selected is None:
            text = ('没有可追溯资料时，系统按 L1 估算。固定参数与资料库匹配、曲线可追溯或原厂记录有效时自动评级。'
                    '\n当前自动评定为 '+auto['label']+'。')
        elif selected == 'bank':
            if auto.get('bank_record'):
                text = '已匹配两端验证记录 · '+auto['basis']+'\n'+auto['scope']+'。'
            else:
                text = ('① 按位号核对制造商与完整料号。\n② 导入原厂文件并确认引脚顺序。\n'
                        '③ 运行两端短时验证，匹配当前工程后自动评为 L4。')
                if target == 5:
                    text += '\n再用独立实测数据核对误差，达标后评为 L5。'
            if self.prior and self._base != 'bank':
                text += ' 手工登记优先，清除后恢复自动评级。'
        elif selected == 'vendor':
            text = '核对已绑定的原厂文件，确认料号和引脚顺序。填写验证适用的电压、负载和温度。'
            fields.add('scope')
            self.check_button.grid()
        else:
            fields.update(('source', 'scope'))
            if selected == 'curve':
                text = '已核对的固定参数自动评为 L2。手工登记仅用于已启用的规格书曲线，填写资料版本和曲线覆盖范围。'
                if auto['level'] == 2 and not self.prior:
                    text = '已自动评为 L2，无需重复登记。'+auto['basis']+'。'
                    fields.clear()
                elif not self.has_curve:
                    text = ('此位号未使用曲线。固定参数按料号、条件和资料库中的计算值自动核对。'
                            '若支持曲线，请先在「切换模型」启用对应数据，再登记曲线来源。')
                    fields.clear()
            elif selected == 'fit':
                text = '填写数据来源、拟合覆盖的温度与工作点，以及可复查的多工况拟合记录编号。'
                fields.add('record')
            else:
                text = '填写辨识数据来源、适用条件与辨识记录编号。辨识数据与后续独立验证数据要分开。'
                fields.add('record')
        if target == 5 and (selected != 'bank' or auto.get('bank_record')):
            fields.update(INDEPENDENT)
            text += '\n用独立实测工况对照，最大绝对相对误差不超过预设限值才评为 L5。'
        if fields and not self.manager.rows[self.ref].get('model'):
            fields.add('model')
        self.fields['record'][0].configure(text='拟合记录编号' if selected == 'fit' else '辨识记录编号')
        for key, widgets in self.fields.items():
            for widget in widgets:
                widget.grid() if key in fields else widget.grid_remove()
        self.instructions.configure(text=text)
        sourced = bool(auto.get('source') and (
            (selected == 'curve' and not fields and auto['level'] == 2) or
            (selected == 'bank' and auto.get('bank_record'))))
        for widget in (self.source_tag, self.source_text):
            widget.grid() if sourced else widget.grid_remove()
        self.origin.set(auto['source'] if sourced else '')
        show_bank = selected == 'bank' and not auto.get('bank_record')
        if self.bank_button:
            if show_bank:
                self.bank_button.pack_forget()
            else:
                self.bank_button.pack(side='left', padx=(5, 0))
        if show_bank:
            self.save_button.configure(text='打开原厂模型库', command=self.library)
        else:
            self.save_button.configure(text='核对并保存' if fields else '完成', command=self.save if fields else self.destroy)
        warning = self.grade.get('review')
        self.status.configure(text=warning or self.grade['reason'], foreground='#9B3F0C' if warning else '#42546D')
        self._resize(len(fields) + int(selected == 'vendor') + int(sourced and selected == 'bank'))
        self.scroll.canvas.yview_moveto(0)

    def _check(self):
        try:
            checked = check_vendor_file(self.manager.context()[0], self.ref)
        except (ValueError, TypeError, OSError) as exc:
            self.status.configure(text=str(exc), foreground='#AB3215')
            return
        messagebox.showinfo('已匹配原厂文件', checked['record']+'\n请对照资料确认引脚顺序。本步仅核对文件。', parent=self)

    def library(self):
        if self.mode and self.mode != 'bank' and any(
                var.get().strip() != str(self.prior.get(key, '')) for key, var in self.values.items()
                if key != 'model' and var.get().strip()):
            if not messagebox.askyesno('打开原厂模型库', '本窗口的修改尚未保存，放弃修改并打开原厂模型库吗？', parent=self):
                return
        self.destroy()
        return self.manager.open_vendor_library()

    def clear(self):
        if messagebox.askyesno('清除手工登记', self.ref+' 将恢复自动评级。保留曲线、厂家文件和仿真记录。继续吗？', parent=self):
            self.save(clear=True)

    def save(self, clear=False):
        if self.manager._stale or self.manager.current != self.ref:
            self.status.configure(text='当前工程或位号已变化，请重新打开。')
            return
        try:
            p, _ = self.manager.context()
            target = self.target.get()
            values = {k: v.get() for k, v in self.values.items()}
            config, result = proposal(p, self.ref, None if clear else self.mode, target, values)
            if not clear and result['level'] < target:
                if target != 5 or result['level'] != 4 or values['error_pct'] == '' or (
                        float(values['error_pct']) <= float(values['limit_pct'])):
                    raise ValueError(result['reason'])
                if not messagebox.askyesno('独立验证超限', result['reason']+'\n保留本次记录，按 L4 保存吗？', parent=self):
                    return
            if not clear and self.prior and self.prior != result['evidence'] and result['level'] == target:
                if not messagebox.askyesno('替换手工登记', f'{self.ref} 将按新记录评为 {result["label"]}。确认替换原登记吗？', parent=self):
                    return
            self.manager.changed(config)
            self.manager.refresh()
            if self.manager.on_grade_saved:
                self.manager.on_grade_saved(self.ref)
        except (ValueError, TypeError, OSError) as exc:
            self.status.configure(text=str(exc), foreground='#AB3215')
            return
        self.destroy()
        return result
