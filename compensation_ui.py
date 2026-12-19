"""Non-modal RC selection dialog. Only the Tk thread reads or updates a project."""
import queue
import tkinter as tk
from tkinter import font, ttk

from calculation_scheduler import LatestCalculationWorker
from design_engine.compensation import design_compensation, compensation_project
from power_stage import fmt_eng
from scrollable_results import ScrollableResults


def open_picker(app):
    picker = getattr(app, '_comp_picker', None)
    if picker is None:
        app._comp_picker = picker = CompensationPicker(app)
    picker.window.lift()
    return picker


def _reading(value, unit, factor=1.):
    return '缺数据' if value is None else f'{value*factor:.2f} {unit}'


def _summary(result):
    best = result['selection']
    corners = best['corners']
    rows = []
    for label, cases in [('当前', result['baseline']), ('候选', best['cases'])]:
        for case in cases:
            issues = case['issues'] + case['target_misses']
            rows.append((label, f"{case['vin_V']:g} V", _reading(case['fc_Hz'], 'Hz'),
                         _reading(case['min_pm_deg'], '°'), _reading(case['transient_V'], 'mV', 1e3),
                         '需复核' if issues else '满足' if result['targets']['transient_V'] else '未设阶跃'))
    parts = '    '.join(f"{k} = {fmt_eng(best['parts'][k], 'Ω' if k.startswith('R') else 'F')}"
                        for k in best['tuned'])
    info = []
    t = result['targets']
    limit = _reading(t['transient_V'], 'mV', 1e3) if t['transient_V'] else '未设置，仅展示'
    info.append(f"OUT{result['feedback_output']} 阶跃上限  {limit}    ·    标称穿越范围  "
                f"{t['fc_Hz']*(1-t['band_pct']/100):g}–{t['fc_Hz']*(1+t['band_pct']/100):g} Hz")
    for c in best['cases']:
        for issue in c['issues'] + c['target_misses']:
            info.append(f"{c['endpoint']}  {issue}")
    info.append(f"容差组合 {corners['count']} 组    ·    硬性检查异常 {corners['failed_endpoints']} 个端点"
                f"    ·    偏离标称整定目标 {corners['off_target_endpoints']} 个端点")
    for name, label, unit, factor in [('min_pm_deg', '最低相位裕度', '°', 1),
                                      ('max_transient_V', '最大阶跃峰峰值', 'mV', 1e3),
                                      ('min_fc_Hz', '最低穿越频率', 'Hz', 1),
                                      ('max_fc_Hz', '最高穿越频率', 'Hz', 1)]:
        ext = corners['extremes'][name]
        if ext is None:
            info.append(f'{label}    数据不完整')
            continue
        offsets = '  '.join(f'{k} {v:+g}%' for k, v in ext['offset_pct'].items())
        if 'temp_C' in ext:
            offsets = f"{ext['temp_C']:g} ℃    " + offsets
        info.append(f"{label}    {_reading(ext['value'], unit, factor)}    {ext['endpoint']}    {offsets}")
    failures = {msg for trial in corners['trials'] for c in trial['cases'] for msg in c['issues']}
    info.extend('角点异常    ' + msg for msg in sorted(failures))
    if 'opto' in result:
        info.append('标称阻容下的温度对照 · 每行取两端最小裕度和最大阶跃')
        for trial in corners['trials']:
            if any(trial['offset_pct'].values()):
                continue
            cases = trial['cases']
            b = cases[0].get('opto')
            if b and all(c['min_pm_deg'] is not None and c['transient_V'] is not None for c in cases):
                info.append(f"{trial['temp_C']:g} ℃    IF {b['if_A']*1000:.3f} mA    增量 CTR {b['ctr_ac']:.1%}"
                            f"    PM {min(c['min_pm_deg'] for c in cases):.2f}°"
                            f"    阶跃 {max(c['transient_V'] for c in cases)*1000:.1f} mV")
    info.extend(result['notes'])
    counts = result['counts']
    extra = '控制器直流工作点' if 'opto' in result else '偏置'
    info.append(f"预选 {counts['screened']} 组，双端复算 {counts['computed']} 组，"
                f"容差复核 {counts['corner_checked']} 组。只考察列出的补偿参数，{extra}、分压与功率级容差需另查。")
    return parts, rows, '\n'.join(info)


