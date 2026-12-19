"""Desktop-only LLC controller panel and compatible symbol exports."""
from tkinter import Canvas, ttk

from llc_symbols import draw_llc, llc_component_rows, llc_controller_reference
from power_stage import fmt_eng


class SimulationLogicPanel(ttk.Frame):
    """Resizable LLC block diagram and explanations for the experiment inputs."""

    _HELP = {
        'enable_delay_ms': '从仿真时间零点到外部使能的延时。使能后按设计参数中的软启动时序运行。',
        'step_ms': '负载开始跳变的时间。应留出启动和初始负载收敛所需的时间。',
        'stop_ms': '时域观察终点。时域数据用于启动、应力和载荷变化后的恢复统计。',
        'simulation_threads': '每个 LTspice 工况可使用的逻辑线程上限。',
        'simulation_timeout_s': '一个时域工况允许运行的最长时间。超时会保留失败状态和原因。',
        'comparison_tolerance_pct': '软件计算值与开关仿真值对比时使用的相对偏差阈值。',
        'include_cap_esl': '为输入和输出电容支路加入已配置的 ESL，用于观察更快的边沿与尖峰。',
        'fra_enabled': '在稳态工作点附近进行开关级频率响应测量，并与计算得到的环路对比。',
        'fra_start_hz': '开关级频率响应的起始注入频率。',
        'fra_stop_hz': '开关级频率响应的最高注入频率。扫描须落在计算环路和仿真的有效频带内。',
        'fra_oct': '每倍频程的注入频点数。增加密度会增加开关仿真时长。',
        'fra_amplitude_pct': '主要注入信号的幅度。另以较小幅值复核同一频点的线性程度。',
        'fra_timeout_s': '单项开关级频率响应试验允许运行的最长时间。',
    }

    def __init__(self, parent, parameters):
        super().__init__(parent, padding=(10, 0, 0, 0), width=640)
        from PIL import Image
        from docs.llc_control_diagrams import render_llc_control
        from llc_settings import effective

        self.parameters = effective(parameters)
        self._active = None
        self._resize_job = None
        self._image_size = None
        self._photo = None
        self._zoom = 1.
        with Image.open(render_llc_control(self.parameters['control_mode'])) as diagram:
            self._figure = diagram.copy()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        ttk.Label(head, text='LLC 控制器功能框图', style='Param.TLabel').pack(side='left')
        for label, factor in (('适合窗口', None), ('+', 1.2), ('−', 1/1.2)):
            ttk.Button(head, text=label, width=10 if factor is None else 3,
                       command=lambda f=factor:self._resize(f)).pack(side='right', padx=(3, 0))
        view = ttk.Frame(self)
        view.grid(row=3, column=0, sticky='nsew')
        view.columnconfigure(0, weight=1)
        view.rowconfigure(0, weight=1)
        self.canvas = Canvas(view, width=390, height=205, highlightthickness=1,
                             highlightbackground='#b5c5d3', background='white')
        self.canvas.grid(row=0, column=0, sticky='nsew')
        xbar = ttk.Scrollbar(view, orient='horizontal', command=self.canvas.xview)
        ybar = ttk.Scrollbar(view, orient='vertical', command=self.canvas.yview)
        xbar.grid(row=1, column=0, sticky='ew')
        ybar.grid(row=0, column=1, sticky='ns')
        self.canvas.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        self._picture = self.canvas.create_image(0, 0, anchor='nw')
        self.canvas.bind('<Configure>', self._schedule_resize)
        self.canvas.bind('<ButtonPress-1>', lambda event:self.canvas.scan_mark(event.x, event.y))
        self.canvas.bind('<B1-Motion>', lambda event:self.canvas.scan_dragto(event.x, event.y, gain=1))
        self.spec = ttk.Label(self, style='ResultConclusion.TLabel', justify='left', wraplength=555)
        self.spec.grid(row=1, column=0, sticky='ew', pady=(0, 4))
        self.description = ttk.Label(self, style='Muted.TLabel', justify='left', wraplength=555)
        self.description.grid(row=2, column=0, sticky='ew', pady=(0, 4))
        self.bind('<Configure>', self._wrap, add='+')
        self.bind('<Destroy>', self._cancel_resize, add='+')
        self.refresh()

    def _wrap(self, event):
        if event.widget is self:
            width = max(180, event.width - 22)
            for label in (self.spec, self.description):
                label.configure(wraplength=width)

    def _cancel_resize(self, event):
        if event.widget is self and self._resize_job is not None:
            self.after_cancel(self._resize_job)
            self._resize_job = None

    def _schedule_resize(self, _event=None):
        if self._resize_job is None:
            self._resize_job = self.after(40, self._draw)

    def _resize(self, factor):
        self._zoom = 1. if factor is None else min(4., max(.65, self._zoom * factor))
        self._schedule_resize()

    def _draw(self):
        from PIL import Image, ImageTk

        self._resize_job = None
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if min(width, height) <= 10:
            return
        fw, fh = self._figure.size
        scale = min(1., min((width-12)/fw, (height-12)/fh) * self._zoom)
        size = max(1, round(fw*scale)), max(1, round(fh*scale))
        if size != self._image_size:
            canvas_image = self._figure.resize(size, Image.Resampling.LANCZOS)
            self._photo = ImageTk.PhotoImage(canvas_image, master=self.canvas)
            self.canvas.itemconfigure(self._picture, image=self._photo)
            self._image_size = size
        self.canvas.coords(self._picture, max(6, (width-size[0])/2), max(6, (height-size[1])/2))
        self.canvas.configure(scrollregion=(0, 0, max(width, size[0]+12), max(height, size[1]+12)))
        if self._zoom == 1.:
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)

    def select(self, key):
        self._active = key if key in self._HELP else None
        self.refresh()

    def refresh(self):
        from spice_export import SETTINGS

        p = self.parameters
        bridge = '半桥' if p['llc_bridge'] == 'half' else '全桥'
        freq = f"{fmt_eng(p['llc_fmin'], 'Hz')}–{fmt_eng(p['llc_fmax'], 'Hz')}"
        from llc_magnetic_model import magnetic_model
        m = magnetic_model(p)
        tank = f"Lr {fmt_eng(m['lr'],'H')} · Cr {fmt_eng(p['llc_cr'],'F')} · Lm {fmt_eng(m['lm'],'H')}"
        self.spec.configure(text=f"{bridge} · 开关频率 {freq} · 桥臂死区 {fmt_eng(p['llc_dead_time'], 's')}\n"
                                 f"{tank} · 电路等效匝比 {m['n']:.4g}:1")
        key = self._active
        context = f'{SETTINGS[key][3]}\n{self._HELP[key]}' if key in SETTINGS and key in self._HELP else (
            '仿真沿用当前桥式、谐振腔、外环和保护参数。选择左侧字段可查看用途。')
        self.description.configure(text=context)
        self._schedule_resize()
