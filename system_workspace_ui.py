"""Tk architecture editor. No converter solve is run while dragging a node."""
import copy
import json
import multiprocessing
import queue
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from app_release import project_version
from app_resources import resource_path
from network_layout import WIDTH, next_position, node_height
from project_identity import GITHUB_LABEL, open_github
from help_library import add_help_menu, open_reader
from system_canvas import CANVAS_BG, draw_grid, draw_network, draw_pending, update_drag, update_selection
from system_topology_preview import topology_label

import system_workspace as model
from config_io import decode_config

BG, INK, BLUE, MUTED, TEAL = '#F1F5FA', '#10243D', '#1764D9', '#526987', '#087F80'
NAMES = {'FLYBACK': 'CCM 反激', 'QR-FLYBACK': '准谐振反激', 'BUCK': 'Buck 降压',
         'BOOST': 'Boost 升压', 'BUCK-BOOST': '反相升降压', 'ACF-FORWARD': '有源钳位正激'}
ARCHITECTURE_EXAMPLES = (
    ('分阶段电源树 · 联合启停', 'SYSTEM_STAGED_STARTUP.json'),
)
LOCAL_ARCHITECTURE = 'SYSTEM_PCS_DAB_AUX.json'


class SystemWorkspace:
    _MAX_EDITORS = 2

    def __init__(self, root, *, recovery=True):
        self.root, self.use_recovery = root, recovery
        from scrollable_results import install_input_wheel
        install_input_wheel(root)
        self.project = model.fresh_project()
        self._project_baseline = None
        self._previous_project=None
        self._demo_project=None
        self._geometry_origin=None
        self.path, self.selected, self.link, self.drag, self.removal = None, None, None, None, None
        self.calculator = None
        self._editor = None
        self._editors = {}
        self._retired_editors = []
        self._unit_tokens = {}
        from workspace_simulation_tasks import WorkspaceTasks
        self.simulation_tasks = WorkspaceTasks(self)
        self._opening_unit = None
        self._unit_page_states = {}
        self._unit_detached = set()
        self._system_simulation_return = None
        self.report_process = None
        self.initialized = False
        self.zoom=1.0
        self._draw_job=None
        self._drag_dirty=False
        self._review=None
        from calculation_scheduler import LatestCalculationWorker
        self._network_worker=LatestCalculationWorker(cache_size=2)
        self._network_poll=None
        self._network_review_window=None
        root.bind('<Destroy>',lambda event:self._network_worker.close() if event.widget is root else None,add='+')
        self._edit_dirty=False
        self._commit_edit=None
        self._inspector_vars=[]
        self._panning=False
        self._toolbar_layout_job=None
        self._sequence_dialog=None
        root.title(f'开关电源设计 · 系统工作台 · {project_version()}')
        root.geometry(f'{min(1560, root.winfo_screenwidth()-50)}x{min(960, root.winfo_screenheight()-90)}')
        root.minsize(1000, 600)
        root.configure(bg=BG)
        from software_architecture_ui import add_architecture_menu

        menubar = tk.Menu(root)
        filemenu = tk.Menu(menubar, tearoff=False)
        filemenu.add_command(label='新建工程', command=self.new)
        filemenu.add_command(label='恢复切换前的工程',command=self.restore_previous_project)
        filemenu.add_command(label='打开工程或导入配置…', command=self.open_file)
        filemenu.add_command(label='保存工程', command=self.save, accelerator='Ctrl+S')
        filemenu.add_command(label='另存为…', command=lambda: self.save(save_as=True))
        from report_demo_ui import add_demo_option
        add_demo_option(filemenu, root)
        menubar.add_cascade(label='文件', menu=filemenu)
        add_architecture_menu(menubar, root)
        examples = tk.Menu(menubar, tearoff=False)
        alternate = (('本机工程 · 双源辅电', LOCAL_ARCHITECTURE)
                     if resource_path('examples/' + LOCAL_ARCHITECTURE).is_file()
                     else ('二极管 OR · 双源辅电', 'SYSTEM_AUX_ORING.json'))
        for label, filename in (*ARCHITECTURE_EXAMPLES, alternate):
            examples.add_command(label=label, command=lambda name=filename: self._load_architecture_example(name))
        menubar.add_cascade(label='架构示例', menu=examples)
        add_help_menu(menubar, root)
        self._architecture_menu = menubar
        ldo_menu = self._ldo_menu = tk.Menu(root)
        ldo_file = tk.Menu(ldo_menu, tearoff=False)
        ldo_file.add_command(label='保存工程', command=self.save, accelerator='Ctrl+S')
        ldo_file.add_command(label='另存为…', command=lambda: self.save(save_as=True))
        ldo_file.add_command(label='导出设计报告…', command=self.export_current_report)
        ldo_file.add_separator()
        ldo_file.add_command(label='返回系统架构', command=self.back_to_architecture)
        ldo_menu.add_cascade(label='文件', menu=ldo_file)
        add_architecture_menu(ldo_menu, root)
        add_help_menu(ldo_menu, root)
        root.configure(menu=menubar)
        root.bind('<F1>', lambda _event: open_reader(root))
        style = ttk.Style(root)
        if style.theme_use() != 'clam':
            style.theme_use('clam')
        style.configure('System.TFrame', background=BG)
        style.configure('System.TLabel', background=BG, foreground=INK, font=('Microsoft YaHei UI', -14))
        from ui_preferences import style_conclusion
        style_conclusion(style, 14)
        style_conclusion(style, 14, 'SystemConclusion.TLabel')
        for name, padding in [('System.TButton', (12, 7)), ('SystemToolbar.TButton', (9, 6)),
                              ('SystemMini.TButton', (7, 4))]:
            style.configure(name, padding=padding, font=('Microsoft YaHei UI', -13),
                            background='white', foreground=INK, bordercolor='#cedbea',
                            lightcolor='white', darkcolor='white', relief='flat')
            style.map(name, background=[('active', '#e7f0ff')],
                      bordercolor=[('focus', BLUE), ('active', '#9bbdeb')])
        style.configure('AddNode.SystemToolbar.TButton', foreground='#124DA6', background='#E8F1FF',
                        lightcolor='#E8F1FF', darkcolor='#E8F1FF', bordercolor='#C4D9FA')
        style.map('AddNode.SystemToolbar.TButton', background=[('active', '#D4E6FF')])
        style.configure('Review.SystemMini.TButton', foreground=TEAL, background='#E5F6F4',
                        lightcolor='#E5F6F4', darkcolor='#E5F6F4', bordercolor='#B1DDDB')
        style.map('Review.SystemMini.TButton', background=[('active', '#CAEBE8')])
        style.configure('Remove.System.TButton', foreground='#A4353C')
        style.map('Remove.System.TButton', background=[('active', '#FFF0ED')])
        style.configure('SystemPrimary.TButton', padding=(12, 8), font=('Microsoft YaHei UI', -13, 'bold'),
                        background=BLUE, foreground='white', bordercolor=BLUE,
                        lightcolor=BLUE, darkcolor=BLUE, relief='flat')
        style.map('SystemPrimary.TButton', background=[('disabled', '#e6eef8'), ('active', '#0c53b5')],
                  foreground=[('disabled', MUTED)], bordercolor=[('disabled', '#e6eef8'), ('focus', '#82b7fc')])
        style.configure('SystemCard.TFrame',background='white')
        style.configure('System.TEntry',padding=7,fieldbackground='white',bordercolor='#d8e3ef',font=('Microsoft YaHei UI',-14))
        style.configure('System.TCheckbutton',background='white',foreground=INK,font=('Microsoft YaHei UI',-13))
        style.configure('System.TCombobox',padding=7,fieldbackground='white',bordercolor='#d8e3ef')
        self._build_workbench_header()
        self._views = ttk.Frame(root, style='System.TFrame')
        self._views.pack(fill='both', expand=True)
        self._views.columnconfigure(0, weight=1)
        self._views.rowconfigure(0, weight=1)
        self._architecture = ttk.Frame(self._views, style='System.TFrame')
        self._architecture.grid(row=0, column=0, sticky='nsew')
        self._opening_view = ttk.Frame(self._views, style='System.TFrame', padding=24)
        ttk.Label(self._opening_view, text='正在打开电源设计…', style='System.TLabel').place(relx=.5, rely=.43, anchor='center')
        bar = ttk.Frame(self._architecture, style='System.TFrame', padding=(14, 10))
        bar.pack(fill='x')
        filebar = ttk.Frame(bar, style='System.TFrame')
        filebar.grid(row=0, column=0, sticky='ew')
        filebar.columnconfigure(1, weight=1)
        ttk.Label(filebar, text='工程名称', style='Project.System.TLabel').grid(row=0, column=0, padx=(0, 8))
        self.title = tk.StringVar(value=self.project['title'])
        entry = self._title_entry = ttk.Entry(filebar, textvariable=self.title, width=18, style='System.TEntry',
                                              font=('Microsoft YaHei UI', -14))
        entry.grid(row=0, column=1, sticky='ew', padx=(0, 8))
        entry.bind('<FocusOut>', lambda event: self.rename_project())
        entry.bind('<Return>', lambda event: self.rename_project())
        for column, (label, command) in enumerate([('按规格设计单电源',self.open_single_design),
                ('示例副本 ▾',self.pick_unit_example),('搭建电源树', self.new), ('打开 / 导入…', self.open_file)], 2):
            ttk.Button(filebar, text=label, command=command, width=0, style='SystemToolbar.TButton').grid(
                row=0, column=column, padx=(0, 6))
        self.metrics = tk.StringVar()
        self.check_summary = tk.StringVar(value='正在检查供电预算与接口…')
        nodebar = ttk.Frame(bar, style='System.TFrame')
        nodebar.grid(row=0, column=1, sticky='ew', padx=(12, 0))
        self._projectbar, self._project_filebar, self._nodebar = bar, filebar, nodebar
        self._project_toolbar_rows = None
        self._node_buttons = []
        actions = [('+ 输入源', self.add_bus), ('+ 电源模块', self.add_unit), ('+ LDO', self.add_ldo),
                   ('+ OR 汇流', lambda: self.add_node('junction')), ('+ 负载', lambda: self.add_node('load')),
                   ('自动排列', self.arrange), ('撤销删除', self.undo)]
        for column, (label, command) in enumerate(actions):
            kind = 'AddNode.SystemToolbar.TButton' if column < 5 else 'SystemToolbar.TButton'
            button = ttk.Button(nodebar, text=label, command=command, style=kind, width=0)
            button.grid(row=0, column=column, sticky='ew', padx=(16 if column == 5 else 6 if column else 0, 0))
            nodebar.columnconfigure(column, weight=1)
            self._node_buttons.append(button)
        self._undo_button = self._node_buttons[-1]
        bar.columnconfigure(0, weight=1)
        bar.bind('<Configure>', self.layout_project_toolbar)
        split = ttk.Panedwindow(self._architecture, orient='horizontal')
        split.pack(fill='both', expand=True, padx=14)
        board = ttk.Frame(split,style='SystemCard.TFrame')
        split.add(board, weight=1)
        tools = tk.Frame(board, bg='white', padx=14, pady=8)
        tools.grid(row=0, column=0, columnspan=2, sticky='ew')
        tools.columnconfigure(0, weight=1)
        ttk.Label(tools, textvariable=self.metrics, style='Stats.System.TLabel').grid(row=0, column=0, sticky='ew')
        self._conclusion = ttk.Label(tools, textvariable=self.check_summary, style='Check.System.TLabel', justify='left')
        self._conclusion.grid(row=1, column=0, sticky='ew', pady=(2, 0))
        self._conclusion.bind('<Configure>', lambda event: self._conclusion.configure(wraplength=max(100, event.width)))
        view = ttk.Frame(tools, style='SystemCard.TFrame')
        view.grid(row=0, rowspan=2, column=1, sticky='e', padx=(8, 0))
        ttk.Button(view, text='系统检查', command=self.show_checks, width=0,
                   style='Review.SystemMini.TButton').pack(side='left', padx=(0, 12))
        ttk.Button(view, text='−', width=2, style='SystemMini.TButton',
                   command=lambda: self.set_zoom(self.zoom / 1.2)).pack(side='left')
        self.zoom_text=tk.StringVar(value='100%')
        ttk.Button(view, textvariable=self.zoom_text, width=5, style='SystemMini.TButton',
                   command=lambda: self.set_zoom(1)).pack(side='left', padx=2)
        ttk.Button(view, text='+', width=2, style='SystemMini.TButton',
                   command=lambda: self.set_zoom(self.zoom * 1.2)).pack(side='left')
        ttk.Button(view, text='适应画布', width=0, command=self.fit_canvas,
                   style='SystemMini.TButton').pack(side='left', padx=(6, 0))
        self.canvas = tk.Canvas(board, bg=CANVAS_BG, highlightthickness=1, highlightbackground='#dce5ef')

        def scroll_board(view, *args):
            view(*args)
            self.request_draw()

        sx = ttk.Scrollbar(board, orient='horizontal', command=lambda *args: scroll_board(self.canvas.xview, *args))
        sy = ttk.Scrollbar(board, orient='vertical', command=lambda *args: scroll_board(self.canvas.yview, *args))
        self.canvas.configure(xscrollcommand=sx.set, yscrollcommand=sy.set)
        self.canvas.grid(row=1, column=0, sticky='nsew')
        sy.grid(row=1, column=1, sticky='ns')
        sx.grid(row=2, column=0, sticky='ew')
        board.rowconfigure(1, weight=1)
        board.columnconfigure(0, weight=1)
        side = ttk.Frame(split, width=310,style='SystemCard.TFrame')
        split.add(side, weight=0)
        heading = ttk.Frame(side, style='SystemCard.TFrame', padding=(14, 10))
        heading.pack(fill='x')
        self._sidebar_title = ttk.Label(heading, style='Panel.System.TLabel')
        self._sidebar_title.pack(side='left')
        self._find_button = ttk.Button(heading, text='查找节点  Ctrl+F', command=self.find_node,
                                       style='SystemMini.TButton', width=0)
        self._find_button.pack(side='right')
        ttk.Separator(side).pack(fill='x')
        footer = self._inspector_footer = ttk.Frame(side, style='SystemCard.TFrame', padding=12)
        self.edit_state=tk.StringVar(value='请先选择节点或支路')
        self.inspector_save=ttk.Button(footer,text='保存节点修改',style='SystemPrimary.TButton',command=self.save_inspector,state='disabled')
        edit_hint = ttk.Label(footer, textvariable=self.edit_state, style='Stats.System.TLabel')
        edit_hint.pack(fill='x', pady=(0, 8))
        self.inspector_save.pack(fill='x')
        footer.bind('<Configure>', lambda event: edit_hint.configure(wraplength=max(100, event.width-24)))
        scroll = tk.Canvas(side, highlightthickness=0, bg='white', width=304)
        self.inspector_scroll=scroll
        vs = ttk.Scrollbar(side, orient='vertical', command=scroll.yview)
        scroll.configure(yscrollcommand=vs.set)
        vs.pack(side='right', fill='y')
        scroll.pack(side='left', fill='both', expand=True)
        self.inspector = ttk.Frame(scroll, padding=(16, 12), style='SystemCard.TFrame')
        inner = scroll.create_window((0, 0), window=self.inspector, anchor='nw')
        self.inspector.bind('<Configure>', lambda e: scroll.configure(scrollregion=scroll.bbox('all')))
        def resize_inspector(event):
            scroll.itemconfigure(inner, width=event.width)
            for child in self.inspector.winfo_children():
                if isinstance(child, tk.Label):
                    child.configure(wraplength=max(120, event.width-32))
        scroll.bind('<Configure>', resize_inspector)
        self.canvas.bind('<ButtonPress-1>', self.press)
        self.canvas.bind('<B1-Motion>', self.motion)
        self.canvas.bind('<ButtonRelease-1>', self.release)
        self.canvas.bind('<Double-1>', self.double)
        self.canvas.bind('<Delete>', lambda e: self.delete_selected())
        self.canvas.bind('<Escape>', lambda e: self.cancel_link())
        self.canvas.bind('<MouseWheel>',self.wheel)
        self.canvas.bind('<ButtonPress-2>',self.pan_start)
        self.canvas.bind('<B2-Motion>',self.pan_motion)
        self.canvas.bind('<ButtonRelease-2>',self.end_pan)
        self.canvas.bind('<Motion>',self.hover)
        self.canvas.bind('<Configure>', self._resize_canvas)
        self.canvas.bind('<Home>', lambda _event: self.fit_canvas())
        self.canvas.bind('<Return>', lambda _event: self.schedule_open_unit(self.selected[1])
                         if self.selected and self.selected[0] == 'unit' else None)
        self.status = tk.StringVar(value='正在准备架构…')
        activity = ttk.Label(self._architecture, textvariable=self.status, style='Status.System.TLabel', padding=(16, 6))
        activity.pack(fill='x')
        activity.bind('<Configure>', lambda event: activity.configure(wraplength=max(200, event.width - 48)))
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Control-Return>', lambda _event: self.save_inspector() if not self.calculator else None)
        root.bind('<Control-s>', lambda _event: self.save())
        root.bind('<Control-o>', lambda _event: self.open_current_config())
        root.bind('<Control-f>', self.find_node, add='+')
        root.bind('<Control-e>', lambda _event: self.export_current_report())
        root.bind('<Destroy>',self._cancel_view_jobs,add='+')
        root.after(30, self.initialize)

    def _build_workbench_header(self):
        from ui_preferences import font_control, font_size

        style = ttk.Style(self.root)
        style.configure('Workbench.TFrame', background=INK)
        style.configure('WorkbenchTitle.TLabel', background=INK, foreground='white')
        style.configure('WorkbenchMeta.TLabel', background=INK, foreground='#b5c8df')
        style.configure('Workbench.TButton', background='#203952', foreground='white',
                        bordercolor='#35536f', lightcolor='#203952', darkcolor='#203952', padding=(10, 6))
        style.map('Workbench.TButton', background=[('active', '#2d4d6d')])
        style.configure('WorkbenchLink.TButton', background=INK, foreground='#b5d5f8',
                        bordercolor=INK, lightcolor=INK, darkcolor=INK, padding=(9, 6))
        style.map('WorkbenchLink.TButton', background=[('active', '#203952')], foreground=[('active', 'white')])
        for name in ('WorkbenchPrimary.TButton', 'Workbench.TMenubutton'):
            style.configure(name, background=BLUE, foreground='white', bordercolor=BLUE,
                            lightcolor=BLUE, darkcolor=BLUE, padding=(11, 6))
            style.map(name, background=[('active', '#0e58b7')])

        head = self._header = ttk.Frame(self.root, style='Workbench.TFrame', padding=(18, 10))
        head.pack(fill='x')
        head.columnconfigure(0, weight=1)
        location = self._header_location = ttk.Frame(head, style='Workbench.TFrame')
        location.grid(row=0, column=0, sticky='ew')
        self._back_button = ttk.Button(location, text='← 系统架构', style='Workbench.TButton',
                                       command=self.back_to_architecture)
        labels = ttk.Frame(location, style='Workbench.TFrame')
        labels.pack(side='left', fill='x', expand=True)
        self._context_title = tk.StringVar(value='电源树  /  系统架构')
        self._save_state = tk.StringVar(value='开关电源设计工作台')
        self._header_title = ttk.Label(labels, textvariable=self._context_title, style='WorkbenchTitle.TLabel')
        self._header_title.pack(anchor='w', fill='x')
        self._header_status = ttk.Label(labels, textvariable=self._save_state, style='WorkbenchMeta.TLabel')
        self._header_status.pack(anchor='w', fill='x', pady=(2, 0))

        actions = self._header_actions = ttk.Frame(head, style='Workbench.TFrame')
        actions.grid(row=0, column=1, sticky='e')
        self._header_stacked = False
        self.report_button = ttk.Button(actions, text='导出系统报告', command=self.export_report,
                                        style='WorkbenchPrimary.TButton')
        self.report_button.grid(row=0, column=4, sticky='ew')
        self._unit_report_button = ttk.Menubutton(actions, text='导出报告', style='Workbench.TMenubutton')
        self._simulation_button = ttk.Button(actions, text='仿真配置', style='Workbench.TButton',
                                             command=self.open_current_simulation)
        self._simulation_button.grid(row=0, column=3, padx=(0, 8), sticky='ew')
        self._calculate_button = ttk.Button(actions, text='重新计算', style='Workbench.TButton',
                                            command=self.calculate_current)
        ttk.Button(actions, text='保存工程', style='Workbench.TButton', command=self.save).grid(
            row=0, column=1, padx=(0, 8), sticky='ew')
        font_slot = ttk.Frame(actions, style='Workbench.TFrame')
        font_slot.grid(row=0, column=0)
        self._font_choice = font_control(font_slot, self.choose_font, style='Workbench')
        self._github_button = ttk.Button(actions, text=GITHUB_LABEL, style='WorkbenchLink.TButton',
                                         command=lambda: open_github(self.root))
        self._github_button.grid(row=0, column=5, padx=(8, 0), sticky='ew')
        self._tasks_button = ttk.Button(actions, textvariable=self.simulation_tasks.caption,
                                        style='Workbench.TButton', command=self.simulation_tasks.show)
        self._tasks_button.grid(row=0, column=6, padx=(8, 0))
        self._tasks_button.grid_remove()
        style.configure('Help.Workbench.TButton', background='#c9f3eb', foreground='#123e42',
                        bordercolor='#a0dcd0', lightcolor='#c9f3eb', darkcolor='#c9f3eb')
        style.map('Help.Workbench.TButton', background=[('active', '#a9e9dc')], foreground=[('active', '#103a3c')])
        self._help_button = ttk.Button(head, text='帮助中心', style='Help.Workbench.TButton',
                                       command=lambda: open_reader(self.root))
        for control in (*actions.winfo_children(), self._help_button):
            if isinstance(control, (ttk.Button, ttk.Menubutton)):
                control.configure(width=0)
        self._help_button.grid(row=0, column=2, padx=(8, 0), sticky='e')
        self._style_workbench_font(font_size())
        head.bind('<Configure>', self._layout_workbench_header)
        actions.bind('<Configure>', self._layout_workbench_header)
        location.bind('<Configure>', self._wrap_workbench_location)

    def _style_workbench_font(self, value):
        style = ttk.Style(self.root)
        size = min(value, 19)
        family = 'Microsoft YaHei UI'
        for menu in (self._architecture_menu, self._ldo_menu):
            menu.configure(font=(family, -size))
        style.configure('WorkbenchTitle.TLabel', font=(family, -min(value + 5, 28), 'bold'))
        style.configure('WorkbenchMeta.TLabel', font=(family, -min(size, 15)))
        for name in ('Workbench.TButton', 'WorkbenchPrimary.TButton', 'Workbench.TMenubutton'):
            style.configure(name, font=(family, -size, 'bold'))
        style.configure('WorkbenchLink.TButton', font=(family, -min(size, 17)))
        style.configure('Project.System.TLabel', font=(family, -min(size, 18), 'bold'))
        style.configure('Panel.System.TLabel', background='white', foreground=INK,
                        font=(family, -min(size + 2, 20), 'bold'))
        style.configure('Stats.System.TLabel', background='white', foreground=MUTED,
                        font=(family, -min(size - 1, 15)))
        style.configure('Check.System.TLabel', background='white', font=(family, -min(size, 17), 'bold'))
        style.configure('Status.System.TLabel', foreground=MUTED, font=(family, -min(size - 1, 16)))
        style.configure('Directory.Treeview', font=(family, -min(size, 18)),
                        rowheight=min(size, 18) + 18, background='white', fieldbackground='white',
                        foreground=INK, bordercolor='white', relief='flat')
        style.map('Directory.Treeview', background=[('selected', '#E7F0FF')], foreground=[('selected', BLUE)])

    def _wrap_workbench_location(self, event):
        back_width = self._back_button.winfo_reqwidth() + 12 if self._back_button.winfo_manager() else 0
        wrap = max(130, event.width - back_width - 12)
        self._header_title.configure(wraplength=wrap)
        self._header_status.configure(wraplength=wrap)

    def _layout_workbench_header(self, _event=None):
        location_width = 400 if self.calculator is not None else 245
        actions_width = self._header_actions.winfo_reqwidth() + self._help_button.winfo_reqwidth() + 8
        stacked = location_width + actions_width > self._header.winfo_width() - 36
        if stacked == self._header_stacked:
            return
        self._header_stacked = stacked
        self._header_location.grid_configure(columnspan=2 if stacked else 1)
        self._header_actions.grid_configure(row=int(stacked), column=0 if stacked else 1,
                                            columnspan=3 if stacked else 1, pady=(7, 0) if stacked else 0)

    def initialize(self):
        if self.initialized:
            return
        self.initialized = True
        restored = False
        try:
            if self.use_recovery and model.recovery_path().is_file():
                self.project = model.load_project(model.recovery_path())
                restored = True
                self.status.set('已恢复上次工程。点击「保存工程」可保存为 JSON 文件。')
            else:
                self.project = model.normalize_project(self.project)
                self.status.set('当前为示范工程。可按规格设计单电源，或双击电源模块查看示例参数。')
        except Exception as error:
            self.project = model.normalize_project(model.fresh_project())
            self.status.set('恢复工程失败，已打开默认架构。' + str(error))
        self.title.set(self.project['title'])
        if not restored:
            self._demo_project=self.project
        self.render()
        self._apply_tree_fonts(int(self._font_choice.get()))
        if not restored:
            self._project_baseline = copy.deepcopy(self.project)
        self._refresh_save_state()
        self.root.after_idle(self.fit_canvas)

    def changed(self, note='架构已更新。点击「保存工程」写入文件。'):
        self._refresh_save_state()
        if self.use_recovery:
            try:
                model.save_project(self.project, model.recovery_path())
            except Exception as error:
                self.status.set('自动恢复文件写入失败。请保存工程。' + str(error))
                return
        self.status.set(note)

    def _refresh_save_state(self):
        if self._opening_unit is not None:
            return
        if self.project != self._project_baseline:
            self._save_state.set('工程有未保存修改')
        else:
            self._save_state.set('已保存到工程文件' if self.path else '系统工程')

    def rename_project(self):
        title = self.title.get().strip()[:120]
        if title and title != self.project['title']:
            self.project['title'] = title
            self.changed()

    def render(self):
        # A structural change invalidates the ports and coordinates of a gesture.
        self.link = self.drag = None
        self._drag_dirty = self._panning = False
        self._review=None
        positions = self.project.setdefault('layout', {}).setdefault('nodes', {})
        if not positions:
            model.auto_layout(self.project)
            positions = self.project['layout']['nodes']
        self.nodes = {}
        entries = [(kind + ':' + node['id'], kind, node) for kind, node in model.all_nodes(self.project)]
        placed = [(positions[key], node_height(node)) for key, _, node in entries if key in positions]
        for key, kind, node in entries:
            if key not in positions:
                positions[key] = next_position(kind, node, placed)
                placed.append((positions[key], node_height(node)))
            self.nodes[key] = (kind, node, positions[key])
        self._undo_button.configure(state='normal' if self.removal else 'disabled')
        groups = (('sources', '输入'), ('units', '模块'), ('junctions', '汇流'),
                  ('loads', '负载'), ('connections', '支路'))
        self.metrics.set('  ·  '.join(f'{label} {len(self.project[key])}' for key, label in groups
                                     if key != 'junctions' or self.project[key]))
        self._conclusion.configure(foreground=MUTED)
        self.check_summary.set('正在核对供电预算与接口…')
        # submit() takes its own isolated snapshot for the worker.
        payload = {key: value for key, value in self.project.items() if key != 'layout'}
        self._network_worker.submit('system-network',payload,self._review_network,cache=True)
        if self._network_poll is None:
            self._network_poll=self.root.after(40,self._poll_network)
        self.draw()
        self.show_inspector()

    @staticmethod
    def _review_network(project, cancelled):
        from input_voltage_range import _cancellation_scope
        with _cancellation_scope(cancelled):
            return model.checks(project)

    def _poll_network(self):
        self._network_poll=None
        try:
            result=self._network_worker.results.get_nowait()
        except queue.Empty:
            self._network_poll=self.root.after(50,self._poll_network)
            return
        if not self._network_worker.is_current(result.generation):
            self._network_poll=self.root.after(50,self._poll_network)
            return
        if result.error:
            self._conclusion.configure(foreground='#A4353C')
            self.check_summary.set('系统检查未完成。'+str(result.error))
        else:
            self._review=result.value
            status = self._check_status(self._review)
            demo=self._demo_project is self.project and not self.path and self._project_baseline==self.project
            self.check_summary.set(('示范工程 · ' if demo else '')+status)
            self._conclusion.configure(foreground=TEAL if status.startswith('供电预算') else '#99530A')
            if self.calculator is None and not self.drag and self._review.get('ldo'):
                self.draw()
        if self._network_review_window is not None and self._network_review_window.winfo_exists():
            self._populate_network_review(self._network_review_window)

    def draw(self):
        draw_network(self)
        self._extend_viewport()

    def _resize_canvas(self, event):
        if hasattr(self, '_canvas_bounds'):
            self._extend_viewport()
        self.request_draw()

    def _extend_viewport(self):
        left, top, right, bottom = self._canvas_bounds
        half_width, half_height = self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
        self.canvas.configure(scrollregion=(min(0, left * self.zoom - half_width),
                                            min(0, top * self.zoom - half_height),
                                            right * self.zoom + half_width, bottom * self.zoom + half_height))

    def choose_font(self,value):
        from ui_preferences import save_font_size
        value = save_font_size(value)
        self._font_choice.set(str(value))
        self._style_workbench_font(value)
        self._apply_tree_fonts(value)
        self._layout_workbench_header()
        if self.calculator is not None:
            self.calculator.set_font_size(value)
            self._editor['font_size'] = value
        if self._toolbar_layout_job:self.root.after_cancel(self._toolbar_layout_job)
        def layout():
            self._toolbar_layout_job=None
            self.layout_project_toolbar()
        self._toolbar_layout_job=self.root.after_idle(layout)
        self.status.set(f'界面字号已设为 {value} px。图内文字随画布缩放。')

    def _apply_tree_fonts(self, value):
        from ui_preferences import apply_studio_fonts
        apply_studio_fonts(self._architecture, value)
        self._title_entry.configure(font=('Microsoft YaHei UI', -min(value, 20)))
        self._style_tree_controls(value)

    def _style_tree_controls(self, value):
        style = ttk.Style(self.root)
        for name, maximum in [('SystemToolbar.TButton', 20), ('SystemMini.TButton', 15),
                              ('System.TButton', 19), ('System.TCheckbutton', 17)]:
            style.configure(name, font=('Microsoft YaHei UI', -min(value, maximum)))
        style.configure('SystemPrimary.TButton', font=('Microsoft YaHei UI', -min(value, 20), 'bold'))

    def layout_project_toolbar(self,event=None):
        width=self._projectbar.winfo_width()
        if width<100:return
        split=self._project_filebar.winfo_reqwidth()+self._nodebar.winfo_reqwidth()+40>width
        if split==self._project_toolbar_rows:return
        self._project_toolbar_rows=split
        self._project_filebar.grid_configure(columnspan=2 if split else 1)
        self._nodebar.grid_configure(row=1 if split else 0, column=0 if split else 1,
                                     columnspan=2 if split else 1, padx=0 if split else (12, 0),
                                     pady=(7, 0) if split else 0)

    def _cancel_view_jobs(self, event):
        if event.widget is self.root:
            for name in ('_toolbar_layout_job', '_draw_job', '_network_poll'):
                if job := getattr(self, name):
                    self.root.after_cancel(job)
                    setattr(self, name, None)

    def mark_edit_dirty(self,*_):
        self._edit_dirty=True
        self.inspector_save.configure(state='normal')
        self.edit_state.set('有未保存的修改，按 Ctrl+Enter 应用。')

    def save_inspector(self):
        if not self._edit_dirty or self._commit_edit is None:return True
        return self._commit_edit() is not False

    def request_draw(self):
        if self._draw_job is None:
            self._draw_job=self.root.after(16,self.flush_draw)

    def flush_draw(self):
        if self._draw_job is not None:
            try:self.root.after_cancel(self._draw_job)
            except tk.TclError:pass
        self._draw_job=None
        if self._drag_dirty and self.drag:
            update_drag(self,self.drag['key'],self.drag['kind']);self._drag_dirty=False
        else:
            draw_grid(self)

    def world_point(self,e):
        return self.canvas.canvasx(e.x)/self.zoom,self.canvas.canvasy(e.y)/self.zoom

    def _position_view(self, x, y):
        left, top, right, bottom = map(float, self.canvas.cget('scrollregion').split())
        self.canvas.xview_moveto((x-left) / max(1., right-left))
        self.canvas.yview_moveto((y-top) / max(1., bottom-top))
        draw_grid(self)

    def set_zoom(self,value,anchor=None):
        x,y=anchor or (self.canvas.winfo_width()/2,self.canvas.winfo_height()/2)
        wx,wy=self.canvas.canvasx(x)/self.zoom,self.canvas.canvasy(y)/self.zoom
        self.zoom=max(.35,min(2.2,value));self.zoom_text.set(f'{self.zoom:.0%}')
        self.draw()
        self._position_view(wx*self.zoom-x, wy*self.zoom-y)

    def fit_canvas(self):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if not self.initialized or width < 80 or height < 80:
            return
        left, top, right, bottom = self._canvas_bounds
        z = min((width-38)/max(1, right-left+52), (height-38)/max(1, bottom-top+52), 1.25)
        self.zoom=max(.35,z);self.zoom_text.set(f'{self.zoom:.0%}');self.draw()
        self._position_view(((left+right)*self.zoom-width)/2, ((top+bottom)*self.zoom-height)/2)

    def wheel(self,e):
        if e.state & 4:self.set_zoom(self.zoom*(1.12 if e.delta>0 else 1/1.12),(e.x,e.y))
        else:
            (self.canvas.xview_scroll if e.state&1 else self.canvas.yview_scroll)(-int(e.delta/120),'units')
            self.request_draw()
        return 'break'

    def pan_start(self,e):
        self._panning=True;self.canvas.scan_mark(e.x,e.y)

    def pan_motion(self,e):
        if self._panning:self.canvas.scan_dragto(e.x,e.y,gain=1)

    def end_pan(self,e=None):
        self._panning=False
        draw_grid(self)

    def hover(self,e):
        if self.drag or self._panning:return
        hit=self.hit(e)
        kind=hit[0] if hit else ''
        self.canvas.configure(cursor='crosshair' if kind in ('input','output') else 'hand2' if kind in ('open','delete') else 'fleur' if kind in (*model.COLLECTIONS,'diode') else 'arrow')

    def hit(self, e):
        x, y = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        for radius in (1, 4):
            items = self.canvas.find_overlapping(x-radius, y-radius, x+radius, y+radius)
            hit = next((self.hits[i] for i in reversed(items) if i in self.hits), None)
            if hit:
                return hit
        return None

    def press(self, e):
        self.canvas.focus_set()
        self.drag=None
        hit = self.hit(e)
        if self._edit_dirty:
            if not self.save_inspector():return
        previous = self.selected
        if not hit:
            self.selected = None
            self.pan_start(e)
            if previous:
                update_selection(self, previous)
                self.show_inspector()
            return
        kind, identity = hit
        if kind == 'delete':
            self.selected = tuple(identity.split(':', 1))
            self.delete_selected()
        elif kind == 'open':
            self.schedule_open_unit(identity)
        elif kind == 'output':
            self.link = identity
            self.status.set('点击或拖到目标模块的 IN 端口；Esc 取消连线。')
        elif kind == 'input':
            if self.link:
                self.finish_link(identity)
        elif kind=='diode':
            self.selected=('edge',identity)
            edge=next(v for v in self.project['connections'] if v['id']==identity)
            p=self._canvas_geometry.diode_point(edge);x,y=self.world_point(e)
            self.drag=dict(key=identity,kind='diode',x=x,y=y,original=p,moved=False)
            update_selection(self, previous)
            self.show_inspector()
        else:
            self.selected = hit
            if kind in model.COLLECTIONS:
                p = self.project['layout']['nodes'][kind + ':' + identity]
                x,y=self.world_point(e)
                self.drag = dict(key=kind + ':' + identity,kind='node', x=x,y=y, original=dict(p), moved=False)
            update_selection(self, previous)
            self.show_inspector()

    def motion(self, e):
        x, y = self.world_point(e)
        if self.drag:
            d = self.drag
            p = self.project['layout'].setdefault('diodes',{}).setdefault(d['key'],dict(d['original'])) if d['kind']=='diode' else self.project['layout']['nodes'][d['key']]
            p.update(x=max(48 if d['kind']=='diode' else 24, min(10000, d['original']['x'] + x - d['x'])), y=max(32 if d['kind']=='diode' else 24, min(10000, d['original']['y'] + y - d['y'])))
            d['moved'] = True
            self._drag_dirty=True
            self.request_draw()
        elif self.link:
            draw_pending(self, (x, y))
        elif self._panning:self.pan_motion(e)

    def release(self, e):
        was_panning=self._panning
        if self.drag and self.drag['moved']:
            self.flush_draw()
            self.draw() # Update viewport bounds once, after the gesture.
            self.changed('二极管位置已保存，连线随位置更新。' if self.drag['kind']=='diode' else '节点位置已保存。拖动不触发电源计算。')
        self.drag = None
        self._panning=False
        if was_panning:
            draw_grid(self)
        hit = self.hit(e)
        if self.link and hit and hit[0] == 'input':
            self.finish_link(hit[1])

    def double(self, e):
        hit = self.hit(e)
        if hit and hit[0] == 'unit':
            self.drag = None
            self.schedule_open_unit(hit[1])
        else:
            # Tk replaces the single-press binding on the second click. Keep
            # non-calculator objects draggable even after a rapid double-click.
            self.press(e)

    def finish_link(self, target):
        try:
            model.connect(self.project, target, self.link)
            self.changed('已新增供电关系，原连接保留。多源接入已按二极管 OR 配置；点连线编辑 Vf。')
        except Exception as error:
            self.status.set(str(error))
        self.link = None
        self.render()

    def cancel_link(self):
        self.link = None
        self.canvas.delete('pending')
        self.status.set('连线已取消。')

    def find_node(self, event=None):
        if self.calculator is not None or not self.initialized or self._opening_unit is not None:
            return
        if not self.save_inspector():
            return 'break'
        if self.link:
            self.cancel_link()
        if self.selected:
            previous, self.selected = self.selected, None
            update_selection(self, previous)
            self.show_inspector()
        self.inspector_scroll.yview_moveto(0)
        self._node_query.focus_set()
        self._node_query.selection_range(0, 'end')
        return 'break'

    def _locate_node(self, key):
        if key not in self.nodes:
            return 'break'
        if self.link:
            self.cancel_link()
        kind, node, point = self.nodes[key]
        previous, self.selected = self.selected, (kind, node['id'])
        update_selection(self, previous)
        self._position_view((point['x'] + WIDTH / 2) * self.zoom - self.canvas.winfo_width() / 2,
                            (point['y'] + node_height(node) / 2) * self.zoom - self.canvas.winfo_height() / 2)
        self.canvas.focus_set()
        self.show_inspector()
        self.status.set(f"已定位 {node['id']} · {node['name']}。按 Ctrl+F 继续查找。")
        return 'break'

    def _build_node_directory(self, label):
        from tkinter import font
        from scrollable_results import _scroll_input_form
        from system_canvas import _fits

        label('按编号、名称或拓扑查找')
        self._node_filter = tk.StringVar(self.inspector)
        self._node_query = ttk.Entry(self.inspector, style='System.TEntry', font=('Microsoft YaHei UI', -14),
                                     textvariable=self._node_filter)
        self._node_query.pack(fill='x', pady=(0, 6))
        directory = ttk.Treeview(self.inspector, columns=('node',), show='', selectmode='browse',
                                 height=1, style='Directory.Treeview')
        directory.column('node', width=100, stretch=True)
        directory.pack(fill='x')
        directory.tag_configure('off', foreground=MUTED)
        directory.tag_configure('unit', foreground=BLUE)
        directory.tag_configure('load', foreground=TEAL)
        hint = tk.Label(self.inspector, bg='white', fg=MUTED, anchor='w', justify='left',
                        wraplength=max(120, self.inspector_scroll.winfo_width()-32),
                        font=('Microsoft YaHei UI', -12))
        hint.pack(fill='x', pady=(6, 12))
        entries = {}
        for key, (kind, node, _) in self.nodes.items():
            spec = node.get('spec', {})
            text = f"{node['id']}   {node['name']}" + ('' if node['enabled'] else ' · 已停用')
            search = f"{text} {topology_label(kind, spec)} {spec.get('topology', '')}"
            entries[key] = (text, kind if node['enabled'] else 'off', search.casefold())

        def fit_names(event=None):
            face = font.Font(directory, font=ttk.Style(directory).lookup('Directory.Treeview', 'font'))
            limit = max(80, directory.winfo_width() - 14)
            for key in directory.get_children():
                directory.set(key, 'node', _fits(entries[key][0], face, limit)[0])

        def show_hint(event=None):
            key = directory.identify_row(event.y) if event else ''
            if key:
                hint.configure(text=entries[key][0])
            elif count := len(directory.get_children()):
                hint.configure(text=f'{count} 个节点 · 单击或按 Enter 定位')
            else:
                hint.configure(text='未找到匹配节点' if entries else '请在上方添加节点')

        def filter_nodes(*_):
            terms = self._node_filter.get().casefold().split()
            directory.delete(*directory.get_children())
            for key, (_, tag, search) in entries.items():
                if all(term in search for term in terms):
                    directory.insert('', 'end', iid=key, tags=(tag,))
            keys = directory.get_children()
            directory.configure(height=max(1, len(keys)))
            if keys:
                directory.focus(keys[0])
                if terms:
                    directory.selection_set(keys[0])
            if directory.winfo_ismapped():
                fit_names()
            show_hint()

        filter_nodes()
        self._node_filter.trace_add('write', filter_nodes)
        self._node_query.bind('<Return>', lambda event: self._locate_node(directory.focus()))
        directory.bind('<Configure>', fit_names)
        directory.bind('<Motion>', show_hint)
        directory.bind('<Leave>', lambda event: show_hint())
        directory.bind('<Return>', lambda event: self._locate_node(directory.focus()))
        directory.bind('<ButtonRelease-1>', lambda event: self._locate_node(directory.identify_row(event.y)))
        directory.bind('<MouseWheel>', _scroll_input_form)
        ttk.Separator(self.inspector).pack(fill='x', pady=(4, 14))
        label('画布操作', heading=True)
        label('双击电源模块进入设计。拖动输出端口到 IN 端口建立供电支路。')
        label('拖动空白处平移，Ctrl + 滚轮缩放。点击缩放百分比恢复 100%。')

    def show_inspector(self):
        self._node_filter = None
        self._edit_dirty=False;self._commit_edit=None;self._inspector_vars=[]
        self._sidebar_title.configure(text='节点目录' if not self.selected else
                                     '支路属性' if self.selected[0] == 'edge' else '节点属性')
        if self.selected:
            self._inspector_footer.pack(side='bottom', fill='x', before=self.inspector_scroll)
        else:
            self._inspector_footer.pack_forget()
        self.inspector_save.configure(state='disabled',text='应用支路修改' if self.selected and self.selected[0]=='edge' else '应用节点修改')
        self.edit_state.set('已应用到工程，按 Ctrl+S 写入文件。')
        for w in self.inspector.winfo_children():
            w.destroy()
        def label(text, *, heading=False):
            tk.Label(self.inspector, text=text, bg='white', fg=INK if heading else MUTED,
                     wraplength=max(120, self.inspector_scroll.winfo_width()-32), justify='left',
                     anchor='w', font=('Microsoft YaHei UI', -13, 'bold' if heading else 'normal')).pack(
                         fill='x', pady=(0, 10))

        def make_form():
            form = ttk.Frame(self.inspector, style='SystemCard.TFrame')
            form.columnconfigure(0, weight=2, uniform='field')
            form.columnconfigure(1, weight=3, uniform='field')
            form.pack(fill='x', pady=(0, 6))
            labels = []
            def resize(event):
                for item in labels:
                    item.configure(wraplength=max(64, int((event.width-30)*.37)))
            form.bind('<Configure>', resize)
            return form, labels

        def field(form, labels, row, text, variable, unit='', *, choices=None):
            title = tk.Label(form, text=text, bg='white', fg=INK, justify='left', anchor='w',
                             wraplength=108, font=('Microsoft YaHei UI', -13))
            title.grid(row=row, column=0, sticky='ew', padx=(0, 8), pady=4)
            labels.append(title)
            if choices:
                control = ttk.Combobox(form, textvariable=variable, values=choices, state='readonly',
                                       width=8, style='System.TCombobox', font=('Microsoft YaHei UI', -14))
            else:
                control = ttk.Entry(form, textvariable=variable, width=8, style='System.TEntry',
                                    font=('Microsoft YaHei UI', -14))
            control.grid(row=row, column=1, columnspan=1 if unit else 2, sticky='ew', pady=4)
            if unit:
                tk.Label(form, text=unit, bg='white', fg=MUTED, font=('Segoe UI', -13)).grid(
                    row=row, column=2, sticky='w', padx=(8, 0))

        self.inspector_scroll.yview_moveto(0)
        if not self.selected:
            self._build_node_directory(label)
        if self.selected:
            kind, identity = self.selected
            if kind == 'edge':
                edge = next(e for e in self.project['connections'] if e['id']==identity)
                label(identity + ' · 供电支路', heading=True)
                label(f"{edge['source']['id']} / OUT{edge['source']['output']} → {edge['target']}")
                mode=tk.StringVar(value='二极管隔离 / OR' if edge['mode']=='diode' else '直连')
                vf=tk.StringVar(value=str(edge['vf']))
                enabled=tk.BooleanVar(value=edge['enabled'])
                form, labels = make_form()
                field(form, labels, 0, '支路类型', mode, choices=['直连', '二极管隔离 / OR'])
                field(form, labels, 1, '二极管压降 Vf', vf, 'V')
                ttk.Checkbutton(self.inspector,text='启用此供电支路',variable=enabled).pack(anchor='w',pady=8)
                def apply_edge():
                    try:
                        candidate=copy.deepcopy(self.project)
                        item=next(e for e in candidate['connections'] if e['id']==identity)
                        item.update(mode='diode' if mode.get()!='直连' else 'direct',vf=float(vf.get()),enabled=enabled.get())
                        self.project=model.normalize_project(candidate)
                        self.changed('支路设置已更新。')
                        self.render()
                        return True
                    except Exception as error:
                        messagebox.showerror('供电支路',str(error),parent=self.root)
                        return False
                self._commit_edit=apply_edge;self._inspector_vars=[mode,vf,enabled]
                if edge['mode']=='diode':
                    def reset_diode():
                        self.project['layout'].setdefault('diodes',{}).pop(identity,None)
                        self.changed('二极管已恢复自动布置。');self.render()
                    ttk.Button(self.inspector,text='重置二极管位置',command=reset_diode).pack(fill='x',pady=6)
                ttk.Button(self.inspector, text='断开连接', style='Remove.System.TButton',
                           command=lambda: self.disconnect(identity)).pack(fill='x')
            else:
                item = next((n for n in self.project[model.COLLECTIONS[kind]] if n['id'] == identity), None)
                if item:
                    label(identity + ' · ' + topology_label(kind, item.get('spec', {})), heading=True)
                    if kind == 'unit':
                        ttk.Button(self.inspector, text='进入电源设计 →', style='SystemPrimary.TButton',
                                   command=lambda: self.schedule_open_unit(identity)).pack(fill='x', pady=(0, 12))
                    fields = [('name', '名称', '')]
                    if kind == 'bus':
                        fields += [('min', '最小电压', 'V'), ('max', '最大电压', 'V'), ('capacity', '输入容量', 'W')]
                    if kind=='load':
                        fields += [('power', '负载功耗', 'W'), ('min', '允许输入下限', 'V'), ('max', '允许输入上限', 'V')]
                    elif kind=='junction':
                        fields += [('capacity', 'OR 母线容量', 'W')]
                    variables = {}
                    form, labels = make_form()
                    for row, (key, text, unit) in enumerate(fields):
                        v = tk.StringVar(value=str(item[key]))
                        field(form, labels, row, text, v, unit)
                        variables[key] = v
                    if kind == 'load':
                        label('输入上下限为 0 时，表示该项不限。')
                    enabled=tk.BooleanVar(value=item['enabled'])
                    ttk.Checkbutton(self.inspector,text='启用节点（关闭可模拟掉电）',variable=enabled).pack(anchor='w',pady=8)
                    def apply():
                        try:
                            candidate = copy.deepcopy(self.project)
                            obj = next(n for n in candidate[model.COLLECTIONS[kind]] if n['id'] == identity)
                            obj.update({k: v.get() if k == 'name' else float(v.get()) for k, v in variables.items()})
                            obj['enabled']=enabled.get()
                            self.project = model.normalize_project(candidate)
                            self.changed()
                            self.render()
                            return True
                        except Exception as error:
                            messagebox.showerror('节点配置', str(error), parent=self.root)
                            return False
                    self._commit_edit=apply;self._inspector_vars=[*variables.values(),enabled]
                    if kind != 'bus':
                        label('新增供电关系（保留现有支路）')
                        values, sources = ['选择上游输出…'], [None]
                        for bus in self.project['sources']:
                            values.append(bus['id'] + ' · DC')
                            sources.append(dict(kind='bus', id=bus['id'], output=1))
                        for unit in self.project['units']:
                            if unit['id'] == identity:
                                continue
                            for i, rail in enumerate(unit['rails'], 1):
                                from qr_bias import internal_port
                                if internal_port(unit['spec'],i):
                                    continue
                                values.append(f"{unit['id']} · OUT{i} · {rail['V_out']:.4g} V")
                                sources.append(dict(kind='unit', id=unit['id'], output=i))
                        for junction in self.project['junctions']:
                            if junction['id']!=identity:
                                values.append(junction['id']+' · OR 母线')
                                sources.append(dict(kind='junction',id=junction['id'],output=1))
                        box = ttk.Combobox(self.inspector, values=values, state='readonly', width=27)
                        box.current(0)
                        box.pack(fill='x', pady=(0, 10))
                        box.bind('<<ComboboxSelected>>', lambda e: self.choose_source(identity, sources[box.current()]) if box.current()>0 else None)
                        for edge in model.incoming(self.project,identity):
                            text=f"{edge['source']['id']} · "+(f"Vf {edge['vf']:g} V" if edge['mode']=='diode' else '直连')+(' · 已停用' if not edge['enabled'] else '')
                            def edit_branch(eid=edge['id']):
                                if self.save_inspector():
                                    previous = self.selected
                                    self.selected=('edge',eid)
                                    update_selection(self, previous)
                                    self.show_inspector()
                            ttk.Button(self.inspector,text=text+' · 编辑',command=edit_branch).pack(fill='x',pady=4)
                    if kind == 'unit':
                        ttk.Button(self.inspector, text='沿用上游电压', command=lambda: self.sync(identity)).pack(fill='x', pady=6)
                    ttk.Button(self.inspector, text='删除节点', style='Remove.System.TButton',
                               command=self.delete_selected).pack(fill='x', pady=6)
        for widget in self.inspector.winfo_children():
            if isinstance(widget,ttk.Button) and not widget.cget('style'):widget.configure(style='System.TButton')
            elif isinstance(widget,ttk.Combobox):widget.configure(style='System.TCombobox',font=('Microsoft YaHei UI',-14))
            elif isinstance(widget,ttk.Entry):widget.configure(style='System.TEntry',font=('Microsoft YaHei UI',-14))
            elif isinstance(widget,ttk.Checkbutton):widget.configure(style='System.TCheckbutton')
        for variable in self._inspector_vars:variable.trace_add('write',self.mark_edit_dirty)
        from ui_preferences import apply_studio_fonts,font_size
        size = font_size()
        apply_studio_fonts(self.inspector, size)
        self._style_tree_controls(size)

    @staticmethod
    def _check_status(check):
        if not (check['capacity'] or check['interfaces']):
            return '暂无可检查的供电端口或节点'
        capacity = sum(not row['ok'] for row in check['capacity'])
        interfaces = sum(not row['ok'] or bool(row['unavailable']) for row in check['interfaces'])
        if capacity or interfaces:
            findings = (('功率预算', capacity), ('供电与启动条件', interfaces))
            return '待复核 · ' + ' · '.join(f'{name} {count} 项' for name, count in findings if count)
        return '供电预算与接口满足 · 单元性能请看工程验收'

    def show_checks(self):
        if self._network_review_window is not None and self._network_review_window.winfo_exists():
            self._network_review_window.lift()
            return
        window=tk.Toplevel(self.root);window.title('系统供电预算与接口检查');window.geometry('1000x620')
        self._network_review_window=window
        self._populate_network_review(window)

    def _populate_network_review(self,window):
        for child in window.winfo_children():
            child.destroy()
        check=self._review
        if check is None:
            ttk.Label(window,textvariable=self.check_summary,style='SystemConclusion.TLabel').pack(padx=16,pady=16)
            return
        ttk.Label(window, text=self._check_status(check), style='SystemConclusion.TLabel').pack(
            fill='x', padx=16, pady=(16, 5))
        book=ttk.Notebook(window);book.pack(fill='both',expand=True,padx=16,pady=(0, 8))
        def page(title,headers,rows):
            frame=ttk.Frame(book);book.add(frame,text=title)
            tree=ttk.Treeview(frame,columns=tuple(range(len(headers))),show='headings',selectmode='browse')
            vs=ttk.Scrollbar(frame,orient='vertical',command=tree.yview);tree.configure(yscrollcommand=vs.set)
            tree.pack(side='left',fill='both',expand=True);vs.pack(side='right',fill='y')
            for i,h in enumerate(headers):tree.heading(i,text=h);tree.column(i,width=145,anchor='w')
            tree.tag_configure('warn',background='#fff4e5',foreground='#976122')
            for values,ok in rows:tree.insert('', 'end', values=values,tags=() if ok else ('warn',))
        page('功率预算',['端口','正常功率 / W','已算最大功率 / W','配置容量 / W','状态'],[
            ((r['port'],f"{r['normal']:.4g}",f"{r['allocated']:.4g}",f"{r['capacity']:.4g}",'满足容量' if r['ok'] else '待复核'),r['ok']) for r in check['capacity']])
        page('电压与失电',['节点','已确认电压 / V','允许范围 / V','状态'],[
            ((r['name'],('待确认' if r['unverified'] else '无供电') if r['source_min'] is None else f"{r['source_min']:.4g}–{r['source_max']:.4g}",
              f"{r['design_min']:.4g}–{r['design_max']:.4g}",r['note']),r['ok'] and not r['unavailable']) for r in check['interfaces']])
        ttk.Label(window,text='反馈端口按设计设定值检查。非反馈端口使用同一硬件、同一场景负载的耦合工作点。',
                  style='System.TLabel', padding=(16, 8)).pack(fill='x')

    def choose_source(self, identity, source):
        if not self.save_inspector():
            return
        self.link = source
        self.finish_link(identity)

    def disconnect(self, identity):
        model.disconnect(self.project, identity)
        self.selected=None
        self.changed('供电连接已断开，单元设计参数已保留。')
        self.render()

    def sync(self, identity):
        if not self.save_inspector():
            return
        try:
            lo, hi = model.sync_input(self.project, identity)
            self.changed(f'输入范围已更新为 {lo:g}–{hi:g} V。')
            self.render()
        except Exception as error:
            messagebox.showerror('更新输入电压', str(error), parent=self.root)

    def add_bus(self):
        self.add_node('bus')

    def add_unit(self):
        self.add_node('unit')

    def add_ldo(self):
        if len(self.project['units'])>=24 or not self.save_inspector():return
        from ldo import DEFAULTS
        identity=model.next_id(self.project,'LDO')
        self.project['units'].append(dict(id=identity,name='新增 LDO 线性稳压器',spec=copy.deepcopy(DEFAULTS),enabled=True))
        self.project=model.normalize_project(self.project);self.selected=('unit',identity);self.changed('LDO 已增加，连接上游后进入专用线性稳压设计。');self.render()

    def load_ldo_example(self):
        self._load_architecture_example('SYSTEM_LDO.json')

    def add_node(self,kind):
        collection=model.COLLECTIONS[kind]
        if len(self.project[collection]) >= (24 if kind in ('bus','unit') else 48) or not self.save_inspector():
            return
        identity = model.next_id(self.project, {'bus':'BUS','unit':'PSU','junction':'OR','load':'LOAD'}[kind])
        item=dict(id=identity,name={'bus':'新增输入源','unit':'新增电源','junction':'二极管竞争供电母线','load':'自定义负载'}[kind],enabled=True)
        if kind=='bus':item.update(min=20,max=30,capacity=100)
        elif kind=='unit':item.update(spec=model.fresh_project()['units'][0]['spec'])
        elif kind=='junction':item.update(capacity=100)
        else:item.update(power=1,min=0,max=0)
        self.project[collection].append(item)
        self.project = model.normalize_project(self.project)
        self.selected = (kind, identity)
        self.changed()
        self.render()

    def delete_selected(self):
        if not self.selected:
            return
        kind, identity = self.selected
        if kind == 'edge':
            return self.disconnect(identity)
        self.removal = model.remove_node(self.project, kind, identity)
        if kind == 'unit':
            self._unit_tokens.pop(identity, None)
            self._release_editor(identity)
        self.selected = None
        self.changed('节点已删除，下级输入已断开。可撤销删除。')
        self.render()

    def undo(self):
        if self.removal:
            try:
                model.restore_node(self.project, self.removal)
                self.removal = None
                self.changed('已撤销删除。')
                self.render()
            except Exception as error:
                self.status.set(str(error))

    def arrange(self):
        if not self.save_inspector():
            return
        model.auto_layout(self.project)
        self.changed('已按供电层级紧凑排列。')
        self.render()
        self.fit_canvas()

    def new(self):
        if self._replace_project(model.normalize_project(model.fresh_project()),'已创建电源树 · 含示范单元'):
            self._demo_project=self.project

    def pick_unit_example(self):
        from example_catalog import available_examples
        menu=tk.Menu(self.root,tearoff=False)
        for name,label in available_examples().items():
            menu.add_command(label=label,command=lambda n=name,caption=label:self.open_example_copy(n,caption))
        try:
            menu.tk_popup(self.root.winfo_pointerx(),self.root.winfo_pointery())
        finally:
            menu.grab_release()

    def open_single_design(self):
        from initial_design_ui import show
        return show(self,on_create=lambda cfg:self._adopt_unit(cfg,f"{cfg['topology']} 单电源初版"))

    def open_example_copy(self,filename,caption):
        from isolated_ui import example_copy
        try:
            config,raw=example_copy(filename)
            return self._adopt_unit(config,caption+' · 副本',(filename,raw))
        except (ValueError,KeyError,OSError) as error:
            messagebox.showerror('打开示例副本',str(error),parent=self.root)
            return False

    def _adopt_unit(self,config,title,origin=None):
        try:
            candidate=model.single_design(config,title)
        except (ValueError,KeyError,TypeError) as error:
            messagebox.showerror('新建单电源',str(error),parent=self.root)
            return False
        if not self._replace_project(candidate,'独立工程 · 输入源容量按标称需求估算',new_design=True):
            return False
        if origin:
            self._geometry_origin=(self.project,'PSU-01',origin)
        self.root.after_idle(lambda:self.schedule_open_unit('PSU-01') if self.project is candidate else None)
        return True

    def load_example(self):
        self._load_architecture_example('SYSTEM_AUX_ORING.json')

    def _load_architecture_example(self, filename):
        try:
            candidate = model.load_project(resource_path('examples/' + filename))
        except (OSError, ValueError) as error:
            messagebox.showerror('载入架构示例', str(error), parent=self.root)
            return
        return self._replace_project(candidate,'已载入架构示例')

    def _replace_project(self,candidate,caption,*,new_design=False,restore=False):
        if not self.save_inspector():
            return False
        title = self.title.get().strip()[:120]
        if title and title != self.project['title']:
            self.rename_project()
        if self.project != self._project_baseline:
            choice = messagebox.askyesnocancel('切换工程', '切换前是否保存当前系统工程？', parent=self.root)
            if choice is None or (choice and not self.save()):
                return False
        if not restore:
            self._previous_project=(self.project,self._project_baseline,self.path,self._geometry_origin)
        self._reset_unit_views()
        self._geometry_origin = None
        self.project = candidate
        if not restore:
            model.auto_layout(self.project)
        self.title.set(self.project['title'])
        self.path = self.selected = self.removal = self.link = self.drag = None
        self._drag_dirty = False
        if restore:
            _,self._project_baseline,self.path,self._geometry_origin=self._previous_project
            self._previous_project=None
        else:
            self._project_baseline = None if new_design else copy.deepcopy(self.project)
        self.render()
        self.changed(f"{caption} · {self.project['title']}")
        self.root.after_idle(self.fit_canvas)
        return True

    def restore_previous_project(self):
        if not self._previous_project:
            self.status.set('本次没有可恢复的工程。')
            return
        self._replace_project(self._previous_project[0],'已恢复切换前的工程',restore=True)

    def open_file(self):
        path = filedialog.askopenfilename(parent=self.root, title='打开系统工程或原电源配置', filetypes=[('JSON', '*.json')])
        if not path:
            return
        try:
            from pathlib import Path
            source=Path(path).read_bytes()
            raw=json.loads(source.decode('utf-8-sig'))
            candidate = model.load_project_data(raw)
            self._reset_unit_views()
            self.project = candidate
            self._previous_project=None
            self._geometry_origin=None
            if not raw.get('schema_version') and not raw.get('schema') and len(self.project['units'])==1:
                self._geometry_origin=(self.project,self.project['units'][0]['id'],(Path(path).name,source))
            self.path = path if raw.get('schema_version') == model.SCHEMA else None
            self.title.set(self.project['title'])
            self.selected, self.removal = None, None
            self.changed('已打开系统工程。' if self.path else '已将配置导入为单独的电源模块。')
            self.render()
            self._project_baseline = copy.deepcopy(self.project)
            self._save_state.set('已打开工程文件' if self.path else '已导入配置 · 待保存工程')
            self.root.after_idle(self.fit_canvas)
        except Exception as error:
            messagebox.showerror('打开工程', str(error), parent=self.root)

    def save(self, *, save_as=False):
        if self.calculator is not None and not self._apply_unit_config(self.calculator):
            return False
        if not self.save_inspector():
            return False
        self.rename_project()
        path = self.path
        if not path or save_as:
            path = filedialog.asksaveasfilename(parent=self.root, title='保存完整系统工程',
                initialfile=self.project['title'] + '.json', defaultextension='.json', filetypes=[('JSON', '*.json')])
        if path:
            try:
                model.save_project(self.project, path)
                self.path = path
                self._project_baseline = copy.deepcopy(self.project)
                self._save_state.set('已保存到工程文件')
                self.status.set('系统工程已保存：' + path)
                return True
            except Exception as error:
                messagebox.showerror('保存工程', str(error), parent=self.root)
        return False

    def schedule_open_unit(self, identity):
        if self._opening_unit is not None or self.calculator is not None:
            return
        if self.report_process and self.report_process.is_alive():
            self.status.set('系统报告正在生成。完成后即可进入单元设计。')
            return
        if not self.save_inspector():
            return
        project = self.project
        cached = self._editors.get(identity)
        if cached and cached['spec'] == model.unit_by_id(self.project, identity)['spec']:
            self.open_unit(identity)
            return
        self._save_state.set('正在打开电源设计…')
        self._opening_view.grid(row=0, column=0, sticky='nsew')
        self._opening_view.tkraise()

        def open_after_redraw():
            self._opening_unit = None
            try:
                if self.project is project:
                    self.open_unit(identity)
                if self.calculator is None:
                    self._save_state.set('系统工程')
            finally:
                self._opening_view.grid_remove()

        self._opening_unit = self.root.after(24, open_after_redraw)

    def open_unit(self, identity):
        if self._opening_unit is not None or self.calculator is not None:
            return None
        if self.report_process and self.report_process.is_alive():
            self.status.set('系统报告正在生成。完成后即可进入单元设计。')
            return None
        if not self.save_inspector():
            return None
        self.root.configure(cursor='watch')
        container = None
        try:
            original = model.unit_by_id(self.project, identity)
            unit = model.prepare_unit(self.project, identity)
            from ldo import is_ldo
            size = int(self._font_choice.get())
            editor = self._editors.get(identity)
            if editor and editor['spec'] == unit['spec']:
                app = editor['app']
                container = app.container
                if editor['font_size'] != size:
                    app.set_font_size(size)
                    editor['font_size'] = size
                self._editors.pop(identity)
                self._editors[identity] = editor
            else:
                self._release_editor(identity)
                self._trim_editors(self._MAX_EDITORS - 1)
                container = ttk.Frame(self._views, style='System.TFrame')
                if is_ldo(unit['spec']):
                    from ldo_ui import LdoDesigner as Designer
                else:
                    from main import PowerSupplyAnalyzer as Designer
                app = Designer(self.root, initial_config=copy.deepcopy(unit['spec']), container=container,
                               on_return=self.back_to_architecture)
                app._workspace_tasks = self.simulation_tasks
                app._task_unit = (identity, self._unit_tokens.setdefault(identity, object()))
                editor = {'id': identity, 'spec': copy.deepcopy(unit['spec']), 'app': app,
                          'font_size': size, 'applied_config': None}
                self._editors[identity] = editor
                if hasattr(app, 'restore_result_page'):
                    app.restore_result_page(self._unit_page_states.get(identity))
            self._editor = editor
            origin = getattr(self, '_geometry_origin', None)
            if origin and origin[0] is self.project and origin[1] == identity:
                app._geometry_source = origin[2]
            self._canvas_view = (self.canvas.xview()[0], self.canvas.yview()[0])
            self._unit_graph_changed = (unit is not original)
            self._unit_active_changed = self.project.get('activeUnit') != identity
            self.project['activeUnit'] = identity
            self._unit_detached.clear()
            self.calculator = app
            self._architecture.grid_remove()
            container.grid(row=0, column=0, sticky='nsew')
            container.tkraise()
            self._show_unit_header(unit, app)
            container.focus_set()
            return app
        except Exception as error:
            self._release_editor(identity)
            if container is not None and container.winfo_exists():
                container.destroy()
            self.calculator = None
            self._show_architecture_header()
            self._architecture.grid()
            messagebox.showerror('打开电源设计', str(error), parent=self.root)
        finally:
            self.root.configure(cursor='')

    def _show_unit_header(self, unit, app):
        if hasattr(app, 'power_supply_name'):
            app.power_supply_name = unit['name']
        self._back_button.pack(side='left', before=self._header_title.master, padx=(0, 12))
        self._context_title.set(unit['id'] + ' · ' + unit['name'])
        self._save_state.set('编辑单元参数 · 保存工程可写入文件')
        self.report_button.grid_remove()
        self._calculate_button.grid(row=0, column=2, padx=(0, 8), sticky='ew')
        menu = tk.Menu(self._unit_report_button, tearoff=False)
        if hasattr(app, '_export_report_ui'):
            from report_demo_ui import populate_unit_report_menu
            populate_unit_report_menu(menu, app)
        else:
            for kind in ('docx', 'xlsx', 'json'):
                menu.add_command(label=kind.upper(), command=lambda fmt=kind: app.report(fmt))
        self._unit_report_button.configure(menu=menu)
        self._unit_report_button.grid(row=0, column=4, sticky='ew')
        if hasattr(app, '_open_simulation_center'):
            self._simulation_button.configure(text='仿真配置中心')
            self._simulation_button.grid()
        else:
            self._simulation_button.grid_remove()
        self.root.configure(menu=getattr(app, 'workspace_menu', self._ldo_menu))
        self._layout_workbench_header()

    def _show_architecture_header(self):
        self._back_button.pack_forget()
        self._context_title.set('电源树  /  系统架构')
        self._calculate_button.grid_remove()
        self._unit_report_button.grid_remove()
        menu = self._unit_report_button.cget('menu')
        if menu:
            self._unit_report_button.configure(menu='')
            self.root.nametowidget(str(menu)).destroy()
        self.report_button.grid()
        self._simulation_button.configure(text='仿真配置')
        self._simulation_button.grid()
        self.root.configure(menu=self._architecture_menu)
        self._layout_workbench_header()

    def _apply_unit_config(self, app):
        editor = self._editor
        identity = editor['id']
        try:
            config = app._config_dict()
            current = model.unit_by_id(self.project, identity)
            if config == editor['applied_config'] and current['spec'] == editor['spec']:
                return True
            detached = model.set_unit_config(self.project, identity, config)
        except Exception as error:
            self._save_state.set('请修正单元参数')
            messagebox.showerror('单元参数', '参数未能应用到工程：\n' + str(error), parent=self.root)
            field = getattr(error, 'input_widget', None)
            if field is not None and field.winfo_ismapped():
                field.focus_set()
                if isinstance(field, ttk.Entry):
                    field.selection_range(0, 'end')
            return False
        editor['spec'] = copy.deepcopy(model.unit_by_id(self.project, identity)['spec'])
        editor['applied_config'] = copy.deepcopy(config)
        self._unit_graph_changed = True
        if detached:
            self._unit_detached.update(detached)
            self._save_state.set('输出端口减少，已断开：' + '、'.join(detached))
        elif self.project != self._project_baseline:
            self._save_state.set('已应用到当前工程 · 待保存文件')
        return True

    def back_to_architecture(self, app=None):
        app = self.calculator if app is None else app
        if app is None or app is not self.calculator:
            return False
        center = getattr(app, '_simulation_center', None)
        if not self._apply_unit_config(app):
            return False
        diagnosis=getattr(app,'_diagnosis_window',None)
        if diagnosis is not None and diagnosis.winfo_exists():
            diagnosis.destroy()
        if center and not center.closed:
            if center.running():
                center.window.withdraw()
            else:
                center.close()
        identity = self._editor['id']
        if hasattr(app, 'selected_result_page'):
            self._unit_page_states[identity] = app.selected_result_page()
        self.calculator = None
        self._editor = None
        app.container.grid_remove()
        self._architecture.grid()
        self._show_architecture_header()
        previous_selection = self.selected
        self.selected = ('unit', identity)
        note = '单元设计已应用到当前工程。'
        if self._unit_detached:
            note += '输出端口减少，已断开：' + '、'.join(sorted(self._unit_detached))
        if self._unit_graph_changed or self._unit_active_changed:
            self.changed(note)
        else:
            self._refresh_save_state()
            self.status.set(note)
        if self._unit_graph_changed:
            self.render()
        elif previous_selection != self.selected:
            update_selection(self, previous_selection)
            self.show_inspector()
        for view, move, position in zip((self.canvas.xview, self.canvas.yview),
                                        (self.canvas.xview_moveto, self.canvas.yview_moveto),
                                        self._canvas_view):
            if view()[0] != position:
                move(position)
        self.canvas.focus_set()
        if self._system_simulation_return and not (center and not center.closed and center.running()):
            restore, self._system_simulation_return = self._system_simulation_return, None
            self.root.after_idle(restore)
        self._system_simulation_return = None
        return True

    def _release_editor(self, identity):
        editor = self._editors.pop(identity, None)
        if editor is None:
            return
        if editor is self._editor:
            self._editor = None
        if self._editor_running(editor):
            editor['app']._simulation_center.window.withdraw()
            self._retired_editors.append(editor)
            return
        self._dispose_editor(editor)

    @staticmethod
    def _editor_running(editor):
        center = getattr(editor['app'], '_simulation_center', None)
        return bool(center and not center.closed and center.running())

    def _trim_editors(self, limit):
        for key, editor in list(self._editors.items()):
            if len(self._editors) <= limit:
                break
            if self.calculator is not editor['app'] and not self._editor_running(editor):
                self._release_editor(key)

    def _collect_simulation_editors(self):
        for editor in self._retired_editors[:]:
            if not self._editor_running(editor):
                self._retired_editors.remove(editor)
                self._dispose_editor(editor)
        self._trim_editors(self._MAX_EDITORS)

    @staticmethod
    def _dispose_editor(editor):
        app = editor['app']
        if hasattr(app, 'dispose'):
            app.dispose()
        menu = getattr(app, 'workspace_menu', None)
        if menu is not None:
            menu.destroy()
        app.container.destroy()

    def _reset_unit_views(self):
        self._unit_tokens.clear()
        if self._opening_unit is not None:
            self.root.after_cancel(self._opening_unit)
            self._opening_unit = None
            self._opening_view.grid_remove()
        for identity in tuple(self._editors):
            self._release_editor(identity)
        self._unit_page_states.clear()

    def calculate_current(self):
        app = self.calculator
        if app is None:
            return
        if hasattr(app, 'request_update'):
            app.request_update()
        else:
            app.compute()

    def open_current_simulation(self):
        if self.calculator is None:
            self.show_sequence()
        elif hasattr(self.calculator, '_open_simulation_center'):
            self.calculator._open_simulation_center()

    def open_current_config(self):
        if self.calculator is None:
            self.open_file()
        elif hasattr(self.calculator, 'load_config'):
            self.calculator.load_config()

    def export_current_report(self):
        if self.calculator is None:
            self.export_report()
        elif hasattr(self.calculator, '_export_report_ui'):
            self.calculator._export_report_ui()
        else:
            self.calculator.report('docx')

    def close(self):
        active = [e for e in (*self._editors.values(), *self._retired_editors) if self._editor_running(e)]
        if active:
            for editor in active:
                center = editor['app']._simulation_center
                if not center.close_pending:
                    center.close()
            self._save_state.set('正在停止后台仿真，等待运行记录保存。')
            self.root.after(150, self.close)
            return
        if self.calculator is not None:
            if not self.back_to_architecture():
                return
        if not self.save_inspector():return
        if self._sequence_dialog and self._sequence_dialog.job is not None:
            self._sequence_dialog.close()
            self.status.set('正在停止联合启停仿真，停止后关闭画布。')
            self.root.after(150,self.close)
            return
        if self.report_process and self.report_process.is_alive():
            self.report_stop.set()
            self.report_process.terminate()
            self.report_process.join(timeout=1)
        self.rename_project()
        self.simulation_tasks.hide()
        self._collect_simulation_editors()
        self._reset_unit_views()
        self.root.destroy()

    def show_sequence(self):
        if not self.save_inspector():return
        try:
            from simulation_center import show
            return show(self, 'sequence', system=True)
        except Exception as error:
            messagebox.showerror('联合启停仿真',str(error),parent=self.root)

    def export_report(self):
        if self.report_process and self.report_process.is_alive():
            self.report_stop.set()
            self.status.set('正在取消报告，当前单元完成后停止。')
            return
        if not self.save_inspector():
            return
        self.rename_project()
        if not list(model.all_nodes(self.project)):
            self.status.set('请先增加至少一个节点。')
            return
        path = filedialog.asksaveasfilename(parent=self.root, title='导出系统与所有电源模块报告', initialfile=self.project['title'] + '报告包.zip', defaultextension='.zip', filetypes=[('ZIP', '*.zip')])
        if not path:
            return
        from system_report_worker import export_system_report
        from report_demo_ui import begin_demo
        ctx = multiprocessing.get_context('spawn')
        self.report_events, self.report_stop = ctx.Queue(), ctx.Event()
        self.report_demo = begin_demo(self.root, 'system', self.project['title'] + ' · 系统报告', cancel=self.report_stop.set)
        if self.report_demo:
            self.report_demo.post('calculation', '正在检查电源树、功率预算和各单元输入。')
        self.report_process = ctx.Process(target=export_system_report, args=(copy.deepcopy(self.project), path,
            self.report_events, self.report_stop, self.report_demo is not None), daemon=True)
        try:
            self.report_process.start()
        except Exception as error:
            self.status.set('系统报告启动失败 · ' + str(error))
            if self.report_demo:
                self.report_demo.finish('failed', self.status.get())
            self.report_process = None
            self.report_events.close()
            return
        self.report_button.configure(text='取消报告')
        self.status.set('正在生成系统报告。可继续查看架构。')
        self.root.after(150, self.poll_report)

    def poll_report(self):
        finished = False
        try:
            while True:
                kind, payload = self.report_events.get_nowait()
                if kind == 'progress':
                    self.status.set('报告生成：' + payload)
                elif kind == 'demo' and self.report_demo:
                    self.report_demo.post(**payload)
                elif kind == 'done':
                    finished = True
                    successful, total = payload['successful'], payload['total']
                    status = '已导出系统报告' if successful == total else '已导出部分系统报告'
                    self.status.set(f"{status}。{successful}/{total} 个单元的报告完整。\n{payload['path']}")
                    if self.report_demo:
                        state = 'complete' if successful == total else 'partial'
                        self.report_demo.post('calculation', f'{successful} / {total} 个单元的报告完整。', state=state)
                        self.report_demo.post('report', '系统报告包已保存。', state='complete')
                        self.report_demo.finish(state, status+'。', payload['path'])
                elif kind in ('error', 'cancelled'):
                    finished = True
                    self.status.set('报告：' + str(payload))
                    if self.report_demo:
                        self.report_demo.finish('failed' if kind == 'error' else 'cancelled', str(payload))
        except queue.Empty:
            pass
        if not finished and self.report_process.is_alive():
            self.root.after(200, self.poll_report)
        else:
            if not finished:
                self.status.set('报告进程已结束，请检查输出或重试。')
                if self.report_demo:
                    self.report_demo.finish('failed', self.status.get())
            self.report_button.configure(text='导出系统报告')
            self.report_process.join(timeout=.1)
