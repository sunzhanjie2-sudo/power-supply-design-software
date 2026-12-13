"""Task-owned native solver windows for the optional Windows recording view."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
import os
import re
import shutil
import subprocess
import time


_session = ContextVar('report_native_solvers', default=None)


def current_presentation():
    session = _session.get()
    return session if session is not None and session.enabled else None


def with_presentation(demo, operation, *args, **kwargs):
    token = _session.set(demo.presentation if demo else None)
    try:
        return operation(*args, **kwargs)
    finally:
        _session.reset(token)


class SolverPresentation:
    """Workers register the process they launched. Only the Tk thread arranges its window."""
    def __init__(self):
        self._lock = Lock()
        self._enabled = True
        self._current = None

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    @property
    def current(self):
        with self._lock:
            return self._current

    @contextmanager
    def showing(self, process, name):
        with self._lock:
            if self._enabled:
                self._current = (process, name)
        try:
            yield
        finally:
            with self._lock:
                if self._current and self._current[0] is process:
                    self._current = None

    def detach(self):
        with self._lock:
            self._enabled = False
            current, self._current = self._current, None
        if current and current[0].poll() is None:
            place_native(current[0].pid, None)


def place_native(pid, rectangle):
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes as w
    user = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    windows = []

    @callback_type
    def collect(hwnd, _):
        owner = w.DWORD()
        user.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(w.HWND(hwnd)) and not user.GetWindow(w.HWND(hwnd), 4):
            if user.GetWindowTextLengthW(w.HWND(hwnd)):
                windows.append(hwnd)
        return True

    user.EnumWindows(collect, 0)
    if not windows:
        return False
    hwnd = w.HWND(windows[0])
    if rectangle is None:
        user.ShowWindow(hwnd, 0)
    else:
        if user.IsZoomed(hwnd) or user.IsIconic(hwnd):
            user.ShowWindow(hwnd, 9)
        user.SetWindowPos(hwnd, None, *rectangle, 0x0050)  # show without activating
    return True


def stop_owned(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=4)


def _analysis_text(folder):
    # Follow the exported circuit. A directory can also contain unused decks
    # for other experiments, whose probes and .meas do not belong to this run.
    texts, seen = [], set()
    sources = [folder/'Flyback.cir']
    while sources:
        path = sources.pop().resolve()
        if path in seen or not path.is_relative_to(folder) or not path.is_file():
            continue
        seen.add(path)
        text = path.read_text('ascii', errors='replace')
        texts.append(text)
        for quoted, plain in re.findall(r'^\s*\.inc(?:lude)?\s+(?:"([^"]+)"|([^\s;]+))', text, re.I | re.M):
            entry = path.parent / (quoted or plain)
            if entry.suffix.lower() == '.inc':
                sources.append(entry)
    return '\n'.join(texts)


def prepare_spice_view(folder):
    """Add a default plot only when the exported circuit has none."""
    text = _analysis_text(folder)
    measures = set(re.findall(r'^\s*\.meas(?:ure)?\s+(?:tran|ac|dc)\s+([\w.]+)', text, re.I | re.M))
    path = folder/'Flyback.plt'
    if not path.exists():
        probes = [s for line in re.findall(r'^\s*\.save[ \t]+([^\r\n]+)', text, re.I | re.M)
                  for s in line.split() if re.fullmatch(r'[VI]\([\w.:,+-]+\)', s, re.I)]
        lookup = {p.lower(): p for p in probes}
        priority = ['v(out1)', 'v(out)', 'v(vout)', 'v(drain)', 'i(lp)', 'i(l1)', 'v(gate)']
        selected = [lookup[key] for key in priority if key in lookup][:2] or probes[:2]
        if selected:
            panes = []
            for index, probe in enumerate(selected):
                panes.append('   {\n      traces: 1 {'+str(524291+index)+',0,"'+probe+'"}\n'
                             "      X: (' ',0,0,0,0)\n      Y[0]: (' ',0,0,0,0)\n"
                             "      Y[1]: (' ',0,0,0,0)\n      Log: 0 0 0\n   }")
            path.write_text('[Transient Analysis]\n{\n   Npanes: '+str(len(panes))+'\n'+'\n'.join(panes)+'\n}\n', encoding='ascii')
    return {name.lower() for name in measures}


class SpiceGuiCompletion:
    """The interactive process stays open after solving and appends .meas after elapsed time."""
    def __init__(self, folder, measures):
        self.log = folder/'Flyback.log'
        self.raw = folder/'Flyback.raw'
        self.measures = measures
        self.original = self.signature()
        self.signature_seen = None
        self.settled = 0.
        self.next_poll = 0.

    def signature(self):
        try:
            stat = self.log.stat()
            raw_size = self.raw.stat().st_size if self.raw.is_file() else 0
            return stat.st_mtime_ns, stat.st_size, raw_size
        except OSError:
            return None

    def complete(self):
        now = time.monotonic()
        if now < self.next_poll:
            return False
        self.next_poll = now + .2
        stamp = self.signature()
        if not stamp or stamp == self.original:
            return False
        if stamp != self.signature_seen:
            self.signature_seen, self.settled = stamp, now
            return False
        if now - self.settled < .4:
            return False
        from spice_runtime import read_log
        measurements, text, errors, _warnings = read_log(self.log)
        ended = 'total elapsed time:' in text.lower()
        if errors and (ended or any('fatal error' in e.lower() or 'timestep too small' in e.lower() for e in errors)):
            raise RuntimeError('LTspice · '+errors[0])
        if 'simulation aborted' in text.lower() or 'simulation halted' in text.lower():
            raise RuntimeError('LTspice 已中止本次求解。')
        if not ended or not stamp[2]:
            return False
        names = set(measurements)
        names.update(s.lower() for s in re.findall(r'^\s*([\w.]+)\s*:', text, re.M))
        names.update(s.lower() for s in re.findall(r'(?im)^\s*measurement\s*[: ]\s*["\']?([\w.]+)', text))
        return self.measures <= names


def write_field_view(source, destination):
    """Keep actual coil elements and the back half of the core for the camera."""
    import meshio
    import numpy as np
    grid = meshio.read(source)
    cells = grid.get_cells_type('tetra')
    tags = grid.get_cell_data('gmsh:physical', 'tetra')
    core = tags == grid.field_data['Core'][0]
    winding_ids = [v[0] for name, v in grid.field_data.items() if name.startswith('Section_')]
    if not core.any() or not winding_ids:
        raise ValueError('网格缺少磁芯或绕组区域')
    # Preserve every copper tetrahedron. The display copy uses a rigid camera
    # rotation so that the two windings have visible axial depth when it opens.
    core_z = grid.points[cells[core], 2]
    cut = (core_z.min() + core_z.max()) / 2
    keep = np.isin(tags, winding_ids)
    keep[core] = core_z.mean(axis=1) <= cut
    nodes, indices = np.unique(cells[keep], return_inverse=True)
    kept_tags = tags[keep]
    groups = {name: value for name, value in grid.field_data.items()
              if name == 'Core' or name.startswith('Section_')}
    yaw, pitch = np.deg2rad((28., -57.))
    cy, sy = np.cos(yaw), np.sin(yaw)
    cp, sp = np.cos(pitch), np.sin(pitch)
    camera = np.array([[cy, -sy, 0.], [cp*sy, cp*cy, -sp], [sp*sy, sp*cy, cp]])
    view = meshio.Mesh(grid.points[nodes] @ camera.T, [('tetra', indices.reshape(-1, 4))], field_data=groups,
                       cell_data={'gmsh:physical': [kept_tags], 'gmsh:geometrical': [kept_tags]})
    meshio.write(destination, view, file_format='gmsh22', binary=False)


class FieldViewer:
    """Observe one live field job. The native viewer works in a separate directory."""
    def __init__(self, presentation, elmer_home, temporary, progress):
        self.presentation = presentation
        self.home, self.temporary = Path(elmer_home), Path(temporary)
        self.progress = progress or (lambda _message: None)
        self.run = self.process = self.registration = None
        self.attempted = False
        self.next_log = 0.
        self.last_line = ''

    def event(self, data, job):
        if data['stage'] == 'start' and data.get('output'):
            candidate = Path(data['output']).resolve()
            if candidate.parent == job:
                self.run = candidate
        if self.run and not self.attempted and (self.run/'mesh'/'mesh.header').is_file() and (self.run/'transformer.msh').is_file():
            self.attempted = True
            exe = self.home/'bin'/'ElmerGUI.exe'
            if not exe.is_file():
                self.progress('当前 Elmer 安装只有求解器。正在显示本次 ElmerSolver 的输出。')
                return
            try:
                from transformer_field_runtime.runtime import environment
                directory = self.temporary/'field-view'
                directory.mkdir()
                source, target = self.run/'transformer.msh', directory/'transformer.msh'
                try:
                    write_field_view(source, target)
                    label = '磁芯半剖与绕组网格'
                except (KeyError, ValueError, OSError, RuntimeError, ImportError):
                    shutil.copyfile(source, target)
                    label = '完整求解网格'
                self.process = subprocess.Popen([str(exe), '-i', 'transformer.msh'], cwd=directory,
                    env=environment(self.home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.registration = self.presentation.showing(self.process, 'ElmerGUI · '+label)
                self.registration.__enter__()
                self.progress('ElmerGUI 显示本次'+label+'。ElmerSolver 在完整空气域和磁芯上按绕组激励求解。')
            except OSError as error:
                self.progress(f'ElmerGUI 未打开，继续显示 ElmerSolver 输出。{error}')

    def poll(self):
        now = time.monotonic()
        if not self.run or now < self.next_log:
            return
        self.next_log = now + .9
        if self.process and self.process.poll() is not None:
            self.progress('ElmerGUI 已关闭，继续显示本次 ElmerSolver 输出。')
            self.close()
        try:
            files = [p for p in self.run.glob('*.log') if p.with_suffix('.sif').is_file()]
            if files:
                log = max(files, key=lambda p: p.stat().st_mtime_ns)
                with log.open('rb') as stream:
                    stream.seek(max(0, log.stat().st_size-3072))
                    lines = stream.read().decode('utf8', errors='replace').strip().splitlines()
                if lines:
                    line = log.stem+' · '+lines[-1].strip()[:130]
                    if line != self.last_line:
                        self.last_line = line
                        self.progress('ElmerSolver · '+line)
        except OSError:
            pass  # A log can be between creation and its first flush.

    def close(self):
        try:
            stop_owned(self.process)
        finally:
            if self.registration:
                self.registration.__exit__(None, None, None)
            self.process = self.registration = None
