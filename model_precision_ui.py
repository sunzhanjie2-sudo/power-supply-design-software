"""The model shelf in the input panel. Calculation source and evidence stay separate."""
from collections import Counter
import tkinter as tk
from tkinter import ttk

from capacitor_banks import bank, output_ref
from capacitor_impedance import active_curve
from component_management import component_registry, normalize_management
from device_curve_sources import LABELS, source_for, targets
from model_credibility import LEVELS, grades

# Text is always present: the colors indicate evidence classes, never pass/fail.
TINTS = {1: ('#85500D', '#FFF3DB'), 2: ('#174F93', '#E5F0FF'),
         3: ('#6743A4', '#F0EAFF'), 4: ('#006660', '#D9F4F0'), 5: ('#186334', '#E2F4E6')}
SHORT = ('', '估算', '可追溯', '拟合', '原厂/辨识', '实测')
TYPES = {'mos': 'MOS', 'diode': '二极管', 'controller': '控制器',
         'resistor': '电阻', 'capacitor': '电容', 'magnetic': '磁件'}
GROUPS = {'全部器件': (), '电压待核对': (), '半导体': ('mos', 'diode'), '电容': ('capacitor',),
          '磁件': ('magnetic',), '电阻': ('resistor',), '控制器': ('controller',)}
PAGES = {'grades': '器件等级', 'chips': '半导体模型', 'caps': '电容模型'}


def model_rows(p):
    """Read the same active designators and evidence policy as the BOM, without a solve."""
    rows = component_registry(p)
    items = normalize_management(p.get('component_management'))['items']
    grades(p, rows, items)
    choices = {}
    if p['topology'] != 'LLC':
        for entry in targets(p):
            choices.setdefault(entry['ref'], []).append(source_for(p, entry['target']))
    capacitors = {'C_IN'+str(i): cap for i, cap in enumerate(bank(p, 'input'), 1)}
    multi = bool(p.get('outputs') or p.get('feedback_mode') == 'PSR-MP6005')
    for i, rail in enumerate(p.get('outputs') or [p], 1):
        capacitors.update({output_ref(i, j, multi): cap for j, cap in enumerate(bank(rail), 1)})
    result = {}
    for row in rows:
        grade = row.get('credibility')
        if not grade:
            continue
        ref, kind = row['ref'], row['kind']
        item = items.get(ref, {})
        page = None
        if ref in choices:
            modes = choices[ref]
            mode = LABELS[modes[0]] if len(set(modes)) == 1 else '混合'
            page = 'chips'
        elif ref in capacitors:
            mode = '阻抗曲线' if active_curve(capacitors[ref]) else '固定 RLC'
            page = 'caps'
        elif kind == 'magnetic':
            mode = '绕组模型' if ref == 'T1' else '电感参数'
        elif kind == 'controller':
            mode = '控制逻辑'
        else:
            mode = '固定值'
        warning = grade.get('review', '')
        result[ref] = dict(row, model=item.get('model') or '', manufacturer=item.get('manufacturer') or '',
                           mode=mode, page=page, level=grade['level'], warning=warning)
    return result


def tab_bar(frame, app):
    bar = ttk.Frame(frame)
    for index, (page, title) in enumerate(PAGES.items()):
        bar.columnconfigure(index, weight=1, uniform='page')
        ttk.Radiobutton(bar, style='LoopView.Toolbutton', text=title, width=1, value=page,
                        variable=app._precision_page, command=lambda key=page: app._show_precision_page(key)
                        ).grid(row=0, column=index, sticky='ew', padx=1)
    return bar


def wrap(label):
    label.bind('<Configure>', lambda e: label.configure(wraplength=max(140, e.width - 8)))
    return label


