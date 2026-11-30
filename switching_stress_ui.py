"""QR turn-off stress inputs and existing acceptance evidence."""
from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from scrollable_results import ScrollableResults


_VALUES = (
    ('temperature_C', '曲线测试温度 / °C', 1.),
    ('leakage_H', '局部换流漏感 / nH（选填）', 1e9),
    ('qrr_C', '反向恢复 Qrr / nC', 1e9),
    ('trr_s', '反向恢复 trr / ns', 1e9),
    ('edge_rise_s', '阻断建立时间 / ns（留空取主 MOS tr，0 为阶跃）', 1e9),
)
_CAPACITANCE_SOURCES = {'curve':'规格书曲线', 'vendor_junction':'原厂结模型'}


def _note(parent, text):
    label = ttk.Label(parent, text=text, style='Muted.TLabel', justify='left')
    label.pack(fill='x', pady=(3, 6))
    label.bind('<Configure>', lambda event: label.configure(wraplength=max(200, event.width - 8)))
    return label


def _entry(parent, row, title, var, **kwargs):
    ttk.Label(parent, text=title).grid(row=row, column=0, sticky='w', padx=(0, 8), pady=3)
    field = ttk.Entry(parent, textvariable=var, **kwargs)
    field.grid(row=row, column=1, sticky='ew', pady=3)
    parent.columnconfigure(1, weight=1)
    return field


def _curve_text(points):
    return '\n'.join(f'{voltage:.12g}, {capacitance * 1e12:.12g}' for voltage, capacitance in points)


def _read_curve(text):
    if not text.strip():
        return []
    from simple_curves import parse_points
    rows = [re.split(r'[,;\s]+', line.strip()) for line in text.splitlines() if line.strip()]
    return [[v, c / 1e12] for v, c in parse_points(rows)]


