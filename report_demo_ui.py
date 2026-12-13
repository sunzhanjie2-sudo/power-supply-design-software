"""Optional two-window view of real desktop report activity."""
from collections import deque
from pathlib import Path
from threading import Lock
import os
import sys
import time
import tkinter as tk
from tkinter import font as tkfont, messagebox
import webbrowser


BG, SURFACE, GRID = '#091525', '#101f33', '#253950'
INK, MUTED, ACCENT = '#f0f6ff', '#a4b8cf', '#59e5d2'
PHASES = dict(prepare='输入检查', field='电磁场解', calculation='设计计算',
              spice='电路仿真', report='生成报告')
PLANS = dict(design=('calculation', 'report'), system=('calculation', 'report'),
             field=('field', 'report'),
             circuit=('calculation', 'spice', 'report'),
             joint=('prepare', 'field', 'calculation', 'spice', 'report'))
STATES = dict(pending=('待运行', MUTED), running=('运行中', ACCENT), complete=('已完成', '#7be6a8'),
              partial=('部分完成', '#ffc477'), failed=('失败', '#ff999d'),
              cancelled=('已取消', '#ffc477'), skipped=('未执行', MUTED))


class ReportRun:
    """The worker only sends bounded data to this queue. Tk owns its reader."""
    def __init__(self, plan, title, cancel):
        from solver_presentation import SolverPresentation
        self.presentation = SolverPresentation()
        self.plan, self.title, self.cancel = plan, title, cancel
        self.started = time.monotonic()
        self.events = deque(maxlen=180)
        self.lock = Lock()
        self.finished = False

    def post(self, stage, message, *, state='running', count=None, trace=None, metrics=None, files=()):
        with self.lock:
            if self.finished or (stage is not None and stage not in self.plan):
                return
            seconds = time.monotonic() - self.started
            self.events.append((seconds, stage, str(message), state, count, trace, metrics, files))
            self.finished = stage is None

    def finish(self, state, message, *files):
        self.post(None, message, state=state, files=tuple(path for path in files if path))

    def drain(self):
        with self.lock:
            events = tuple(self.events)
            self.events.clear()
        return events


def _bounds(window):
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                        ('work', wintypes.RECT), ('flags', wintypes.DWORD)]

        user = ctypes.windll.user32
        user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user.MonitorFromWindow.restype = wintypes.HMONITOR
        user.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
        info = MonitorInfo(ctypes.sizeof(MonitorInfo))
        if user.GetMonitorInfoW(user.MonitorFromWindow(window.winfo_id(), 2), ctypes.byref(info)):
            area = info.work
            return area.left, area.top, area.right-area.left, area.bottom-area.top
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()-42


def _place(window, x, y, width, height):
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes
        user = ctypes.windll.user32
        user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user.GetAncestor.restype = wintypes.HWND
        user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT]
        frame = user.GetAncestor(window.winfo_id(), 2)
        if frame and user.SetWindowPos(frame, None, x, y, width, height, 0x0014):
            return
    window.geometry(f'{width}x{height}{x:+d}{y:+d}')


def _font(parent, size, bold=False):
    window = parent.winfo_toplevel()
    fonts = window.report_fonts
    key = size, bold
    if key not in fonts:
        fonts[key] = tkfont.Font(root=parent, family='Microsoft YaHei UI', size=-round(size*window.report_scale),
                                 weight='bold' if bold else 'normal')
    return fonts[key]


def _label(parent, text='', *, size=14, bold=False, color=INK, **options):
    return tk.Label(parent, text=text, font=_font(parent, size, bold), fg=color,
                    bg=parent.cget('bg'), anchor='w', justify='left', **options)