class CompensationPicker:
    def __init__(self, app):
        self.app = app
        win = self.window = tk.Toplevel(app.root)
        win.title('环路设计 · 标准阻容选配')
        win.transient(app.root.winfo_toplevel())
        win.protocol('WM_DELETE_WINDOW', self.close)
        win.bind('<Escape>', lambda event: self.close())
        self.result = self.timer = None
        view = ScrollableResults(win)
        view.pack(fill='both', expand=True)
        body = view.content
        body.configure(padding=14)
        self.status = tk.StringVar(value='按当前补偿网络选配。预览后再决定是否应用。')
        self.heading = ttk.Label(body, textvariable=self.status, foreground='#0A5869')
        self.heading.pack(fill='x', pady=(0, 6))
        form = ttk.Frame(body)
        form.pack(fill='x')
        self.fields = {}
        def current(key):
            try:
                return app.get_param(key)
            except (ValueError, tk.TclError):
                return None
        entries = [
            ('fc_Hz', '目标穿越 / Hz', current('fc_target')),
            ('pm_deg', '目标裕度 / °', current('pm_target')),
            ('band_pct', '频率偏差 ±%', 25),
            ('transient_V', '阶跃上限 / mV', None),
            ('r_pct', '电阻 E24 ±%', 1),
            ('c_pct', '电容 E12 ±%', 10),
            ('gain_pct', 'CTR 或 gm ±%', 0)]
        for i, (key, label, value) in enumerate(entries):
            col, row = i % 4, i // 4 * 2
            form.columnconfigure(col, weight=1, uniform='field')
            ttk.Label(form, text=label).grid(column=col, row=row, sticky='w', padx=4)
            var = self.fields[key] = tk.StringVar(value='' if value is None else f'{value:g}')
            ttk.Entry(form, width=10, textvariable=var).grid(column=col, row=row+1, sticky='ew', padx=4, pady=(1, 5))
            var.trace_add('write', self._edited)
        if app._comp_key().startswith('tl431'):
            from optocoupler_ui import open_model
            ttk.Button(form, text='光耦模型', command=lambda: open_model(app, win)).grid(
                row=3, column=3, padx=4, sticky='ew')
        hint = ttk.Label(body, text='阶跃上限留空沿用工程值，填入时取更严者。角点要求闭环稳定、全部穿越裕度 > 45°，'
                         '并满足频率上限和已设阶跃限值。')
        hint.pack(fill='x', pady=(2, 8))
        actions = ttk.Frame(body)
        actions.pack(fill='x')
        self.start_button = ttk.Button(actions, text='开始选配', command=self.start, style='Accent.TButton')
        self.start_button.pack(side='left')
        self.cancel_button = ttk.Button(actions, text='取消', command=self.cancel, state='disabled')
        self.cancel_button.pack(side='left', padx=6)
        self.apply_button = ttk.Button(actions, text='应用到当前设计', command=self.apply, state='disabled')
        self.apply_button.pack(side='right')
        self.parts = ttk.Label(body, text='等待选配', foreground='#154C8C')
        self.parts.pack(fill='x', pady=8)
        headers = ('方案', '输入', '穿越频率', '最小裕度', '阶跃峰峰值', '标称检查')
        self.table = ttk.Treeview(body, columns=headers, show='headings', height=4, selectmode='none')
        for name, width in zip(headers, (70, 85, 138, 112, 148, 97)):
            self.table.heading(name, text=name)
            self.table.column(name, width=width, minwidth=50, anchor='center')
        self.table.tag_configure('risk', foreground='#A44113')
        self.table.tag_configure('best', foreground='#006456', background='#EBF8F6')
        self.table.pack(fill='x')
        self.detail = tk.Label(body, font='TkDefaultFont', anchor='nw', justify='left',
                               padx=8, pady=6, foreground='#213952', background='#F4F8FC')
        self.detail.pack(fill='x', pady=(8, 0))
        line = font.nametofont('TkDefaultFont').metrics('linespace')
        def resize(event):
            for widget in (self.heading, self.parts, hint, self.detail):
                widget.configure(wraplength=max(300, event.width-56))
        body.bind('<Configure>', resize)
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        width, height = min(max(960, line*48), sw-50), min(max(760, line*37), sh-95)
        win.geometry(f'{width}x{height}+{(sw-width)//2}+{max(0,(sh-height)//2-30)}')
        self.worker = LatestCalculationWorker(cache_size=0)

    def _details(self, message):
        self.detail.configure(text=message)

    def _edited(self, *_):
        if self.result is not None or self.timer is not None:
            self.cancel()
            self.status.set('设置已修改，请重新选配。')

    def cancel(self):
        self.worker.invalidate()
        if self.timer is not None:
            self.window.after_cancel(self.timer)
        self.timer = self.result = None
        self.start_button.configure(state='normal')
        self.cancel_button.configure(state='disabled')
        self.apply_button.configure(state='disabled')
        self.status.set('已取消，当前设计保持原样。')
        self.table.delete(*self.table.get_children())
        self.parts.configure(text='等待选配')
        self._details('')

    def start(self):
        self.cancel()
        try:
            spec = self.app._config_dict()
            self.revision = getattr(self.app, '_design_load_revision', 0)
            inputs = {k: v.get().strip() for k, v in self.fields.items()}
            mv = inputs.pop('transient_V')
            targets = {k: float(v) for k, v in inputs.items()}
            if mv:
                targets['transient_V'] = float(mv)*1e-3
        except (ValueError, tk.TclError) as exc:
            self.status.set(f'请检查输入及工程参数。{exc}')
            return
        self.status.set('正在读取工况和补偿网络…')
        self.start_button.configure(state='disabled')
        self.cancel_button.configure(state='normal')
        messages = self.messages = queue.SimpleQueue()

        def work(data, cancelled):
            def progress(stage, i, n):
                messages.put(f'{stage}   {i} / {n}')
            return design_compensation(data, targets, progress=progress, cancelled=cancelled)

        self.worker.submit('compensate', spec, work)
        self.timer = self.window.after(60, self._poll)

    def _poll(self):
        self.timer = None
        while not self.messages.empty():
            self.status.set(self.messages.get())
        try:
            job = self.worker.results.get_nowait()
        except queue.Empty:
            self.timer = self.window.after(60, self._poll)
            return
        self.start_button.configure(state='normal')
        self.cancel_button.configure(state='disabled')
        result = self.result = job.value or {}
        if job.error or 'selection' not in result:
            self.status.set(f"未能选配。{job.error or result.get('message') or '请检查数值和模型范围'}")
            return
        parts, rows, details = _summary(result)
        self.parts.configure(text=parts)
        for row in rows:
            tag = 'risk' if row[-1] == '需复核' else 'best' if row[0] == '候选' else 'current'
            self.table.insert('', 'end', values=row, tags=(tag,))
        self._details(details)
        if result['ok']:
            self.status.set('可应用。标称满足已设目标，所查角点满足硬性要求。' +
                            ('未设阶跃上限。' if not result['targets']['transient_V'] else '') +
                            ('部分角点偏离标称整定目标。' if result['selection']['corners']['off_target_endpoints'] else ''))
            self.apply_button.configure(state='normal')
        else:
            self.status.set('需复核。下表列出本轮最接近的方案，当前设计保持原样。')

    def apply(self):
        app = self.app
        self.apply_button.configure(state='disabled')
        try:
            if not self.result or self.revision != getattr(app, '_design_load_revision', 0):
                raise ValueError('设计单元已切换，请重新选配。')
            original = app._config_dict()
            project = compensation_project(original, self.result)
            changes = self.result['updates']
            saved = {k:app.get_param(k) for k in changes if k != '__comp'}

            def assign(values, state):
                for k in saved:
                    if k == 'pm_target':
                        app.params[k].set(values[k])
                    else:
                        app.set_param(k, values[k])
                app._apply_comp_state(state)
            try:
                assign(project, project['__comp'])
                if not app.request_update():
                    raise ValueError('无法提交重算，请检查工程参数。')
            except Exception:
                assign(saved, original['__comp'])
                app.request_update()
                raise
        except (KeyError, ValueError, RuntimeError, tk.TclError) as exc:
            self.status.set(f'未应用。{exc}')
            return
        app.tune_result.set('已按标准阻容更新，具体数值见「补偿参数」。')
        app.comp_result.set('已按所列阻容反推并写入环路，修改后可重新反推。')
        self.status.set('已应用并提交重算。确认结果后可保存工程。')

    def close(self):
        self.worker.close()
        if self.timer is not None:
            self.window.after_cancel(self.timer)
        self.app._comp_picker = None
        self.window.destroy()