class _DevicePage:
    def __init__(self, parent, ref, curve_config, vendor_config, identity):
        self.ref = ref
        self.diode = ref != 'Q1'
        self.pins = ('A', 'K') if self.diode else ('D', 'G', 'S')
        self.library_choice = None
        self.original_library = vendor_config
        self.fields = {}
        self.part = tk.StringVar(value=curve_config.get('part_number') or vendor_config.get('part_number') or identity.get('model', ''))
        self.source = tk.StringVar(value=curve_config.get('source', ''))
        self.path = tk.StringVar(value=vendor_config.get('path', ''))
        self.symbol = tk.StringVar(value=vendor_config.get('subcircuit', ''))
        self.order = tk.StringVar(value=','.join(vendor_config.get('pins', self.pins)))
        self.manufacturer = tk.StringVar(value=vendor_config.get('manufacturer') or identity.get('manufacturer', ''))
        self.url = tk.StringVar(value=vendor_config.get('source_url', ''))
        self.host = host = ttk.Frame(parent, padding=10)
        host.pack(fill='x')

        common = ttk.Frame(host)
        common.pack(fill='x')
        _entry(common, 0, '模型对应型号', self.part)
        calc = ttk.LabelFrame(host, text='计算参数', padding=8)
        calc.pack(fill='x', pady=6)
        _entry(calc, 0, '规格书来源 / 图表 / 条件', self.source)
        if self.diode:
            self.recovery = tk.StringVar(value=curve_config.get('recovery_conditions', ''))
            _entry(calc, 1, '恢复条件 If、di/dt、温度', self.recovery)
            self.capacitance_source = tk.StringVar(
                value=_CAPACITANCE_SOURCES[curve_config.get('capacitance_source','curve')])
            ttk.Label(calc,text='结电容来源').grid(row=7,column=0,sticky='w',pady=3)
            ttk.Combobox(calc,textvariable=self.capacitance_source,state='readonly',
                         values=tuple(_CAPACITANCE_SOURCES.values())).grid(row=7,column=1,sticky='ew',pady=3)
        for index, (key, title, scale) in enumerate(_VALUES[:2] if not self.diode else _VALUES, 2):
            value = curve_config.get(key)
            var = self.fields[key] = tk.StringVar(value='' if value is None else f'{value * scale:.12g}')
            _entry(calc, index, title, var)
        curve = ttk.Frame(host)
        curve.pack(fill='x', pady=4)
        ttk.Label(curve, text='Cj：VR / V, Cj / pF' if self.diode else 'Coss：VDS / V, Coss / pF').pack(side='left')
        ttk.Button(curve, text='导入 CSV / JSON…', command=self._load_curve).pack(side='right')
        self.curve = ScrolledText(host, height=5, width=30, wrap='none')
        self.curve.pack(fill='x')
        self.curve.insert('1.0', _curve_text(curve_config.get('capacitance_curve', ())))

        vendor = ttk.LabelFrame(host, text='原厂器件子电路 · LTspice', padding=8)
        vendor.pack(fill='x', pady=8)
        _entry(vendor, 0, '模型文件', self.path, state='readonly')
        ttk.Button(vendor, text='选择…', command=self._load_library).grid(row=0, column=2, padx=(6, 0))
        ttk.Button(vendor, text='清除', command=self._clear_library).grid(row=0, column=3, padx=(6, 0))
        ttk.Label(vendor, text='子电路名称').grid(row=1, column=0, sticky='w', pady=3)
        self.symbol_box = ttk.Combobox(vendor, textvariable=self.symbol, values=[self.symbol.get()] if self.symbol.get() else (), state='readonly')
        self.symbol_box.grid(row=1, column=1, sticky='ew', pady=3)
        _entry(vendor, 2, '子电路引脚顺序', self.order)
        _entry(vendor, 3, '制造商', self.manufacturer)
        _entry(vendor, 4, '原厂模型来源 HTTPS', self.url)

    def _load_curve(self):
        path = filedialog.askopenfilename(parent=self.host, title='选择两列曲线（V、pF）',
            filetypes=[('两列曲线', '*.csv *.json')])
        if not path:
            return
        try:
            from simple_curves import read_simple
            data = read_simple(path)
            if not data or len(data['curves']) != 1:
                raise ValueError('请选择一条曲线，首列 V，第二列 pF。')
            points = data['curves'][0]['points']
        except (OSError, ValueError, TypeError, KeyError) as exc:
            messagebox.showerror('导入电容曲线', str(exc), parent=self.host)
            return
        self.curve.delete('1.0', 'end')
        self.curve.insert('1.0', _curve_text([(v, c / 1e12) for v, c in points]))
        if not self.source.get().strip():
            self.source.set(Path(path).name)

    def _load_library(self):
        path = filedialog.askopenfilename(parent=self.host, title='选择原厂 SPICE 库',
            filetypes=[('SPICE 库', '*.lib *.sub *.cir *.mod *.txt'), ('所有文件', '*.*')])
        if not path:
            return
        try:
            from vendor_spice_models import inspect_subcircuits, library_sha256
            symbols = [name for name, count in inspect_subcircuits(path).items() if count == len(self.pins)]
            if not symbols:
                raise ValueError(f'库中未找到 {len(self.pins)} 引脚的子电路。')
            digest = library_sha256(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror('导入原厂模型', str(exc), parent=self.host)
            return
        self.library_choice = digest
        self.path.set(str(Path(path).resolve()))
        self.symbol_box.configure(values=symbols)
        self.symbol.set(symbols[0] if len(symbols) == 1 else '')

    def _clear_library(self):
        self.library_choice = None
        self.path.set('')
        self.symbol.set('')
        self.symbol_box.configure(values=())

    def read(self):
        curve = _read_curve(self.curve.get('1.0', 'end-1c'))
        part = self.part.get().strip()
        calc = None
        vendor_junction = self.diode and self.capacitance_source.get()==_CAPACITANCE_SOURCES['vendor_junction']
        if curve or vendor_junction:
            if not part or (curve and not self.source.get().strip()):
                raise ValueError('请记录器件型号和规格书来源。')
            calc = dict(part_number=part, source=self.source.get().strip())
            if curve:
                calc['capacitance_curve'] = curve
            if vendor_junction:
                calc['capacitance_source'] = 'vendor_junction'
            for key, _, scale in _VALUES:
                var = self.fields.get(key)
                if var is not None and var.get().strip():
                    calc[key] = float(var.get()) / scale
            if self.diode and self.recovery.get().strip():
                calc['recovery_conditions'] = self.recovery.get().strip()
        elif self.source.get().strip() or any(var.get().strip() for var in self.fields.values()):
            raise ValueError('请填写完整的电容曲线，或清空计算参数。')
        vendor = None
        if self.path.get():
            vendor = dict(path=self.path.get(), subcircuit=self.symbol.get(),
                          pins=re.split(r'[,;\s]+', self.order.get().strip().upper()),
                          manufacturer=self.manufacturer.get().strip(), part_number=part,
                          source_url=self.url.get().strip())
            digest = self.library_choice or self.original_library.get('sha256')
            if digest:
                vendor['sha256'] = digest
        if vendor_junction and (not vendor or not vendor.get('sha256')):
            raise ValueError('原厂结模型需要绑定并校验同型号的原厂模型文件。')
        return calc, vendor


def open_editor(app):
    existing = getattr(app, '_switching_stress_editor', None)
    if existing is not None and existing.winfo_exists():
        existing.lift()
        return existing
    try:
        p = app.get_params(check_curve_sources=False)
    except (ValueError, TypeError, tk.TclError) as exc:
        messagebox.showerror('开关应力模型', str(exc), parent=app.root)
        return None
    if p['topology'] != 'QR-FLYBACK':
        return None
    revision = getattr(app, '_design_load_revision', 0)
    raw = getattr(app, '_parasitic_config', {})
    calc = raw.get('switching_stress') or {}
    vendor = raw.get('vendor_models') or {}
    refs = ['Q1'] + [f'D_O{i}' for i in range(1, len(p.get('outputs') or [None]) + 1)]
    from component_management import normalize_management
    items = normalize_management(p.get('component_management')).get('items', {})
    win = tk.Toplevel(app.root)
    app._switching_stress_editor = win
    win.title('准谐振反激 · 开关应力模型')
    win.transient(app.root)
    win.geometry(f'{min(980, win.winfo_screenwidth() - 40)}x{min(840, win.winfo_screenheight() - 100)}')
    win.minsize(580, 420)
    header = ttk.Frame(win, padding=(12, 8))
    header.pack(fill='x')
    ttk.Label(header, text='Q1 漏源电压与副边整流管反向应力', style='ResultConclusion.TLabel').pack(fill='x')
    _note(header, '计算使用器件曲线与换流寄生。整流管可选绑定后的原厂结模型。曲线从 0 V 开始，第二列用 pF。Qrr 留空表示待补，SiC 可按资料填 0。')
    enabled = tk.BooleanVar(value=bool(calc.get('enabled')))
    ttk.Checkbutton(header, text='启用开关应力计算及对比', variable=enabled).pack(anchor='w')
    from parasitic_ui import open_editor as open_parasitics
    ttk.Button(header, text='设置绕组与 PCB 寄生 / 吸收…',
               command=lambda: open_parasitics(app)).pack(anchor='w', pady=(4, 0))
    footer = ttk.Frame(win, padding=(12, 8))
    footer.pack(side='bottom', fill='x')
    tabs = ttk.Notebook(win)
    tabs.pack(fill='both', expand=True, padx=12)
    pages = {}
    for ref in refs:
        view = ScrollableResults(tabs)
        tabs.add(view, text=ref)
        pages[ref] = _DevicePage(view.content, ref, calc.get('devices', {}).get(ref, {}),
                                 vendor.get(ref, {}), items.get(ref, {}))

    def apply():
        try:
            if revision != getattr(app, '_design_load_revision', 0):
                raise ValueError('当前工程已变更，请重新打开模型设置。')
            current = app.get_params(check_curve_sources=False)
            if current['topology'] != 'QR-FLYBACK' or len(refs) != len(current.get('outputs') or [None]) + 1:
                raise ValueError('当前拓扑或输出路数已变更，请重新打开模型设置。')
            raw_now = dict(app._parasitic_config)
            curves = dict((raw_now.get('switching_stress') or {}).get('devices', {}))
            models = dict(raw_now.get('vendor_models') or {})
            for ref, page in pages.items():
                try:
                    curve, model = page.read()
                except (ValueError, TypeError) as exc:
                    tabs.select(list(tabs.tabs())[refs.index(ref)])
                    raise ValueError(f'{ref} · {exc}') from exc
                for mapping, value in ((curves, curve), (models, model)):
                    if value is None:
                        mapping.pop(ref, None)
                    else:
                        mapping[ref] = value
            for key in ('switching_stress', 'vendor_models'):
                raw_now.pop(key, None)
            if curves or enabled.get():
                raw_now['switching_stress'] = dict(enabled=enabled.get(), devices=curves)
            if models:
                raw_now['vendor_models'] = models
            from parasitics import normalize
            normalized = normalize(raw_now) if raw_now else {}
        except (ValueError, TypeError, OSError, tk.TclError) as exc:
            messagebox.showerror('请核对器件参数', str(exc), parent=win)
            return
        app._parasitic_config = normalized
        app.schedule_update()
        app.status_var.set('开关应力模型已应用。保存工程可保留曲线和模型引用。')
        win.destroy()

    ttk.Button(footer, text='应用并重新计算', command=apply).pack(side='right')
    ttk.Button(footer, text='取消', command=win.destroy).pack(side='right', padx=8)
    ttk.Label(footer, text='模型文件留在本机。工程保存位号、文件引用与来源。').pack(side='left')
    return win


def _diagnostic_cases(spec, bundle, imported, joint):
    from engineering_acceptance import input_fingerprint
    from qr_stress_evidence import stress_rows
    identity = input_fingerprint(spec)
    evidence = None
    stale = False
    if imported and imported.get('evidence'):
        if imported.get('input_fingerprint') == identity:
            evidence = imported['evidence']
        else:
            stale = True
    if not evidence and joint and isinstance(joint.get('adopted_config'), dict):
        if input_fingerprint(joint['adopted_config']) == identity:
            evidence = (joint.get('circuit') or {}).get('evidence')
        else:
            stale = True
    if evidence:
        rows = [(case['voltage'], row) for case in evidence.get('cases', ())
                if not case.get('fault_test')
                for row in stress_rows(case)]
        if rows:
            return rows, '已匹配当前硬件 · 额定换流对照与启动应力'
    rows = []
    if bundle and isinstance(bundle.get('base_spec'), dict) and input_fingerprint(bundle['base_spec']) == identity:
        for case in bundle.get('cases', ()):
            node = ((case.get('result') or {}).get('op') or {}).get('switching_stress') or {}
            rows.extend((case['voltage'], dict(ref=row['ref'], prediction=row, observed={},
                         comparison={'status': '待匹配仿真'})) for row in node.get('rows', ()))
    summary = ('仿真证据与当前工程不匹配' if stale else '待导入当前工程的开关应力仿真证据')
    return rows, summary


def _value(value, unit=''):
    return '—' if value is None else f'{value:.5g}{unit}'


def _detail_text(row):
    from qr_stress_evidence import (peak_for_derating, prediction_source_label, rating_observation_source,
                                    reverse_components, voltage_limit_status)

    pred, obs = row['prediction'], row['observed']
    model = row.get('vendor_model') or {}
    values = [row['ref'] + '  ' + row.get('event_label', '局部应力估算'),
              '计算平台 / 仿真平台  ' + _value(pred.get('plateau_V'), ' V') + '  /  ' + _value(obs.get('plateau_V'), ' V'),
              '仿真振铃频率 / 降额线  ' + _value(obs.get('frequency_Hz'), ' Hz') + '  /  ' + _value(row.get('limit_V'), ' V')]
    if obs:
        values.append('原始窗口最大值  '+_value(obs.get('peak_V'), ' V'))
    if dense := row.get('dense_local_peak'):
        event = '开通后' if dense['event']=='turn_on' else '关断后'
        values.append('局部加密 '+event+'峰值  '+_value(dense['peak_reverse_V'], ' V'))
    if row.get('startup_peak_V') is not None:
        steady = peak_for_derating(row,include_startup=False)
        values.append('额定稳态观测最大  '+_value(steady,' V'))
        start_time = row.get('startup_peak_time_s')
        values.append('启动观察窗峰值  '+_value(row['startup_peak_V'],' V')+
                      (' · '+_value(start_time*1e3,' ms') if start_time is not None else ''))
    peak = peak_for_derating(row)
    if peak is not None:
        values.append('降额校核  '+_value(peak, ' V')+' · '+rating_observation_source(row)+' · '+voltage_limit_status(row))
    if row.get('rating_V') is not None:
        values.append('额定耐压  '+_value(row['rating_V'], ' V'))
    if 'blocking_plateau' in row:
        for part in reverse_components(row):
            values.append(part['label']+'（计算 / 仿真）  '+_value(part['design'], ' V')+' / '+
                          _value(part['simulation'], ' V'))
    if source := prediction_source_label(row):
        values.append(source)
    if model:
        values.append('仿真器件  ' + model['part_number'] + ' · ' + model.get('manufacturer', ''))
    elif obs:
        values.append('仿真器件  通用模型')
    if row.get('next_check'):
        values.append(row['next_check'])
    if row.get('valley_alignment'):
        timing = row['valley_alignment']
        values.append('谷底对齐  ' + timing['status'])
        if timing.get('delay_s') is not None:
            values.append(f"相对原定时  {timing['delay_s'] * 1e6:+.3f} µs")
        scheduled = row.get('scheduled_observed') or {}
        if scheduled:
            values.append('原定时的起点反压 / 峰值  ' + _value(scheduled.get('initial_voltage_V'), ' V') +
                          '  /  ' + _value(scheduled.get('peak_V'), ' V'))
        if timing.get('delay_s') is not None:
            values.append('谷底开通起点反压  ' + _value(obs.get('initial_voltage_V'), ' V'))
        replay = row.get('initial_boundary_replay') or {}
        if replay.get('peak_V') is not None and timing.get('delay_s') is not None:
            values.append('沿用设计平台、代入谷底起点的复算峰值  ' + _value(replay['peak_V'], ' V'))
    values.extend(pred.get('notes') or ())
    return '\n'.join(values)


def show_diagnostics(panel):
    try:
        spec = panel.get_spec()
        rows, summary = _diagnostic_cases(spec, panel.get_range_result(), panel.get_spice_evidence(), panel.get_joint_record())
    except (KeyError, ValueError, TypeError, OSError, tk.TclError) as exc:
        messagebox.showerror('开关应力诊断', str(exc), parent=panel)
        return None
    return _show_results(panel, rows, summary)


def _open_bench_evidence(panel):
    path = filedialog.askopenfilename(parent=panel, title='打开双脉冲应力结果', filetypes=[('应力复核 JSON', '*.json')])
    if not path:
        return
    try:
        from acceptance_evidence_io import LIMIT
        from transformer_geometry import strict_json
        from engineering_acceptance import input_fingerprint
        source = Path(path)
        if source.stat().st_size > LIMIT:
            raise ValueError('应力结果文件超过 32 MiB。')
        data = strict_json(source.read_bytes())
        if not isinstance(data, dict) or data.get('schema') != 'powerdesign-qr-stress-bench-1':
            raise ValueError('请选择双脉冲目录中的 switching_stress_bench.json。')
        if data.get('input_fingerprint') != input_fingerprint(panel.get_spec()):
            raise ValueError('结果与当前工程不匹配，请打开本次生成结果时使用的工程配置。')
        rows = []
        for case in data['cases']:
            alignment = dict(case.get('valley_alignment') or {})
            if not case.get('complete'):
                alignment.pop('delay_s', None)
            scheduled = {row['ref']: row['observed'] for row in
                         (case.get('scheduled_switching_stress') or {}).get('rows', ())}
            for row in (case.get('switching_stress') or {}).get('rows', ()):
                if row['event'] == 'diode_reverse':
                    row = dict(row, valley_alignment=alignment,
                               scheduled_observed=scheduled.get(row['ref']))
                rows.append((case['voltage'], row))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        messagebox.showerror('打开双脉冲结果', str(exc), parent=panel)
        return
    _show_results(panel, rows, '双脉冲局部换流 · ' + ('已匹配当前工程' if data.get('complete') else '部分完成'))


def _show_results(panel, rows, summary):
    from qr_stress_evidence import peak_for_comparison, peak_for_derating

    existing = getattr(panel, '_switching_stress_diagnostics', None)
    if existing is not None and existing.winfo_exists():
        existing.destroy()
    win = tk.Toplevel(panel)
    panel._switching_stress_diagnostics = win
    win.title('准谐振反激 · 开关应力诊断')
    win.transient(panel.winfo_toplevel())
    win.geometry('940x460')
    win.minsize(610, 380)
    host = ttk.Frame(win, padding=12)
    host.pack(fill='both', expand=True)
    ttk.Label(host, text=summary, style='ResultConclusion.TLabel').pack(fill='x', pady=(0, 6))
    ttk.Button(host, text='打开双脉冲结果…', command=lambda: _open_bench_evidence(panel)).pack(anchor='w', pady=(0, 6))
    if not rows:
        _note(host, '在「仿真配置中心 → 电路仿真 → 开关应力模型」按位号填入参数。刷新端点或运行仿真并导入同名工程 ZIP。')
        return win
    columns = ('vin', 'ref', 'scope', 'cal', 'sim', 'delta', 'raw', 'status')
    table = ttk.Frame(host)
    table.pack(fill='x')
    tree = ttk.Treeview(table, columns=columns, show='headings', height=min(8, len(rows)), selectmode='browse')
    for column, title, width in zip(columns, ('输入 / V', '器件', '对照口径', '计算 / V', '同口径仿真 / V',
                                             '偏差 / %', '观测最大 / V', '对照结论'),
                                    (63, 63, 120, 88, 117, 85, 115, 163)):
        tree.heading(column, text=title)
        tree.column(column, width=width, stretch=(column == 'status'))
    vertical = ttk.Scrollbar(table, command=tree.yview)
    vertical.pack(side='right', fill='y')
    tree.pack(side='left', fill='x', expand=True)
    horizontal = ttk.Scrollbar(host, orient='horizontal', command=tree.xview)
    horizontal.pack(fill='x')
    tree.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
    for index, (vin, row) in enumerate(rows):
        peak_label, simulation, compare = peak_for_comparison(row)
        tree.insert('', 'end', iid=str(index), values=(_value(vin), row['ref'], peak_label,
            _value(row['prediction'].get('peak_V')), _value(simulation), _value(compare.get('delta_percent')),
            _value(peak_for_derating(row)), compare['status']))
    text = ScrolledText(host, height=7, width=35, wrap='word')
    text.pack(fill='both', expand=True, pady=(6, 0))

    def selected(_event=None):
        choice = tree.selection()
        if choice:
            text.configure(state='normal')
            text.delete('1.0', 'end')
            text.insert('1.0', _detail_text(rows[int(choice[0])][1]))
            text.configure(state='disabled')

    tree.bind('<<TreeviewSelect>>', selected)
    tree.selection_set('0')
    selected()
    return win