class ReportDemoWindow:
    def __init__(self, root):
        self.root = root
        self.preference = tk.BooleanVar(root, value=False)
        self.preference.trace_add('write', self._toggle)
        self.window = self.tick_job = self.position_job = None
        self.current = None
        self.original = None
        self.hidden_origins = []

    def _toggle(self, *_args):
        if not self.preference.get():
            self.close()

    def start(self, kind, title, origin, cancel):
        if self.current is not None:
            self.current.presentation.detach()
        run = ReportRun(PLANS[kind], title, cancel)
        if self.window is None:
            self.original = (self.root.state(), self.root.geometry(), self.root.minsize(),
                             self.root.tk.getboolean(self.root.attributes('-fullscreen')))
            self.build()
        if origin is not None and origin is not self.root and origin.winfo_viewable():
            origin.withdraw()
            if origin not in self.hidden_origins:
                self.hidden_origins.append(origin)
        self.current = run
        self.pending = deque(maxlen=300)
        self.animation = self.native_pid = self.photo = self.image_source = None
        self.preview_until = 0.
        self.native_mode = False
        self.state = {phase: 'pending' for phase in run.plan}
        self.waveforms = {}
        self.selected_trace = None
        self.frozen_seconds = None
        self.line_count = 0
        self.paths = ()
        self.header.configure(text=title)
        self.active.configure(text='正在准备本次任务', fg=ACCENT)
        self.metrics.configure(text='')
        self.message.configure(text='正在读取本次报告的输入。')
        self.count.configure(text='')
        self.open_button.configure(state='disabled')
        self.stop_button.configure(state='normal' if cancel else 'disabled')
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.configure(state='disabled')
        if kind == 'system':
            self.chart.pack_forget()
            self.log.pack_configure(fill='both', expand=True)
        else:
            self.chart.pack(fill='both', expand=True, padx=16, before=self.log)
            self.log.pack_configure(fill='x', expand=False)
        for child in self.stages.winfo_children():
            child.destroy()
        for index in range(len(PHASES)):
            self.stages.grid_columnconfigure(index, weight=0, uniform='')
        self.cards = {}
        for index, phase in enumerate(run.plan):
            self.stages.grid_columnconfigure(index, weight=1, uniform='phase')
            card = tk.Frame(self.stages, bg=SURFACE, padx=5, pady=7)
            card.grid(row=0, column=index, padx=2, sticky='nsew')
            name = _label(card, PHASES[phase], size=13, bold=True, padx=2)
            name.pack(fill='x')
            state = _label(card, '待运行', size=11, color=MUTED, padx=2)
            state.pack(fill='x')
            self.cards[phase] = (name, state)
            for control in (card, name, state):
                control.bind('<Button-1>', lambda _event, step=phase: self.select_trace(step))
        self.draw_trace()
        self.arrange()
        if self.tick_job is None:
            self.tick()
        return run

    def build(self):
        win = self.window = tk.Toplevel(self.root, bg=BG)
        win.report_fonts = {}
        self.scale = win.report_scale = 1.
        win.title('开关电源设计 · 报告演示')
        win.minsize(320, 465)
        win.protocol('WM_DELETE_WINDOW', self.close)
        win.bind('<Destroy>', self._destroyed, add='+')
        top = tk.Frame(win, bg=BG, padx=16, pady=9)
        top.pack(fill='x')
        _label(top, '报告演示', size=24, bold=True).pack(side='left')
        self.timer = _label(top, '00:00', size=18, bold=True, color=ACCENT)
        self.timer.pack(side='right')
        self.header = _label(win, color=MUTED, size=14, padx=16, pady=3)
        self.header.pack(fill='x')
        self.stages = tk.Frame(win, bg=BG)
        self.stages.pack(fill='x', padx=14, pady=(7, 10))

        activity = tk.Frame(win, bg=SURFACE, padx=12, pady=8)
        activity.pack(fill='x', padx=16, pady=(0, 9))
        self.active = _label(activity, size=17, bold=True, color=ACCENT)
        self.active.pack(fill='x')
        self.message = _label(activity, size=14, pady=2)
        self.message.pack(fill='x')
        self.count = _label(activity, size=11, color=MUTED)
        self.count.pack(fill='x')
        self.bar = tk.Canvas(activity, height=4, background=GRID, highlightthickness=0)
        self.bar.pack(fill='x', pady=(3, 0))

        self.chart = chart = tk.Frame(win, bg=SURFACE, padx=10, pady=4)
        chart.pack(fill='both', expand=True, padx=16)
        self.metrics = _label(chart, size=12, color=ACCENT, pady=3)
        self.metrics.pack(fill='x')
        self.plot = tk.Canvas(chart, height=155, background=SURFACE, highlightthickness=0)
        self.plot.pack(fill='both', expand=True)
        self.plot.bind('<Configure>', lambda _event: self.draw_trace())

        self.log = tk.Text(win, height=6, font=_font(win, 13), background=BG, fg=INK, insertbackground=INK,
                           borderwidth=0, highlightthickness=0, padx=5, pady=3, wrap='word', state='disabled')
        self.log.tag_configure('time', foreground='#85a5c9')
        self.log.pack(fill='x', padx=16, pady=6)
        actions = tk.Frame(win, bg=BG, padx=16, pady=7)
        actions.pack(fill='x')
        self.stop_button = self.button(actions, '取消任务', self.cancel)
        self.stop_button.pack(side='left')
        self.button(actions, '并排窗口', self.arrange).pack(side='left', padx=5)
        self.open_button = self.button(actions, '打开报告', self.open_report, primary=True)
        self.open_button.pack(side='right')
        win.bind('<Configure>', self.wrap, add='+')

    @staticmethod
    def button(parent, text, command, primary=False):
        return tk.Button(parent, text=text, command=command, font=_font(parent, 12, primary), relief='flat',
                         bg=ACCENT if primary else SURFACE, fg=BG if primary else INK, cursor='hand2',
                         activebackground='#98f3e5' if primary else GRID, activeforeground=BG if primary else INK,
                         disabledforeground='#496782', padx=9, pady=4, borderwidth=0)

    def wrap(self, event):
        if event.widget is self.window:
            scale = min(1.65, max(.86, round(min(event.width / 570, event.height / 600), 1)))
            if scale != self.scale:
                self.scale = self.window.report_scale = scale
                for (size, _), font in self.window.report_fonts.items():
                    font.configure(size=-round(size*scale))
            height = 3 if event.height < 520 else 6
            if int(self.log.cget('height')) != height:
                self.log.configure(height=height)
            self.header.configure(wraplength=max(190, event.width-32))
            for label in (self.active, self.message, self.count, self.metrics):
                label.configure(wraplength=max(190, event.width-56))

    def arrange(self):
        if self.window is None or self.position_job is not None:
            return
        area = _bounds(self.root)
        if area[2] >= 950 and area[3] >= 480:
            self.root.attributes('-fullscreen', False)
            self.root.state('normal')
        self.window.state('normal')
        self.position_job = self.window.after_idle(lambda: self.position(area))

    def position(self, area):
        self.position_job = None
        start_x, top, width, height = area
        gap = 10
        if width < 950 or height < 480:
            self.left_rect = self.right_rect = (start_x+gap, top+gap, width-2*gap, height-2*gap)
            self.window.minsize(min(320, width-2*gap), min(465, height-2*gap-32))
            _place(self.window, start_x+gap, top+gap, width-2*gap, height-2*gap)
            self.window.lift()
            return
        self.window.minsize(320, 445)
        right = max(350, round(width * .49))
        left = width - right - 3*gap
        _, _, minimum, _ = self.original
        self.root.minsize(min(minimum[0], left-24), min(minimum[1], height-55))
        self.left_rect = (start_x+gap, top+gap, left, height-2*gap)
        self.right_rect = (start_x+left+2*gap, top+gap, right, height-2*gap)
        _place(self.root, *self.left_rect)
        _place(self.window, *(self.left_rect if self.native_mode else self.right_rect))
        self.native_pid = None
        self.window.lift()

    def select_trace(self, stage):
        if stage in self.waveforms:
            self.selected_trace = self.waveforms[stage]
            self.draw_trace()

    def draw_trace(self):
        self.plot.delete('all')
        width, height = self.plot.winfo_width(), self.plot.winfo_height()
        if width < 100 or height < 65:
            return
        if self.animation:
            items, start = self.animation
            fraction = max(0., (time.monotonic() - start) / .30)
            i = min(int(fraction), len(items)-1)
            name, value = items[i]
            self.plot.create_text(12, 10, text=f'设计计算   {i+1:02d} / {len(items):02d}', anchor='nw',
                                  fill=ACCENT, font=_font(self.plot, 12, True))
            self.plot.create_text(width/2, height*.38, text=name, fill=MUTED, font=_font(self.plot, 16))
            self.plot.create_text(width/2, height*.65, text=value, fill=INK, font=_font(self.plot, 30, True))
            self.plot.create_rectangle(0, height-4, width*min(fraction/len(items), 1.), height,
                                       fill=ACCENT, outline='')
            return
        trace = self.selected_trace
        if trace is None:
            self.plot.create_text(width/2, height/2, text='等待本次任务的波形', fill=MUTED, font=_font(self.plot, 14))
            return
        if trace.get('image'):
            from PIL import Image, ImageOps, ImageTk
            try:
                if self.image_source is None or self.image_source[0] != trace['image']:
                    with Image.open(trace['image']) as source:
                        self.image_source = (trace['image'], source.convert('RGB'))
                image = ImageOps.contain(self.image_source[1], (width-8, height-26))
                self.photo = ImageTk.PhotoImage(image, master=self.window)
                self.plot.create_image(width/2, (height+20)/2, image=self.photo)
                self.plot.create_text(6, 4, text=trace['title'], anchor='nw', fill=INK, font=_font(self.plot, 12, True))
            except (OSError, ValueError):
                self.plot.create_text(width/2, height/2, text='场图详见本次电磁报告', fill=MUTED)
            return
        points = trace['points']
        left, top, right, bottom = round(48*self.scale), round(33*self.scale), width-16, height-round(24*self.scale)
        low, high = min(y for _, y in points), max(y for _, y in points)
        span = max(high-low, abs(high)*1e-6, 1e-9)
        low, high = low-.09*span, high+.09*span
        t0, t1 = points[0][0], points[-1][0]
        self.plot.create_text(5, 4, text=trace['title'], anchor='nw', width=width-12,
                              fill=INK, font=_font(self.plot, 12, True))
        for fraction in (0., .5, 1.):
            y = top + (bottom-top)*fraction
            value = high-(high-low)*fraction
            self.plot.create_line(left, y, right, y, fill=GRID)
            self.plot.create_text(left-5, y, anchor='e', text=f'{value:.3g}', fill=MUTED, font=_font(self.plot, 10))
        for fraction in (0., .25, .5, .75, 1.):
            x = left+(right-left)*fraction
            self.plot.create_line(x, top, x, bottom, fill=GRID)
        self.plot.create_text(left-8, top-12, anchor='e', text=trace['y_unit'], fill=MUTED, font=_font(self.plot, 10))
        self.plot.create_text(left, bottom+12, text=f'{t0:.3g}', fill=MUTED, font=_font(self.plot, 10))
        self.plot.create_text(right, bottom+12, anchor='e', text=f"{t1:.3g} {trace['x_unit']}", fill=MUTED, font=_font(self.plot, 10))
        mapped = [(left+(right-left)*(t-t0)/(t1-t0), bottom-(bottom-top)*(y-low)/(high-low)) for t, y in points]
        coords = [v for point in mapped for v in point]
        self.plot.create_line(*coords, fill='#22566a', width=5)
        self.plot.create_line(*coords, fill=ACCENT, width=2)

    def tick(self):
        self.tick_job = None
        if self.window is None or self.current is None:
            return
        self.pending.extend(self.current.drain())
        if self.animation:
            if time.monotonic()-self.animation[1] >= len(self.animation[0])*.30 or any(
                    event[3] in ('failed', 'cancelled') for event in self.pending):
                self.animation = None
            self.draw_trace()
        while self.pending and self.animation is None and time.monotonic() >= self.preview_until:
            self.apply(self.pending.popleft())
        self.sync_native()
        elapsed = self.frozen_seconds if self.frozen_seconds is not None else time.monotonic()-self.current.started
        self.timer.configure(text=f'{int(elapsed)//60:02d}:{int(elapsed)%60:02d}')
        self.bar.delete('pulse')
        width = self.bar.winfo_width()
        width_done = width*sum(state == 'complete' for state in self.state.values())/len(self.state)
        if width_done:
            self.bar.create_rectangle(0, 0, width_done, 4, outline='', fill='#346d68', tags='pulse')
        if self.frozen_seconds is None:
            position = (elapsed % 1.5)/1.5 * (width+42)
            self.bar.create_rectangle(max(0, position-42), 0, position, 4, outline='', fill=ACCENT, tags='pulse')
            self.tick_job = self.window.after(66, self.tick)

    def sync_native(self):
        from solver_presentation import place_native
        current = self.current.presentation.current
        if not hasattr(self, 'right_rect'):
            return
        if current and current[0].poll() is None:
            if self.native_pid != current[0].pid and place_native(current[0].pid, self.right_rect):
                self.native_mode = True
                self.native_pid = current[0].pid
                if self.left_rect != self.right_rect:
                    _place(self.window, *self.left_rect)
                self.window.title('报告演示 · ' + current[1])
        elif self.native_mode:
            self.native_mode, self.native_pid = False, None
            self.window.title('开关电源设计 · 报告演示')
            _place(self.window, *self.right_rect)
            self.window.lift()

    def apply(self, event):
        seconds, stage, message, state, count, trace, metrics, files = event
        state_label, color = STATES[state]
        if stage is None:
            self.frozen_seconds = seconds
            self.paths = files
            self.open_button.configure(state='normal' if any(Path(p).is_file() for p in files) else 'disabled')
            self.stop_button.configure(state='disabled')
            self.active.configure(text=('报告已生成' if state == 'complete' else state_label), fg=color)
            for phase, current in self.state.items():
                if current in ('pending', 'running'):
                    self.set_stage(phase, 'skipped' if current == 'pending' else state)
        else:
            self.set_stage(stage, state)
            self.active.configure(text=f'{PHASES[stage]} · {state_label}', fg=color)
        if trace:
            self.waveforms[stage] = trace
            self.select_trace(stage)
            if stage == 'field' and trace.get('image'):
                self.preview_until = time.monotonic()+1.3
        if metrics:
            self.metrics.configure(text='    '.join(f'{name} {value}' for name, value in metrics[:3]))
            if stage == 'calculation' and state in ('complete','partial') and len(metrics) >= 3:
                self.animation = (metrics, time.monotonic())
                self.draw_trace()
        self.message.configure(text=message.splitlines()[0][:260] if message else '')
        self.count.configure(text=(f'{count[0]} / {count[1]} 项' if count and count[1] else '')
                             if stage else '   '.join(Path(path).name for path in files))
        self.log.configure(state='normal')
        self.log.insert('end', f'{int(seconds)//60:02d}:{seconds%60:04.1f}  ', 'time')
        self.log.insert('end', str(message).replace('\n', ' · ')[:350] + '\n')
        self.line_count += 1
        if self.line_count > 80:
            self.log.delete('1.0', '2.0')
        self.log.see('end')
        self.log.configure(state='disabled')

    def set_stage(self, stage, state):
        self.state[stage] = state
        label, color = STATES[state]
        self.cards[stage][1].configure(text=label, fg=color)
        self.cards[stage][0].configure(fg=color if state != 'pending' else INK)

    def open_report(self):
        for item in self.paths:
            path = Path(item)
            if path.is_file():
                try:
                    if hasattr(os, 'startfile'):
                        os.startfile(str(path))
                    else:
                        webbrowser.open(path.resolve().as_uri())
                except OSError as error:
                    messagebox.showerror('打开报告', str(error), parent=self.window)
                return

    def cancel(self):
        run = self.current
        if run and run.cancel and not run.finished:
            run.cancel()
            self.stop_button.configure(state='disabled')
            self.active.configure(text='正在取消', fg=STATES['cancelled'][1])

    def close(self):
        window = self.window
        if window is None:
            return
        if self.current:
            self.current.presentation.detach()
        for job in (self.tick_job, self.position_job):
            if job is not None:
                window.after_cancel(job)
        self.tick_job = self.position_job = self.window = self.current = None
        window.destroy()
        for origin in self.hidden_origins:
            if origin.winfo_exists() and origin.state() == 'withdrawn':
                origin.deiconify()
        self.hidden_origins.clear()
        if self.original is not None:
            state, geometry, minimum, fullscreen = self.original
            self.original = None
            self.root.minsize(*minimum)
            self.root.geometry(geometry)
            self.root.state(state)
            self.root.attributes('-fullscreen', fullscreen)

    def _destroyed(self, event):
        if event.widget is self.window:
            if self.current:
                self.current.presentation.detach()
            self.window = self.current = self.original = None
            self.hidden_origins.clear()
            self.tick_job = self.position_job = None


def _demo(root):
    root = root.winfo_toplevel()
    if not hasattr(root, '_report_demo_window'):
        root._report_demo_window = ReportDemoWindow(root)
    return root._report_demo_window


def add_demo_option(menu, root):
    menu.add_checkbutton(label='报告演示模式 · 双窗口', variable=_demo(root).preference)


def demo_enabled(root):
    return _demo(root).preference.get()


def begin_demo(root, kind, title, *, origin=None, cancel=None):
    demo = _demo(root)
    if demo.preference.get():
        return demo.start(kind, title, origin, cancel)
    return None


def populate_unit_report_menu(menu, app):
    menu.add_command(label='设计报告 · Word / Excel / HTML / Markdown', command=app._export_report_ui)
    menu.add_command(label='电路仿真与设计对比…', command=lambda: app._export_spice_ui(comparison=True))
    menu.add_command(label='电磁与电路联合报告…', command=app._export_joint_ui)
    menu.add_separator()
    add_demo_option(menu, app.root)
