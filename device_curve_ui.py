"""Model selection and device-specific curve data controls."""
import copy
import tkinter as tk
from tkinter import ttk, messagebox

from device_curve_sources import (TRANSFER, CHARGE, LABELS, targets, source_for,
    curve_for, inferred_settings, source_summary, validate_requests)
from diode_curves import cleanup_message
from mos_curve_ui import MosCurveUI
from diode_curve_ui import DiodeCurveUI
from example_models import MODES, gate_settings, selection, switch_bank

CHOICES = {'跟随默认': None, '固定值估算': 'fixed', '曲线模型': 'curve', '旧跨导兼容': 'legacy'}
COLORS = {'fixed': '#667587', 'curve': '#237544', 'missing': '#B53232', 'warning': '#A25C00'}


class DeviceCurveUI(MosCurveUI, DiodeCurveUI):
    def _curve_context(self):
        p = self._diode_context()
        try:
            gfs = self.get_param('gfs')
        except (tk.TclError, ValueError):
            gfs = 0.
        return dict(p, device_curve_settings=self._device_curve_settings,
                    device_luts=self._device_luts,
                    mos_miller_mode=self.params['mos_miller_mode'].get(), gfs=gfs,
                    mos_charge_mode=self.params['mos_charge_mode'].get(),
                    mos_miller_curve=self._mos_miller_curve, mos_charge_curve=self._mos_charge_curve,
                    diode_curves=self._diode_curves)

    def _validate_curve_requests(self):
        if self._topo_key() != 'LLC':
            validate_requests(self._curve_context())

    def _build_device_curve_controls(self, frame, row):
        frame.columnconfigure(0, weight=1)
        from capacitor_ui import CapacitorModelPicker
        from model_precision_ui import PrecisionPanel, UsagePanel, tab_bar, wrap
        self._precision_page = tk.StringVar(frame, 'grades')
        terms = ('多维 特性表 查表 LUT 导入 器件 模型 精度 可信度 等级 L1 L2 L3 L4 L5 原厂 SPICE 验证 拟合 辨识 实测 '
                 '磁件 变压器 控制器 电阻 半导体 MOS 二极管 Q1 Vgs Id Qg Vf If LLC Rds Coss Rd Cj '
                 '输入 输出 电容 RLC 固定值 固定参数 阻抗曲线 C_IN C_O')
        self._example_mode = tk.StringVar(frame)
        presets = ttk.Frame(frame)
        presets.grid(row=row, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        self._example_buttons = {}
        for i, (mode, name) in enumerate(MODES.items()):
            presets.columnconfigure(i, weight=1, uniform='preset')
            button = ttk.Radiobutton(presets, text=name, style='LoopView.Toolbutton', width=1,
                                     variable=self._example_mode, value=mode,
                                     command=lambda key=mode: self._select_example_mode(key))
            button.grid(row=0, column=i, sticky='ew', padx=1)
            self._example_buttons[mode] = button
        self._register_param_extra(frame, [presets], text=terms+' 示例 档位 单工况曲线 多维特性',
                                   predicate=lambda: bool(selection(self._device_luts)))
        row += 1
        self._usage_panel = UsagePanel(frame, self._param_summary_vars['curves'])
        self._usage_panel.grid(row=row, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        self._register_param_extra(frame, [self._usage_panel], text=terms+' 本次计算 实际采用 模型档位')
        row += 1
        tabs = tab_bar(frame, self)
        tabs.grid(row=row, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        self._register_param_extra(frame, [tabs], text=terms)
        def page(widget, name, *, llc=None):
            widget.grid(row=row+2, column=0, columnspan=4, sticky='ew', pady=(0, 5))
            self._register_param_extra(frame, [widget], text=terms, predicate=lambda: (
                self._precision_page.get() == name and (llc is None or (self._topo_key() == 'LLC') == llc)))

        self._precision_panel = PrecisionPanel(frame, self)
        page(self._precision_panel, 'grades')
        self._cap_model_picker = CapacitorModelPicker(frame, self._capacitor_model_banks)
        page(self._cap_model_picker, 'caps')
        panel = ttk.Frame(frame)
        page(panel, 'chips', llc=False)
        self._curve_global = tk.StringVar(value='fixed')
        self._curve_summary = tk.StringVar()
        self._curve_summary_label = ttk.Label(panel, textvariable=self._curve_summary, wraplength=310,
                                              justify='left', style='ResultConclusion.TLabel')
        self._curve_summary_label.pack(fill='x', pady=(0, 4))
        self._legacy_curve_choices = ttk.Frame(panel)
        self._legacy_curve_choices.pack(fill='x')
        modes = ttk.Frame(self._legacy_curve_choices)
        modes.pack(fill='x')
        for value, text in (('fixed', '统一固定值'), ('curve', '统一曲线')):
            ttk.Radiobutton(modes, text=text, value=value, variable=self._curve_global,
                            style='CurveMode.TRadiobutton', command=self._choose_global_curve_mode).pack(side='left', expand=True, pady=2)
        wrap(ttk.Label(self._legacy_curve_choices, text='统一设置会停用半导体多维表并重置逐项选择。单独调整可选中下表一行。',
                  style='Muted.TLabel', wraplength=310, justify='left')).pack(fill='x', pady=4)
        box = ttk.Frame(panel); box.pack(fill='x')
        self._curve_tree = ttk.Treeview(box, columns=('object', 'kind', 'state'), show='headings',
                                       height=7, selectmode='browse', takefocus=True)
        for key, title, width in (('object', '器件 / 输出', 90), ('kind', '计算项', 100), ('state', '模型 / 状态', 112)):
            self._curve_tree.heading(key, text=title)
            self._curve_tree.column(key, width=width, minwidth=60)
        for tag, color in COLORS.items():
            self._curve_tree.tag_configure(tag, foreground=color)
        scroll = ttk.Scrollbar(box, command=self._curve_tree.yview)
        self._curve_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y'); self._curve_tree.pack(fill='x')
        self._curve_tree.bind('<<TreeviewSelect>>', lambda _e: self._curve_selection_note())
        self._curve_detail = tk.StringVar()
        ttk.Label(panel, textvariable=self._curve_detail, wraplength=310, justify='left',
                  style='Muted.TLabel').pack(fill='x', pady=3)
        edit = ttk.Frame(panel)
        edit.pack(fill='x')
        self._curve_row_source = tk.StringVar(value='跟随默认')
        self._curve_source_combo = ttk.Combobox(edit, textvariable=self._curve_row_source, width=10,
                                               values=tuple(CHOICES)[:3], state='readonly')
        self._curve_source_combo.pack(side='left', fill='x', expand=True)
        self._curve_source_combo.bind('<<ComboboxSelected>>', self._choose_row_curve_source)
        ttk.Button(edit, text='曲线数据…', style='Compact.TButton',
                   command=self._open_selected_curve).pack(side='left', padx=(4, 0))
        def fit(event):
            width = max(180, event.width - 8)
            for child in panel.winfo_children():
                if isinstance(child, ttk.Label): child.configure(wraplength=width)
        panel.bind('<Configure>', fit)
        llc_note = wrap(ttk.Label(frame, text='LLC 周期求解使用固定桥臂参数，多维模型可分别修正整桥 MOS 和整流器导通损耗。'
                                  '要核对原厂模型，请在「器件等级」选中位号，打开「原厂模型库」。',
                                  style='Muted.TLabel', wraplength=310, justify='left'))
        page(llc_note, 'chips', llc=True)
        self._lut_button=ttk.Button(frame,text='多维模型与特性库…',command=self._open_device_luts)
        self._lut_button.grid(row=row+1,column=0,columnspan=4,sticky='ew',pady=(0,5))
        self._register_param_extra(frame,[self._lut_button],text=terms)
        self._curve_signature = None
        return row + 3

    def _open_device_luts(self,ref=None,parent=None):
        from device_lut_ui import open_editor
        if ref is None:
            page=self._precision_page.get()
            if page=='grades':
                ref=self._precision_panel.current
            elif page=='chips':
                ref=(self._selected_curve_row() or {}).get('ref')
            elif page=='caps':
                ref=self._cap_model_picker.device.get()
        return open_editor(self,ref,parent)

    def _show_precision_page(self, page):
        previous = getattr(self, '_shown_precision_page', 'grades')
        self._precision_page.set(page)
        self._shown_precision_page = page
        hub = self._precision_panel
        ref = hub.current
        if previous == 'grades' and page == 'caps':
            self._cap_model_picker.select_reference(ref)
        elif previous == 'grades' and page == 'chips':
            choice = next((r['target'] for r in self._curve_rows if r['ref'] == ref), None)
            if choice and self._curve_tree.exists(choice):
                self._curve_tree.selection_set(choice)
                self._curve_tree.focus(choice)
                self._curve_tree.see(choice)
                self._curve_selection_note()
        elif page == 'grades':
            if previous == 'caps':
                ref = self._cap_model_picker.device.get()
            elif previous == 'chips' and self._topo_key() != 'LLC':
                ref = (self._selected_curve_row() or {}).get('ref')
            if ref:
                hub.current = ref
            hub.refresh()
            hub.focus_ref(ref)
        self._filter_parameter_panel(refresh_rows=False)

    def _open_precision_action(self, ref, action):
        if not self._snapshot_valid:
            return
        self._refresh_components(sync_topology=False)
        editor = self._bom_editor
        if not editor.select_ref(ref):
            return
        if action == 'library':
            return editor.open_vendor_library()
        if action == 'grade':
            return editor.edit_evidence()
        self._ensure_topology_scene()
        self._show_topology_selection(ref)
        self.nb.select(self.tab_bom)

    def _open_selected_curve(self):
        item = self._selected_curve_row()
        if item:
            kind = 'mos' if item['target'] in (TRANSFER, CHARGE) else item['kind']
            if kind == 'freewheel':
                kind = 'rectifier'
            self._open_curve_data(kind, item.get('rail'), item['target'])

    def _capacitor_model_banks(self):
        if 'input' not in self._cap_editors or 'output' not in self._cap_editors:
            return {}
        banks = {'输入': self._cap_editors['input']}
        if self._multiple_active():
            banks.update({f'OUT{index+1}': editor
                          for index, editor in self._inline_cap_editors.items() if self._inline_output_visible(index)})
        else:
            # A single-output PSR still uses the winding designators C_O1A, C_O1B…
            self._cap_editors['output'].rail = 1 if self._psr_active() else 0
            banks['输出'] = self._cap_editors['output']
        return banks

    def _device_data_rows(self, kind, rail):
        if self._topo_key() == 'LLC':
            return []
        if rail is not None and not self._inline_output_visible(rail-1) and not (
                rail == 1 and self._psr_active() and not self._multiple_active()):
            return []
        if kind not in ('mos', 'input') and rail is None and self._multiple_active():
            return []
        rows = targets(self._curve_context())
        if kind == 'mos':
            return [item for item in rows if item['target'] in (TRANSFER, CHARGE)]
        if kind == 'input':
            return [item for item in rows if item['kind'] == 'input']
        allowed = ('rectifier', 'freewheel') if kind == 'rectifier' else (kind,)
        return [item for item in rows if item['kind'] in allowed and (rail is None or item.get('rail') == rail)]

    def _build_device_curve_data_button(self, frame, row, label, kind, rail=None):
        button = ttk.Button(frame, text=label, command=lambda: self._open_curve_data(kind, rail))
        button.grid(row=row, column=0, columnspan=4, sticky='ew', pady=4)
        self._register_param_extra(frame, [button], text=label+' 导入 预览 解绑 CSV JSON',
                                   predicate=lambda: bool(self._device_data_rows(kind, rail)))
        if kind == 'mos':
            four = ttk.Button(frame, text='查看 MOS Vinmin / Vinmax 四工况…', command=self._show_mos_four)
            four.grid(row=row+1, column=0, columnspan=4, sticky='ew', pady=3)
            self._register_param_extra(frame, [four], text='MOS Vinmin Vinmax 四工况',
                                       predicate=lambda:self._topo_key() != 'LLC')
            return row+2
        return row+1

    def _open_curve_data(self, kind, rail, target=None):
        rows = self._device_data_rows(kind, rail)
        if not rows:
            return
        previous = getattr(self, '_curve_data_dialog', None)
        if previous is not None and previous.winfo_exists():
            previous.destroy()
        from simple_curve_ui import _place_dialog
        dialog = tk.Toplevel(self.root)
        self._curve_data_dialog = dialog
        dialog.title('器件曲线数据')
        dialog.transient(self.root)
        content = ttk.Frame(dialog, padding=12)
        content.pack(fill='both', expand=True)
        state = tk.StringVar()
        ttk.Label(content, textvariable=state, style='ResultConclusion.TLabel',
                  wraplength=420, justify='left').pack(fill='x', pady=(0, 6))
        picker = ttk.Combobox(content, state='readonly', width=42,
                             values=[row['ref']+' · '+row['role'] for row in rows])
        picker.pack(fill='x')
        picker.current(next((i for i, row in enumerate(rows) if row['target'] == target), 0))
        detail = tk.StringVar()
        ttk.Label(content, textvariable=detail, wraplength=420, justify='left').pack(fill='x', pady=10)

        def current():
            return rows[picker.current()]

        def refresh(_event=None):
            item = current()
            p = self._curve_context()
            model = source_for(p, item['target'])
            curve = curve_for(p, item['target'])
            headline, _, body = self._curve_data_note(item, p).partition('\n')
            state.set(headline)
            detail.set(body)
            preview.state(['!disabled'] if curve else ['disabled'])
            unbind.state(['!disabled'] if curve and model != 'curve' else ['disabled'])
            if kind != 'mos':
                reuse.state(['!disabled'] if curve else ['disabled'])

        def run(action):
            dialog.grab_release()
            child = action(current())
            if child is None:
                dialog.grab_set()
                refresh()
                return

            def return_to_data(event):
                if event.widget is child and dialog.winfo_exists():
                    dialog.grab_set()
                    refresh()

            child.bind('<Destroy>', return_to_data, add='+')
            child.grab_set()

        actions = ttk.Frame(content)
        actions.pack(fill='x')
        ttk.Button(actions, text='导入 / 替换…', command=lambda: run(self._import_selected_curve)).pack(side='left')
        preview = ttk.Button(actions, text='预览曲线…', command=lambda: run(self._preview_selected_curve))
        preview.pack(side='left', padx=4)
        unbind = ttk.Button(actions, text='解除绑定…', command=lambda: run(self._unbind_selected_curve))
        unbind.pack(side='left')
        ttk.Button(content,text='多维模型与特性库…',
                   command=lambda:run(lambda item:self._open_device_luts(item['ref'],dialog))).pack(fill='x',pady=(6,0))
        if kind != 'mos':
            reuse = ttk.Button(content, text='复用到其他二极管…', command=lambda: run(self._reuse_diode_curve))
            reuse.pack(anchor='w', pady=(6, 0))
        ttk.Button(content, text='关闭', command=dialog.destroy).pack(anchor='e', pady=(6, 0))
        picker.bind('<<ComboboxSelected>>', refresh)
        refresh()
        _place_dialog(dialog, self.root)
        dialog.grab_set()
        return dialog

    def _ensure_curve_settings(self):
        if not self._device_curve_settings:
            self._device_curve_settings = inferred_settings(self._curve_context())

    def _sync_curve_source_params(self):
        if not self._device_curve_settings: return
        self._curve_binding_busy = True
        try:
            p = self._curve_context()
            self.params['mos_miller_mode'].set({'fixed':'manual', 'curve':'curve', 'legacy':'gfs'}[source_for(p, TRANSFER)])
            self.params['mos_charge_mode'].set('curve' if source_for(p, CHARGE) == 'curve' else 'manual')
        finally:
            self._curve_binding_busy = False

    def _curve_sources_changed(self):
        self._sync_curve_source_params()
        self._curve_signature = None
        self._filter_params()
        if not self._building: self.schedule_update()

    def _choose_global_curve_mode(self):
        # Clicking either choice deliberately resets all per-row exceptions.
        self._device_curve_settings = dict(mode=self._curve_global.get(), overrides={})
        for key,b in self._device_luts.items():
            if key.startswith(('Q','D')):
                b['enabled']=False
        self._curve_sources_changed()

    def _select_example_mode(self, mode):
        from capacitor_impedance import CURVE_FIELD, MODE_FIELD
        self._device_luts = switch_bank(self._device_luts, mode)
        self._device_curve_settings = gate_settings(mode, self._mos_miller_curve, self._mos_charge_curve)
        for editor in self._capacitor_model_banks().values():
            for cap in editor.values:
                if cap.get(CURVE_FIELD):
                    cap[MODE_FIELD] = 'fixed' if mode == 'fixed' else 'curve'
        self._curve_sources_changed()

    def _sync_example_mode(self):
        from example_models import describe
        caps = (cap for editor in self._capacitor_model_banks().values() for cap in editor.values)
        state = describe(self._device_luts, self._device_curve_settings,
                         self._mos_miller_curve, self._mos_charge_curve, caps)
        legacy = self._legacy_curve_choices
        if not state:
            self._example_mode.set('')
            if not legacy.winfo_manager():
                legacy.pack(fill='x', after=self._curve_summary_label)
            return
        if legacy.winfo_manager():
            legacy.pack_forget()
        self._example_mode.set(state['mode'])

    def _set_curve_override(self, target, source):
        if target+':vf' in self._device_luts:
            self._device_luts[target+':vf']['enabled']=False
        self._ensure_curve_settings()
        overrides = self._device_curve_settings['overrides']
        if source is None: overrides.pop(target, None)
        else: overrides[target] = source
        self._curve_sources_changed()

    def _choose_row_curve_source(self, _event=None):
        row = self._selected_curve_row()
        if not row:
            return
        selected = self._curve_row_source.get()
        if selected in ('多维表', '单工况曲线'):
            self._sync_device_curve_controls()
            self._open_device_luts(row['ref'])
        else:
            self._set_curve_override(row['target'], CHOICES[selected])

    def _selected_curve_row(self):
        selection = self._curve_tree.selection()
        return next((row for row in getattr(self, '_curve_rows', []) if selection and row['target'] == selection[0]), None)

    def _curve_warning(self, row, curve):
        messages = [cleanup_message(curve)] if row['target'] not in (TRANSFER, CHARGE) else []
        if getattr(self, '_snapshot_valid', False):
            if row['target'] in (TRANSFER, CHARGE):
                gate = getattr(self, '_curve_gate_result', {})
                key = 'extrapolations' if row['target'] == TRANSFER else 'charge_extrapolations'
                if gate.get(key): messages.append('当前工况使用端点趋势外推，请校核。')
            else:
                messages += getattr(self, '_diode_result_models', {}).get(row['target'], {}).get('extrapolations', [])
        return '；'.join(message for message in messages if message)

    def _sync_device_curve_controls(self):
        if not hasattr(self, '_curve_tree') or not hasattr(self, '_inline_output_vars'): return
        self._cap_model_picker.refresh()
        self._sync_example_mode()
        p = self._curve_context()
        self._curve_rows = targets(p)
        settings = self._device_curve_settings or inferred_settings(p)
        self._curve_global.set(settings['mode'])
        rows = []
        missing = 0
        for row in self._curve_rows:
            target = row['target']; source = source_for(p, target); curve = curve_for(p, target)
            if source == 'lut':
                single=self._device_luts[target+':vf'].get('preset')=='curve'
                tag, state='curve','单工况 · Vf' if single else '多维表 · Vf'
            elif source == 'curve' and not curve:
                tag, state = 'missing', '曲线 · 待数据'; missing += 1
            elif source == 'curve':
                tag = 'warning' if self._curve_warning(row, curve) else 'curve'
                state = '曲线 · 需校核' if tag == 'warning' else '曲线已启用'
            else:
                tag, state = 'fixed', LABELS[source] + (' · 已存曲线' if curve else '')
            obj = row['ref']
            if row.get('rail'): obj += f" / OUT{row['rail']}"
            kind = ('Id–Vds' if curve.get('kind')=='output_family' else 'Id–Vgs') if target == TRANSFER else 'Vgs–Qg' if target == CHARGE else 'If–Vf'
            rows.append((target, obj, kind, state, tag))
        signature = tuple(rows)
        if signature != self._curve_signature:
            selection = self._curve_tree.selection()
            self._curve_tree.delete(*self._curve_tree.get_children())
            for target, obj, kind, state, tag in rows:
                self._curve_tree.insert('', 'end', iid=target, values=(obj, kind, state), tags=(tag,))
            if rows:
                target = selection[0] if selection and selection[0] in self._curve_tree.get_children() else rows[0][0]
                self._curve_tree.selection_set(target)
            self._curve_signature = signature
        text = source_summary(p)
        self._curve_summary.set(f'待导入 {missing} 项 · 请在相应器件分组补齐数据。\n{text}'
                                if missing else f'当前模型 · {text}')
        self._curve_summary_label.configure(foreground=COLORS['missing' if missing else 'warning' if '混合' in text else 'curve' if settings['mode']=='curve' else 'fixed'])
        self._precision_panel.refresh()
        if missing:
            self._param_summary_vars['curves'].set(f'半导体曲线待导入 {missing} 项 · 请补齐数据或切换为固定值')
        self._curve_selection_note()

    def _curve_selection_note(self):
        row = self._selected_curve_row()
        if not row: return
        p = self._curve_context(); target = row['target']; curve = curve_for(p, target); source = source_for(p, target)
        settings = self._device_curve_settings or inferred_settings(p)
        override = settings['overrides'].get(target)
        choices=tuple(CHOICES) if override == 'legacy' else tuple(CHOICES)[:3]
        if target.startswith('D'):
            choices+=('多维表',)
        single=source=='lut' and self._device_luts[target+':vf'].get('preset')=='curve'
        self._curve_source_combo.configure(values=choices+(('单工况曲线',) if single else ()))
        self._curve_row_source.set(next((label for label, value in CHOICES.items() if value == override), '跟随默认'))
        if source=='lut':
            self._curve_row_source.set('单工况曲线' if single else '多维表')
        self._curve_detail.set(f"{row['ref']} · {row['role']} · {'单工况曲线' if single else LABELS[source]}")

    def _curve_data_note(self, row, p):
        target = row['target']
        curve, source = curve_for(p, target), source_for(p, target)
        if source=='lut':
            item=self._device_luts[target+':vf']
            if item.get('preset')=='curve':
                return f"单工况曲线 · {row['ref']} · {row['role']}\n{item['table']['model']} · 25 °C。按 If 查 Vf。"
            return f"多维表 · {row['ref']} · {row['role']}\n{item['table']['model']} · {item['temperature_C']:g} °C。当前按 If 和结温查表。"
        axes = row['axes']
        if target == TRANSFER and curve.get('kind') == 'output_family':
            axes = '输出曲线族 · X=Vds / V，Y=Id / A，按 Vgs 分组'
        state = '待导入曲线' if source == 'curve' and not curve else LABELS[source]
        text = f"{state} · {row['ref']} · {row['role']}\n{axes}"
        if curve:
            points = curve.get('points', []) or [pt for trace in curve.get('traces', []) for pt in trace['points']]
            text += f"\n{'当前曲线' if source == 'curve' else '已存但不使用'} · {curve.get('name','未命名曲线')} · {len(points)} 点"
            if points:
                text += f"\nX 范围 {min(pt[0] for pt in points):.5g} 至 {max(pt[0] for pt in points):.5g} · Y 范围 {min(pt[1] for pt in points):.5g} 至 {max(pt[1] for pt in points):.5g}"
            warning = self._curve_warning(row, curve)
            if warning and source == 'curve': text += '\n' + warning
            origin = curve.get('source', {}).get('filename') or curve.get('import_file', {}).get('filename')
            if origin: text += '\n数据文件 · ' + str(origin)
            if curve.get('conditions'): text += '\n测试条件 · ' + str(curve['conditions'])
        elif source == 'curve': text += '\n导入曲线后可计算。若改用固定值，请切换模型。'
        else: text += '\n手动数值在下方 MOS / 对应输出路 / 防反器件参数组编辑。'
        if target == CHARGE:
            text += '\n曲线给出 Qgs、Qgd、Qg(th) 和总 Qg。四个开关事件共用所选参考曲线。'
        elif target == TRANSFER:
            text += '\n按电流反查栅压，作为动态米勒平台的静态近似。'
        else:
            text += '\n曲线用于计算导通损耗。工作点和换流用固定 Vf，Qrr 单独输入。'
            model = getattr(self, '_diode_result_models', {}).get(target)
            if model and getattr(self, '_snapshot_valid', False):
                text += f"\n关键结果 · 导通损耗 {model['P_cond']:.5g} W · 峰值电流 {model['I_max']:.5g} A"
        if source == 'curve' and curve:
            text += '\n要解除绑定，请先在「器件模型精度选择」切换为固定值。'
        return text

    def _import_selected_curve(self, row):
        if row['target'] == TRANSFER: self._import_mos_curve()
        elif row['target'] == CHARGE: self._import_gate_charge()
        else: self._import_diode_curve(row['target'])

    def _unbind_selected_curve(self, row):
        if not row: return
        target = row['target']
        if source_for(self._curve_context(), target) == 'curve':
            return
        if not messagebox.askyesno('解除曲线绑定', f"解除 {row['ref']} · {row['role']} 的曲线绑定？", parent=self.root): return
        self._ensure_curve_settings()
        if target == TRANSFER: self._mos_miller_curve = {}
        elif target == CHARGE: self._mos_charge_curve = {}
        else: self._diode_curves.pop(target, None)
        self._curve_sources_changed()

    def _preview_selected_curve(self, row):
        if not row: return
        curve = curve_for(self._curve_context(), row['target'])
        if not curve: return
        old=getattr(self,'_device_curve_preview',None)
        if old is not None and old.winfo_exists(): old.destroy()
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from simple_curve_ui import _place_dialog
        dialog = tk.Toplevel(self.root); dialog.title(row['ref'] + ' · ' + curve.get('name', '曲线预览'))
        self._device_curve_preview=dialog
        dialog.transient(self.root); dialog.geometry('660x460')
        ttk.Label(dialog, text=f"{row['ref']} · {row['role']}\n数据按坐标轴所标单位显示。",
                  padding=8, justify='left').pack(fill='x')
        figure = Figure(figsize=(6.3, 3.6), dpi=100, tight_layout=True); ax = figure.subplots()
        series = curve.get('traces') or [curve]
        for trace in series:
            ax.plot([pt[0] for pt in trace['points']], [pt[1] for pt in trace['points']], '.-', markersize=3)
        if row['target'] == CHARGE: ax.set(xlabel='Qg / C', ylabel='Vgs / V')
        elif row['target'] == TRANSFER: ax.set(xlabel='Vds / V' if curve.get('kind')=='output_family' else 'Vgs / V', ylabel='Id / A')
        else: ax.set(xlabel='Vf / V', ylabel='If / A')
        ax.grid(alpha=.25)
        ax.set_xscale(curve.get('x_scale','linear')); ax.set_yscale(curve.get('y_scale','linear'))
        canvas = FigureCanvasTkAgg(figure, master=dialog); canvas.get_tk_widget().pack(fill='both', expand=True); canvas.draw_idle()
        def release(event):
            if event.widget is dialog:
                figure.clear()
                self._device_curve_preview=None
        dialog.bind('<Destroy>',release,add='+')
        ttk.Button(dialog, text='关闭', command=dialog.destroy).pack(pady=6)
        _place_dialog(dialog, self.root)
        return dialog

    def _reuse_diode_curve(self, row):
        if not row or row['target'] in (TRANSFER, CHARGE): return
        curve = self._diode_curves.get(row['target'])
        if not curve: return
        from simple_curve_ui import _place_dialog
        dialog = tk.Toplevel(self.root); dialog.title('选择曲线复用目标'); dialog.transient(self.root)
        ttk.Label(dialog, text=f"来源 · {row['ref']} · {curve['name']}\n选择型号和测试条件相同的二极管。确认后更新所选器件的曲线。",
                  wraplength=400, justify='left', padding=10).pack(fill='x')
        choices = {}
        for other in self._curve_rows:
            target = other['target']
            if target in (TRANSFER, CHARGE, row['target']): continue
            var = tk.BooleanVar(value=False); choices[target] = var
            ttk.Checkbutton(dialog, text=other['ref']+' · '+other['role'], variable=var).pack(anchor='w', padx=12, pady=2)
        def accept():
            selected = [target for target, var in choices.items() if var.get()]
            if not selected: return
            if not messagebox.askyesno('确认复用', '将复制曲线到 '+ '、'.join(selected)+'。继续？', parent=dialog): return
            self._ensure_curve_settings()
            for target in selected:
                self._diode_curves[target] = copy.deepcopy(curve)
            self._curve_sources_changed(); dialog.destroy()
        ttk.Button(dialog, text='复制曲线到所选', command=accept).pack(side='right', padx=10, pady=10)
        ttk.Button(dialog, text='取消', command=dialog.destroy).pack(side='right', pady=10)
        _place_dialog(dialog, self.root)
        return dialog
