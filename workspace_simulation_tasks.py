"""Session task list owned by the desktop workspace, independent of its visible unit."""
from dataclasses import dataclass
from pathlib import Path
import os
import weakref
import tkinter as tk
from tkinter import ttk

from engineering_acceptance import input_fingerprint


@dataclass
class UnitTask:
    unit: str
    token: object
    name: str
    tab: str
    title: str
    version: str
    design_version: str
    cancel: object
    progress: object
    action: str
    owner: object
    reserved: frozenset
    state: str = '运行中'
    detail: str = ''
    path: str = ''
    file_version: tuple | None = None

    @property
    def active(self):
        return self.state in ('运行中', '正在取消')


class WorkspaceTasks:
    def __init__(self, workspace):
        self.workspace = workspace
        self.entries = {}
        self.counter = 0
        self.window = self.timer = None
        self.caption = tk.StringVar(workspace.root, '')

    def start(self, app, tab, title, config, cancel, progress, action='run', destination=None):
        unit, token = app._task_unit
        files = frozenset()
        if destination and action in ('export','compare'):
            output = Path(destination).resolve()
            files = frozenset(output.with_suffix(ext) for ext in ('.docx','.xlsx','.zip')) if action == 'compare' else frozenset((output,))
            if any(files & item.reserved for item in self.entries.values() if item.active):
                raise ValueError('另一项后台任务正在写入同名文件，请选择其他文件名。')
        entry = UnitTask(unit, token, app.power_supply_name or unit, tab, title,
                         input_fingerprint(config), input_fingerprint(app._config_dict()), cancel, progress, action,
                         weakref.ref(app), files)
        self.counter += 1
        self.entries[str(self.counter)] = entry
        self._changed()
        return entry

    def finish(self, entry, state, detail, path=None):
        entry.state, entry.detail, entry.path = state, detail, str(path or '')
        entry.file_version = self._file_version(path)
        entry.cancel = entry.progress = None
        # Bound finished entries, while keeping every executing task reachable.
        completed = [key for key, item in self.entries.items() if not item.active]
        for key in completed[:-40]:
            del self.entries[key]
        self._changed()
        self.workspace.root.after_idle(self.workspace._collect_simulation_editors)

    @staticmethod
    def _file_version(path):
        if path:
            try:
                item = Path(path)
                stat = item.stat()
                return (stat.st_size, stat.st_mtime_ns) if item.is_file() else ('directory',)
            except OSError:
                pass
        return None

    def remember_evidence(self, task, reference, envelope):
        """Publish only to the unit that launched this run and still has the same design."""
        w = self.workspace
        if w._unit_tokens.get(task.unit) is not task.token or envelope['input_fingerprint'] != task.version:
            return False
        editor = w._editors.get(task.unit)
        if not editor or editor['app'] is not task.owner():
            return False
        app = editor['app']
        from system_workspace import unit_by_id
        saved = unit_by_id(w.project, task.unit)['spec']
        current = app._config_dict() if w.calculator is app else saved
        if input_fingerprint(current) != task.design_version:
            return False
        app._acceptance_evidence_reference = dict(reference)
        app._acceptance_evidence_cache = None
        if w.calculator is not app:
            saved['__acceptance_evidence'] = dict(reference)
            editor['spec']['__acceptance_evidence'] = dict(reference)
            if isinstance(editor.get('applied_config'), dict):
                editor['applied_config']['__acceptance_evidence'] = dict(reference)
            w._refresh_save_state()
        elif getattr(app, 'acceptance_panel', None) and app.acceptance_panel.winfo_ismapped():
            app.acceptance_panel.refresh()
        return True

    def _changed(self):
        active = [item for item in self.entries.values() if item.active]
        latest = next(reversed(self.entries.values()))
        label = (active[0].name+' · 仿真中') if len(active)==1 else (
            f'{len(active)} 项仿真中' if active else '仿真任务 · '+latest.state)
        self.caption.set(label if len(label) <= 24 else active[0].name[:16]+'… · 仿真中')
        self.workspace._tasks_button.grid()
        if self.window:
            self.refresh()

    def stop(self, entry):
        if entry and entry.state == '运行中':
            entry.state = '正在取消'
            entry.cancel()
            self._changed()

    def show(self):
        if self.window:
            self.window.deiconify()
            self.window.lift()
            self.refresh_detail()
            return
        win = self.window = tk.Toplevel(self.workspace.root)
        win.title('后台仿真任务')
        win.geometry('780x350')
        win.protocol('WM_DELETE_WINDOW', self.hide)
        host = ttk.Frame(win, padding=10)
        host.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(host, columns=('name','task','version','state'), show='headings', selectmode='browse')
        for key, label, width in (('name','电源单元',160),('task','仿真项目',165),('version','运行参数版本',110),('state','状态',100)):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=55)
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', lambda _: self.refresh_detail())
        win.bind('<FocusIn>', lambda event: self.refresh_detail() if event.widget is win else None, add='+')
        self.detail = ttk.Label(host, wraplength=730, justify='left')
        self.detail.pack(fill='x', pady=7)
        controls = ttk.Frame(host)
        controls.pack(fill='x')
        self.open_button = ttk.Button(controls, text='打开结果', command=self.open_result)
        self.retry_button = ttk.Button(controls, text='按当前参数重跑…', command=self.navigate)
        self.cancel_button = ttk.Button(controls, text='取消所选任务', command=lambda: self.stop(self.selected()))
        for button in (self.open_button, self.retry_button, self.cancel_button):
            button.pack(side='left', padx=(0, 6))
        self.refresh()
        self.tick()

    def hide(self):
        if self.timer is not None:
            self.workspace.root.after_cancel(self.timer)
            self.timer = None
        if self.window:
            self.window.destroy()
            self.window = None

    def selected(self):
        return next((self.entries.get(key) for key in self.tree.selection()), None)

    def refresh(self):
        for key in self.tree.get_children():
            if key not in self.entries:
                self.tree.delete(key)
        for key, item in self.entries.items():
            values = (item.unit+' · '+item.name, item.title, item.version[:10], item.state)
            if self.tree.exists(key):
                self.tree.item(key, values=values)
            else:
                self.tree.insert('', 0, iid=key, values=values)
        if not self.tree.selection() and self.entries:
            self.tree.selection_set(next(reversed(self.entries)))
        self.refresh_detail()

    def tick(self):
        self.timer = None
        if self.window:
            self.refresh_detail(progress_only=True)
            self.timer = self.workspace.root.after(700, self.tick)

    def refresh_detail(self, *, progress_only=False):
        item = self.selected()
        if not item:
            return
        w = self.workspace
        current = w._unit_tokens.get(item.unit) is item.token
        mark = (id(item), current, id(w.calculator), item.state)
        if progress_only and mark == getattr(self, '_detail_mark', None):
            if item.active:
                self.detail.configure(text=self._version_text+'\n'+item.progress())
            return
        self._detail_mark = mark
        state = '原工程或原单元已关闭'
        if current:
            try:
                editor = w._editors.get(item.unit)
                if editor and w.calculator is editor['app']:
                    config = editor['app']._config_dict()
                else:
                    from system_workspace import unit_by_id
                    config = unit_by_id(w.project, item.unit)['spec']
                state = '当前参数与运行版本一致' if input_fingerprint(config) == item.design_version else '当前参数已变 · 结果属于运行时版本'
            except (KeyError, ValueError, tk.TclError):
                state = '当前输入待核对'
        available = item.file_version is not None and self._file_version(item.path) == item.file_version
        if item.path and not available:
            state += ' · 结果文件已移动或被覆盖'
        self._version_text = state
        self.detail.configure(text=state+'\n'+(item.progress() if item.active else item.detail or item.path))
        original = w._editors.get(item.unit, {}).get('app') is item.owner()
        self.retry_button.configure(state='normal' if current and (not item.active or original) else 'disabled',
                                    text='查看运行进度' if item.active else '按当前参数重跑…')
        self.cancel_button.configure(state='normal' if item.state=='运行中' else 'disabled')
        self.open_button.configure(state='normal' if available else 'disabled')

    def open_result(self):
        item = self.selected()
        if item and item.file_version is not None and self._file_version(item.path) == item.file_version:
            try:
                os.startfile(str(Path(item.path).resolve()))
            except OSError as error:
                self.detail.configure(text='打开结果失败 · '+str(error))

    def navigate(self):
        item, w = self.selected(), self.workspace
        if not item or w._unit_tokens.get(item.unit) is not item.token:
            return
        editor = w._editors.get(item.unit)
        if w.calculator is not None and (not editor or w.calculator is not editor['app']):
            if not w.back_to_architecture():
                return
        app = w.calculator or w.open_unit(item.unit)
        if app is None:
            return
        self.hide()
        app._open_simulation_center(item.tab)
        center = app._simulation_center
        panel = center._ensure(item.tab)
        if item.active or panel is None:
            return
        if item.tab == 'circuit' and not panel.busy():
            panel.rerun(item.action)
        elif item.tab != 'circuit' and panel.job is None:
            if item.action == 'prepare':
                panel.start(prepare=True)
            else:
                panel.start()