class PrecisionPanel(ttk.Frame):
    """A small searchable index. Selection alone never writes to the project."""
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.rows = {}
        self.current = None
        self.level = 0
        self._snapshot = None
        self._identity = None
        self._waiting = ''
        self.cards = {}
        legend = ttk.Frame(self)
        legend.pack(fill='x', pady=(0, 6))
        for key in LEVELS:
            legend.columnconfigure(key-1, weight=1, uniform='tier')
            btn = ttk.Button(legend, width=1, style=f'Tier{key}.TButton', command=lambda i=key: self.toggle(i))
            btn.grid(row=0, column=key-1, padx=1, sticky='ew')
            self.cards[key] = btn

        filters = ttk.Frame(self)
        filters.pack(fill='x', pady=(0, 5))
        self.group = ttk.Combobox(filters, values=tuple(GROUPS), state='readonly', width=9)
        self.group.current(0)
        self.group.pack(side='left')
        self.group.bind('<<ComboboxSelected>>', lambda e: self.render())
        ttk.Label(filters, text='位号 / 型号').pack(side='left', padx=(7, 4))
        self.query = tk.StringVar(self)
        ttk.Entry(filters, width=4, textvariable=self.query).pack(side='left', fill='x', expand=True)
        ttk.Button(filters, text='重置', style='Compact.TButton', width=4, command=self.reset).pack(side='right', padx=(4, 0))
        self.query.trace_add('write', lambda *_: self.render())

        box = ttk.Frame(self)
        box.pack(fill='x')
        self.tree = tree = ttk.Treeview(box, columns=('ref', 'type', 'mode', 'grade'),
                                        style='Precision.Treeview', show='headings', height=7, selectmode='browse')
        for key, title, width in (('ref', '位号', 84), ('type', '器件', 70),
                                  ('mode', '计算模型', 90), ('grade', '可信度', 72)):
            tree.heading(key, text=title)
            tree.column(key, width=width, minwidth=44, anchor='center' if key != 'ref' else 'w')
        for level, (ink, _) in TINTS.items():
            tree.tag_configure(str(level), foreground=ink)
        tree.tag_configure('review', foreground='#A63314', background='#FFF2E4')
        scroll = ttk.Scrollbar(box, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        tree.pack(fill='x', expand=True)
        tree.bind('<<TreeviewSelect>>', self._select)
        tree.bind('<Return>', lambda e: self.open('grade'))
        tree.bind('<Double-1>', self._double)
        self.title = wrap(ttk.Label(self, style='ResultConclusion.TLabel', anchor='w',
                                    padding=(6, 5), wraplength=315))
        self.title.pack(fill='x', pady=(6, 0))
        actions = ttk.Frame(self)
        actions.pack(fill='x', pady=5)
        self.actions = {}
        for i, (name, title) in enumerate((('grade', '配置等级'), ('library', '原厂模型库'),
                                          ('model', '切换模型'), ('bom', '器件资料'))):
            actions.columnconfigure(i, weight=1, uniform='action')
            btn = ttk.Button(actions, text=title, style='CompactAccent.TButton' if not i else 'Compact.TButton',
                             command=lambda key=name: self.open(key), width=1)
            btn.grid(row=0, column=i, padx=1, sticky='ew')
            self.actions[name] = btn
        self.note = wrap(ttk.Label(self, style='Muted.TLabel', justify='left', wraplength=315))
        self.note.pack(fill='x', pady=(1, 5))
        app.left_canvas.bind('<Configure>', self._fit, add='+')
        self.bind('<Map>', self._fit)
        self.pending()

    def _fit(self, _event=None):
        # Leave the selected part and its actions in sight at large UI font sizes.
        line = int(ttk.Style(self).lookup('Precision.Treeview', 'rowheight'))
        height = self.app.left_canvas.winfo_height()
        count = max(3, min(9, (height - 88)//line - 11))
        if int(self.tree.cget('height')) != count:
            self.tree.configure(height=count)
            if self.tree.selection():
                self.tree.see(self.tree.selection()[0])

    def pending(self, text='等待计算 · 可先选择半导体或电容模型'):
        if self._waiting == text:
            return
        self._snapshot = self._identity = None
        self._waiting = text
        self.rows = {}
        self.render()

    def refresh(self, force=False):
        app = self.app
        if not getattr(app, '_snapshot_valid', False) or not app._last:
            self.pending()
            return
        if not force and self._snapshot is app._last and self._identity is app._component_management:
            return
        try:
            p, _ = app._component_context()
            self.rows = model_rows(p)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.pending('等级待核对 · '+str(exc))
            return
        self._snapshot, self._identity = app._last, app._component_management
        self._waiting = ''
        self.render()

    def reset(self):
        self.level = 0
        self.group.current(0)
        self.query.set('')

    def toggle(self, key):
        self.level = key if self.level != key else 0
        self.render()

    def render(self):
        counts = Counter(r['level'] for r in self.rows.values())
        for key, button in self.cards.items():
            button.configure(text=f"L{key}  {counts[key] if not self._waiting else '—'}项\n{SHORT[key]}")
            button.state(['selected' if self.level == key else '!selected'])
        group = self.group.get()
        kinds = GROUPS.get(group)
        query = self.query.get().casefold().strip()
        refs = [ref for ref, row in self.rows.items() if
                (not self.level or row['level'] == self.level) and (not kinds or row['kind'] in kinds) and
                (group != '电压待核对' or row['warning']) and
                query in ' '.join([ref, row['manufacturer'], row['model'], row['role'], row['mode'],
                                   TYPES.get(row['kind'], row['kind']), row['credibility']['label']]).casefold()]
        visible = set(refs)
        for ref in self.tree.get_children():
            if ref not in visible:
                self.tree.delete(ref)
        for i, ref in enumerate(refs):
            row = self.rows[ref]
            tag = 'review' if row['warning'] else str(row['level'])
            values = (ref, TYPES.get(row['kind'], row['kind']), row['mode'],
                      f"L{row['level']}" + (' !' if row['warning'] else ''))
            if self.tree.exists(ref):
                if self.tree.index(ref) != i:
                    self.tree.move(ref, '', i)
                self.tree.item(ref, values=values, tags=(tag,))
            else:
                self.tree.insert('', i, iid=ref, values=values, tags=(tag,))
        if refs:
            selected = self.current if self.current in refs else refs[0]
            self.focus_ref(selected)
        else:
            self._select()
        if hasattr(self.app, '_param_summary_vars'):
            summary = self.app._param_summary_vars.get('curves')
            if summary is not None:
                if self._waiting:
                    summary.set('等级待核对 · '+self.app._curve_summary.get().split('\n')[0]
                                if hasattr(self.app, '_curve_summary') else '等级待核对')
                else:
                    count = sum(bool(x['warning']) for x in self.rows.values())
                    summary.set(f'{len(self.rows)} 个位号 · L4 及以上 {counts[4]+counts[5]} 个'
                                + (f' · 电压待核对 {count} 个' if count else ' · 按依据评级'))

    def focus_ref(self, ref):
        if ref not in self.rows:
            return
        if not self.tree.exists(ref):
            self.current = ref
            self.reset()
            return
        if self.tree.selection() != (ref,):
            self.tree.selection_set(ref)
        self.tree.focus(ref)
        self.tree.see(ref)
        self._select()

    def _select(self, _event=None):
        picked = self.tree.selection()
        row = self.rows.get(picked[0]) if picked else None
        for name, btn in self.actions.items():
            enabled = row and (name != 'library' or row['kind'] in ('mos','diode')) and (
                name != 'model' or row['page'])
            btn.state(['!disabled' if enabled else 'disabled'])
        if not row:
            self.title.configure(text=self._waiting or '未找到匹配器件 · 请重置筛选', foreground='#42546D')
            self.note.configure(text='点击上方等级筛选，再次点击可取消。可查位号、器件名称或型号。', foreground='#42546D')
            return
        self.current = row['ref']
        g = row['credibility']
        ink = TINTS[g['level']][0]
        desc = ' · '.join(filter(None, (self.current, row['model'] or row['role'], g['label'])))
        self.title.configure(text=desc, foreground=ink)
        if row['warning']:
            note = row['warning'] + '\n' + g['scope']
            if row['level'] == 5:
                note += '\n' + g['reason'].removeprefix(row['warning']+'。')
        elif g.get('bank_record'):
            note = g['scope'] + '。设计计算仍用表中模型。'
            if g.get('evidence'):
                note += '\n'+g['reason']
        else:
            note = ' · '.join(filter(None, (row['role'] if row['model'] else '', g.get('basis'))))
            note += '\n' + g['reason']
        if not row['model']:
            note += ' 请在「器件资料」填写型号。'
        self.note.configure(text=note.strip(), foreground='#A63314' if row['warning'] else '#42546D')

    def _double(self, event):
        if self.tree.identify_row(event.y):
            self.open('grade')
            return 'break'

    def open(self, key):
        if not self.tree.selection() or self.actions[key].instate(('disabled',)):
            return
        ref = self.tree.selection()[0]
        if key == 'model':
            self.app._show_precision_page(self.rows[ref]['page'])
        else:
            return self.app._open_precision_action(ref, key)
