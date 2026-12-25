"""Switching Power Supply Design & Loop Analyzer (Tkinter GUI) — V0.0.0

A clean, step-by-step design flow for Buck / Boost / Buck-Boost / Flyback /
QR-Flyback (quasi-resonant, BCM) / Active-Clamp Forward converters. The flow
follows the design procedure of the reference book in 参考资料/:

    R. W. Erickson, D. Maksimović, "Fundamentals of Power Electronics",
    3rd ed.

  ① Topology schematic        component designators and parameter mapping
  ② Power stage & waveforms   (book ch. 2/3)  currents, ripple, MOS switching
  ③ Device stress             (book ch. 4)    MOSFET/diode V·I stress + losses
  ④ Magnetics                 (book ch. 10-12) core, turns, gap, saturation,
                                                thermal (ΔT)
  ⑤ Loop design               (book ch. 8/9)  Bode, PM/GM, K-factor auto-tune
  ⑥ Efficiency & optimisation (book ch. 3)    loss breakdown, η-load, sweep

Every design must be checked against (all are surfaced in the GUI):

  - capacitor ripple current: separate capacitor page; RMS + ESR loss and a
    capacitor ripple-current rating recommendation are reported;
  - semiconductor stress:      i_sw(t) / i_d(t) are always plotted; stress
    tables + loss breakdown + derating advice;
  - magnetics saturation:      B(t) vs. the saturation flux Bsat, margin in %;
  - magnetics thermal:         transformer ΔT = P_loss * Ri-a (user input);
                              standalone inductors retain convection;
  - control loop:              phase/gain margin, crossover, RHP-zero and DCM
    model caveats.
  - QR flyback (BCM):          variable f_sw = 1/(T_on+T_demag+T_ring) vs the
    f_max limit; valley delay T_ring = pi*sqrt(Lm*Coss).

All computation lives in the sibling modules; this file only glues them to
the GUI (no business logic).
"""

if __name__ == '__main__':
    from desktop_entry import main as launch_workspace
    launch_workspace()
    raise SystemExit

import sys
import os
from runtime_resources import configure_numeric_threads

# Configure this process before Matplotlib/NumPy load native numeric pools.
# Explicit user overrides are retained; no machine-wide settings are changed.
configure_numeric_threads()

# keep compatibility with the packaged exe's environment
_user_site = os.path.join(os.environ.get('APPDATA', ''), 'Python', 'Python311',
                          'site-packages')
if not getattr(sys, 'frozen', False) and os.path.isdir(_user_site):
    sys.path.insert(0, _user_site)

import matplotlib
matplotlib.use('TkAgg')
# CJK font support for chart titles (falls back gracefully on non-Windows)
matplotlib.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei',
                                          'DejaVu Sans']
matplotlib.rcParams['axes.unicode_minus'] = False

import copy
import json
import queue
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import tkinter.font as tkfont
from project_identity import AUTHOR, GITHUB_LABEL, GITHUB_URL, open_github
from help_library import add_help_menu, open_reader, open_word
from desktop_design_report import CONTROLLER_NAMES, build_markdown_report, prepare_design_report, write_design_report
import numpy as np
class _LazyControl:
    """Import the (heavy) control package on first attribute access instead
    of at module import time — start-up does not need it until the loop tab
    is used."""
    def __getattr__(self, name):
        import control
        globals()['ct'] = control          # replace the proxy outright
        return getattr(control, name)


ct = _LazyControl()

from resource_canvas import EfficientFigureCanvasTkAgg, HiddenRasterCache
from matplotlib.figure import Figure

from manual import show_manual, MANUAL_VERSION
from engineering_ui import EngineeringUI, Tooltip
from parameter_panel import ParameterPanelUI
from multi_output_results import MultiOutputResultsUI
from calculation_scheduler import (LatestCalculationWorker, calculate_efficiency_curve,
                                   calculate_report_efficiency_curve,
                                   parameter_signature, CalculationCancelled)
from winding_ui import WindingUI

# ----------------------------------------------------------------------------
# Visual theme: modern flat palette + Segoe UI / Microsoft YaHei typography
# ----------------------------------------------------------------------------
BG = '#F1F5FA'          # window background
PANEL = '#f8fafc'       # section panels
CARD = '#ffffff'        # cards / trees / entries
FG = '#10243D'          # primary text
MUTED = '#475569'       # secondary text
ACCENT = '#1764D9'      # brand blue
ACCENT_DK = '#134b9b'
ACCENT_LT = '#2d7dd2'
BORDER = '#d5dfeb'
BTN = '#ffffff'
BTN_ACTIVE = '#eff6ff'
SEL = '#dbeafe'         # selection
FAM = 'Microsoft YaHei UI'
OK = '#1a7f37'
WARN = '#b54708'
BAD = '#b03a2e'

# Shown wherever η is reported: the loss model counts only the major
# power-stage losses, so the computed efficiency is optimistic and is NOT the
# efficiency of the built hardware.
ETA_NOTE = ('计算范围包括开关器件、整流器件、磁件、电容、采样电阻和已启用的钳位与防反支路。'
            '实物效率还受温度、控制及驱动供电、输入整流、布线和 EMI 滤波等影响。'
            '工作点仍按预设效率估算，输出功率与计算损耗共同决定上方的计算效率。')


# reference window size the fixed UI layout was designed for; fonts scale
# with min(w/W0, h/H0) so text stays readable (no overlap) on small laptops
REF_WIN = (1600, 950)


def _draw_canvas(canvas):
    """GUI draws coalesce and wait for visibility; batch draw() stays eager."""
    request=getattr(canvas,'request_draw',None)
    if request is not None:
        request()
    else:
        canvas.draw()


def _font_scale_for(w, h):
    """Font scale factor for a window of w x h pixels (clamped 0.70~1.60)."""
    return max(0.70, min(1.60, min(w / REF_WIN[0], h / REF_WIN[1])))


def _setup_style(root, k=1.0):
    """Configure ttk 'clam' theme, fonts and colours (k = font scale)."""
    style = ttk.Style(root)
    if style.theme_use() != 'clam':
        style.theme_use('clam')
    _apply_fonts(style, k)


def _apply_fonts(style, k):
    """(Re)apply every font at scale factor k (1.0 = the 1600x950 reference
    layout).  Re-run on window resize; also scales the matplotlib chart text
    so plot titles/legends/ticks never overlap at small window sizes."""
    def F(n):
        # Negative Tk sizes mean pixels. Positive points were multiplied by
        # Windows DPI again, overflowing the fixed-width parameter columns.
        return -max(9, int(round(n * k)))

    for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont'):
        f = tkfont.nametofont(name)
        f.configure(family=FAM, size=F(13))
    tkfont.nametofont('TkHeadingFont').configure(family=FAM, size=F(11),
                                                 weight='bold')
    tkfont.nametofont('TkFixedFont').configure(family='Consolas', size=F(13))

    style.configure('.', font=(FAM, F(13)), background=BG, foreground=FG)
    style.configure('TFrame', background=BG)
    style.configure('TLabel', background=BG, foreground=FG)
    style.configure('Param.TLabel', background=BG, foreground=FG,
                    font=(FAM, F(12)))
    style.configure('Margin.TLabel', background=BG, foreground=FG,
                    font=(FAM, F(11), 'bold'))
    style.configure('WorkspaceCard.TFrame', background=CARD, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, borderwidth=1, relief='solid')
    style.configure('WorkspaceToolbar.TFrame', background=CARD)
    style.configure('WorkspaceHeading.TLabel', background=CARD, foreground=FG,
                    font=(FAM, F(13), 'bold'))
    style.configure('WorkspaceHint.TLabel', background=CARD, foreground=MUTED,
                    font=(FAM, F(11)))
    style.configure('WorkspaceSection.TLabel', background='#E5EEFC', foreground=ACCENT_DK,
                    font=(FAM, F(12), 'bold'))
    style.configure('WorkspaceGroup.TLabel', background='#edf2f8', foreground=MUTED,
                    font=(FAM, F(11), 'bold'))
    style.configure('CurveMode.TRadiobutton', font=(FAM, F(12), 'bold'),
                    background=BG, foreground=ACCENT)
    style.configure('Muted.TLabel', background=BG, foreground=MUTED,
                    font=(FAM, F(12)))
    style.configure('Result.TLabel', background=BG, foreground=ACCENT,
                    font=(FAM, F(12)))
    from ui_preferences import style_conclusion
    style_conclusion(style, F(13))
    style.configure('Ok.TLabel', background=BG, foreground=OK,
                    font=(FAM, F(10), 'bold'))
    style.configure('Warn.TLabel', background=BG, foreground=WARN,
                    font=(FAM, F(10), 'bold'))
    style.configure('Error.TLabel', background=BG, foreground=BAD,
                    font=(FAM, F(12)))

    # banner
    style.configure('Banner.TFrame', background=FG)
    style.configure('Banner.TLabel', background=FG, foreground='white',
                    font=(FAM, F(16), 'bold'))
    style.configure('BannerSub.TLabel', background=ACCENT,
                    foreground='#cfe0f5', font=(FAM, F(12)))
    style.configure('Banner.TButton', background='#ffffff', foreground=ACCENT_DK,
                    bordercolor='#ffffff', padding=(10, 4),
                    font=(FAM, F(10), 'bold'))
    style.map('Banner.TButton',
              background=[('active', '#dbe7f6'), ('pressed', '#c9dcf3')],
              foreground=[('active', ACCENT_DK)])

    # step guide strip
    style.configure('Guide.TFrame', background='#e3ecf7')
    style.configure('Guide.TLabel', background='#e3ecf7',
                    foreground=ACCENT_DK, font=(FAM, F(12)))

    # section frames
    style.configure('TLabelframe', background=BG, bordercolor=BORDER,
                    relief='solid', borderwidth=1)
    style.configure('TLabelframe.Label', background=BG, foreground=ACCENT,
                    font=(FAM, F(10), 'bold'))

    # buttons
    style.configure('TButton', background=BTN, foreground=FG, relief='flat',
                    lightcolor=BTN, darkcolor=BTN,
                    bordercolor=BORDER, focusthickness=0,
                    padding=(12, 6), font=(FAM, F(12)))
    style.map('TButton',
              bordercolor=[('focus', ACCENT), ('active', '#90B8EC')],
              background=[('pressed', SEL), ('active', BTN_ACTIVE)])
    style.configure('Accent.TButton', background=ACCENT, foreground='white',
                    bordercolor=ACCENT, font=(FAM, F(10), 'bold'),
                    padding=(14, 6))
    style.map('Accent.TButton',
              background=[('active', ACCENT_DK), ('pressed', ACCENT_DK)],
              foreground=[('disabled', '#9db6d6')])
    style.configure('LoopView.Toolbutton', padding=(8, 4), font=(FAM, F(11), 'bold'))
    style.map('LoopView.Toolbutton',
              background=[('selected', ACCENT), ('active', BTN_ACTIVE)],
              foreground=[('selected', 'white')])
    from model_precision_ui import TINTS
    style.configure('Compact.TButton', padding=(2, 5), font=(FAM, F(11), 'bold'))
    style.configure('CompactAccent.TButton', padding=(2, 5), background=ACCENT,
                    foreground='white', bordercolor=ACCENT, font=(FAM, F(11), 'bold'))
    style.map('CompactAccent.TButton', background=[('active', ACCENT_DK)],
              foreground=[('disabled', '#BCD4F7')])
    for tier, (ink, tint) in TINTS.items():
        name = f'Tier{tier}.TButton'
        style.configure(name, padding=(1, 5), font=(FAM, F(11), 'bold'), anchor='center',
                        background=tint, foreground=ink, bordercolor=tint)
        style.map(name, background=[('selected', ink), ('active', tint)],
                  foreground=[('selected', 'white')], bordercolor=[('selected', ink), ('active', ink)])

    # notebook
    style.configure('TNotebook', background=BG, borderwidth=0)
    style.configure('TNotebook.Tab', background='#dde4ec', foreground=FG,
                    padding=(max(2, int(6*k)), max(4, int(8*k))), font=(FAM, F(11)))
    style.map('TNotebook.Tab',
              background=[('selected', CARD)],
              foreground=[('selected', ACCENT)],
              borderwidth=[('selected', 0)])
    style.configure('Workspace.TNotebook', background=BG, borderwidth=0, tabmargins=0)
    style.layout('Workspace.TNotebook.Tab', [])
    style.configure('WorkspaceNav.TButton', padding=(7, 6), font=(FAM, F(12), 'bold'))
    style.map('WorkspaceNav.TButton',
              background=[('selected', ACCENT), ('active', '#E4EFFF')],
              bordercolor=[('focus', FG), ('selected', ACCENT), ('active', '#90B8EC')],
              foreground=[('disabled', MUTED), ('selected', CARD), ('active', ACCENT_DK)])
    toolbar_font = (FAM, max(-18, F(12)), 'bold')
    style.configure('Case.Toolbutton', padding=(8, 5), font=toolbar_font, background=BG, foreground=MUTED)
    style.map('Case.Toolbutton', background=[('selected', FG), ('active', SEL)],
              foreground=[('selected', CARD), ('active', ACCENT_DK)],
              bordercolor=[('focus', ACCENT), ('selected', FG)])
    style.configure('Jump.TButton', padding=(7, 5), font=toolbar_font, foreground=ACCENT_DK)
    style.configure('Readout.TButton', padding=(6, 5), font=toolbar_font, foreground='#087F80',
                    background='#EDF9F8', bordercolor='#CDEAE7')
    style.configure('Case.TLabel', background=CARD, foreground=FG, font=toolbar_font)

    # treeviews
    style.configure('Treeview', background=CARD, fieldbackground=CARD,
                    foreground=FG, rowheight=max(24,round(29*k)), font=(FAM, F(12)),
                    bordercolor=BORDER, relief='flat')
    style.configure('Precision.Treeview', rowheight=max(23, round(24*k)), font=(FAM, F(11)))
    style.configure('Treeview.Heading', background='#e6ebf2',
                    foreground=FG, font=(FAM, F(10), 'bold'), relief='flat',
                    padding=5)
    style.map('Treeview', background=[('selected', SEL)],
              foreground=[('selected', FG)])

    # scrollbars, entries, combos, checkbuttons
    style.configure('TScrollbar', troughcolor='#dde3eb',
                    background='#b6c1cf', arrowcolor=FG,
                    bordercolor='#dde3eb')
    style.configure('TEntry', fieldbackground=CARD, foreground=FG,
                    bordercolor=BORDER, insertcolor=FG, padding=4)
    style.configure('TCombobox', fieldbackground=CARD, background=CARD,
                    foreground=FG, arrowcolor=ACCENT, bordercolor=BORDER,
                    padding=3)
    style.map('TCombobox', fieldbackground=[('readonly', CARD)])
    for field in ('TEntry', 'TCombobox', 'TSpinbox'):
        style.map(field, bordercolor=[('invalid', BAD), ('focus', ACCENT), ('active', '#90B8EC')])
    style.configure('TCheckbutton', background=BG, foreground=FG,
                    font=(FAM, F(12)))
    style.map('TCheckbutton', background=[('active', BG)])

    # chart text follows the same scale (applies to newly drawn text)
    matplotlib.rcParams.update({
        'font.size': max(8,12*k),
        'axes.labelsize': max(8,12*k),
        'axes.titlesize': max(9,14.5*k),
        'legend.fontsize': max(8,12*k),
        'xtick.labelsize': max(8,11*k),
        'ytick.labelsize': max(8,11*k),
    })


def _polish_matplotlib():
    matplotlib.rcParams.update({
        'figure.facecolor': '#ffffff',
        'axes.facecolor': '#ffffff',
        'axes.edgecolor': BORDER,
        'axes.labelcolor': FG,
        'axes.titlecolor': FG,
        'xtick.color': MUTED,
        'ytick.color': MUTED,
        'axes.grid': True,
        'grid.color': '#e6ebf1',
        'grid.linewidth': 0.8,
        'font.size': 13,
        'axes.labelsize': 13,
        'axes.titlesize': 14.5,
        'legend.fontsize': 12,
        'xtick.labelsize': 11,
        'ytick.labelsize': 11,
        'axes.titleweight': 'bold',
    })


from power_stage import (DEFAULT_PARAMS, TOPOLOGIES, TOPO_FLYBACK,
                         fmt_eng, compute_operating_point)
from waveforms import make_waveforms
from semiconductor import device_stress
from loss_model import compute_design
from loop_acceptance import MIN_PHASE_MARGIN_DEG, phase_margin_passes, phase_margin_review_reason
from loop_tuning import kfactor_tune
import comp_design as compd
import capripple as capr
import magnetics as mag
from plants import (BuckConverter, BoostConverter, BuckBoostConverter,
                    FlybackConverter, ActiveClampForwardConverter,
                    make_compensator, uses_dcm_peak_energy,
                    normalize_controller_type, resolve_controller_type)

from app_release import project_version

APP_VERSION = project_version()


def _result_si(value, unit):
    """Display a result with a space before its prefixed SI unit."""
    if not np.isfinite(value):
        return '—'
    text = fmt_eng(value)
    if text[-1] in 'pnumkMG':
        prefix = 'µ' if text[-1] == 'u' else text[-1]
        return f'{text[:-1]} {prefix}{unit}'
    return f'{text} {unit}'


def _subplots(nrows=1, ncols=1, figsize=(6.4, 4.8)):
    """Create an embeddable figure without a pyplot window manager.

    ``pyplot.subplots`` creates an extra hidden Tk toplevel for every chart.
    The application embeds all figures itself, so those managers only slow
    startup and waste native window resources.
    """
    fig = Figure(figsize=figsize)
    return fig, fig.subplots(nrows, ncols)


def _expand_paired_plots(scroll, canvas, axes, headline):
    """Use the result viewport for the two plots and stack them at narrow widths."""
    figure = canvas.figure
    widget = canvas.get_tk_widget()
    figure.set_layout_engine('constrained')

    def resize(_event):
        width = scroll.canvas.winfo_width()
        if width <= 1:
            return
        columns = 2 if width >= 800 else 1
        shape = (2 // columns, columns)
        if axes[0].get_subplotspec().get_gridspec().get_geometry() != shape:
            grid = figure.add_gridspec(*shape)
            for axis, position in zip(axes, grid):
                axis.set_subplotspec(position)
            canvas.request_draw()
        available = scroll.canvas.winfo_height() - headline.winfo_reqheight() - 12
        height = max(540 if columns == 2 else 800, available)
        if widget.winfo_reqheight() != height:
            widget.configure(height=height)

    scroll.canvas.bind('<Configure>', resize, add='+')
    headline.bind('<Configure>', resize, add='+')


def _loss_bars(ax, labels, values, title, colors=ACCENT):
    """Readable long categories and values even on a laptop-sized chart."""
    ax.clear()
    bars = ax.barh(np.arange(len(values)), values, color=colors, height=.62)
    ax.set_yticks(np.arange(len(values)), labels, fontsize=9)
    ax.invert_yaxis()
    ax.set_title(title, fontsize=10, pad=9)
    ax.set_xlabel('损耗 / W', fontsize=9)
    ax.tick_params(axis='x', labelsize=8)
    ax.set_xlim(0, max(max(values, default=0)*1.32, .01))
    ax.bar_label(bars, labels=[f'{v:.3f}' for v in values], padding=4, fontsize=8)
    ax.grid(False)
    ax.grid(True, axis='x', alpha=.55)
    ax.set_axisbelow(True)


def resource_path(rel):
    """Compatibility entry point; assets have one shared source/bundle map."""
    from app_resources import resource_path as locate
    return str(locate(rel))


def _calculate_input_report(request, cancelled):
    """Prepare both endpoints on the existing numerical worker, not Tk."""
    return prepare_design_report(request['p'], cancelled)


def _calculate_acceptance_endpoints(request, cancelled):
    """Reuse fixed-hardware endpoints without report-only efficiency scans."""
    from design_engine.service import prepare_endpoint_bundle
    return prepare_endpoint_bundle(request['p'], cancelled=cancelled,
                                   include_cross_regulation=True, include_efficiency=False)


# ----------------------------------------------------------------------------
# Parameter table: (key, label, unit options, section)  — bilingual labels
# ----------------------------------------------------------------------------
PARAM_SPECS = [
    # specification
    ('V_in',  'Input voltage V_in (输入电压)',          ['', 'm'], 'spec'),
    ('V_in_min', 'Minimum input voltage (输入电压下限)', ['', 'm'], 'spec'),
    ('V_in_max', 'Maximum input voltage (输入电压上限)', ['', 'm'], 'spec'),
    ('V_out', 'Output voltage V_out (端口电压，防反后)', ['', 'm'], 'spec'),
    ('P_out', 'Output power P_out, W (输出功率)',       ['', 'm'], 'spec'),
    ('eta_guess', 'Preset efficiency η (预设效率, 0~1)', [], 'spec'),
    ('f_sw',  'Switching freq f_sw, Hz (开关频率)',     ['', 'k', 'M'], 'spec'),
    ('buck_phases', 'Buck 并联相数（1–16；多相使用 COT）', [], 'spec'),
    ('cot_ton_s', '每相导通时间。0 采用输入前馈，按目标每相频率设定。', ['n', 'u'], 'spec'),
    ('cot_min_off_s', '每相最小关断时间（0 表示未指定限制）', ['n', 'u'], 'spec'),
    ('cot_kp_hz', 'COT PI 比例增益 Kp', ['', 'k', 'M'], 'spec'),
    ('cot_ki_hz_per_s', 'COT PI 积分增益 Ki', ['', 'k', 'M'], 'spec'),
    # power stage
    ('L',     'L, H (反激励磁 / 正激输出滤波电感)',     ['p', 'n', 'u', 'm'], 'stage'),
    ('Rs',    'Sense resistor Rs, Ohm (采样电阻)',      ['m', ''], 'stage'),
    ('A_sense', 'Current-sense amp gain A_sense (采样放大倍数, 芯片内部)', [], 'stage'),
    ('Vm',    'Modulation ramp Vm, V (调制斜坡幅值)',   ['', 'm'], 'stage'),
    ('N',     'Transformer Np/Ns (变压器匝比)',         [], 'stage'),
    ('Lm_forward', '正激变压器励磁电感 Lm, H', ['u', 'm'], 'forward'),
    ('C_clamp', '低侧钳位电容 C_clamp, F', ['n', 'u'], 'forward'),
    ('forward_d_max', '正激最大占空比 (0~1)', [], 'forward'),
    ('forward_dead_time', '正激驱动死区时间, s', ['n', 'u'], 'forward'),
    ('Rds_aux', '辅助 MOSFET Rds(on), Ω（同步 Buck 低侧或正激钳位）', ['m', ''], 'forward'),
    ('Qg_aux', '辅助 MOSFET Qg, C（同步 Buck 低侧或正激钳位）', ['n'], 'forward'),
    ('Coss_aux', '辅助 MOSFET Coss, F（同步 Buck 低侧或正激钳位）', ['p', 'n'], 'forward'),
    ('ESR_clamp', '钳位电容 ESR, Ω', ['m', ''], 'forward'),
    ('Vf',    'Vf, V (旧版兼容;效率模型不叠加)', ['', 'm'], 'stage'),
    ('ripple_target', 'Output ripple target, rel. (纹波目标)', [], 'stage'),
    ('ring_margin',   'Vds ringing margin, rel. (振铃裕量)',   [], 'stage'),
    # --- output / input capacitor bank (up to 2 parallel caps per rail) ---
    ('C_out',  'Output cap 1 C, F (输出电容1)',       ['n', 'u', 'm'], 'stage'),
    ('Rc',     'Output cap 1 ESR, Ohm (输出电容1 ESR)', ['m', ''], 'stage'),
    ('ESL',    'Output cap 1 ESL, H (输出电容1 ESL)',  ['n', 'p'], 'stage'),
    ('C_out2', 'Output cap 2 C, F (输出电容2, 可选)',  ['u', 'm', 'n'], 'stage'),
    ('Rc2',    'Output cap 2 ESR, Ohm (输出电容2 ESR)', ['m', ''], 'stage'),
    ('ESL2',   'Output cap 2 ESL, H (输出电容2 ESL)',  ['n', 'p'], 'stage'),
    ('Cin1',   'Input cap 1 C, F (输入电容1)',         ['u', 'm', 'n'], 'stage'),
    ('Rcin1',  'Input cap 1 ESR, Ohm (输入电容1 ESR)', ['m', ''], 'stage'),
    ('ESLin1', 'Input cap 1 ESL, H (输入电容1 ESL)',   ['n', 'p'], 'stage'),
    ('Cin2',   'Input cap 2 C, F (输入电容2, 可选)',   ['u', 'm', 'n'], 'stage'),
    ('Rcin2',  'Input cap 2 ESR, Ohm (输入电容2 ESR)', ['m', ''], 'stage'),
    ('ESLin2', 'Input cap 2 ESL, H (输入电容2 ESL)',   ['n', 'p'], 'stage'),
    # anti-reverse (blocking) diodes, input & output rails
    ('Vf_din',  'Anti-reverse diode Vf, in (输入防反二极管压降)',   ['', 'm'], 'stage'),
    ('Rd_din',  'Anti-reverse diode Rd, in (输入防反二极管 Rd)',   ['m', ''], 'stage'),
    ('Vf_dout', 'Anti-reverse diode Vf, out (输出防反二极管压降)', ['', 'm'], 'stage'),
    ('Rd_dout', 'Anti-reverse diode Rd, out (输出防反二极管 Rd)',  ['m', ''], 'stage'),
    # devices
    ('Rds_on',   'MOSFET Rds(on), Ohm (导通电阻)',      ['m', ''], 'device'),
    ('Vf_diode', 'Diode Vf, V (二极管压降)',            ['', 'm'], 'device'),
    ('Rd_diode', 'Diode Rd, Ohm (二极管动态电阻)',      ['m', ''], 'device'),
    ('Coss',     'MOSFET Coss, F (输出电容)',           ['p', 'n'], 'device'),
    ('Qg',       'MOSFET gate charge, C (栅极电荷)',    ['n'], 'device'),
    ('Vth',      'Threshold Vgs(th), V (开启阈值电压)',    ['', 'm'], 'device'),
    ('gfs',      'Effective gfs, A/V (有效跨导；0=固定平台，>0按Vth+Id/gfs计算)', ['', 'm'], 'device'),
    ('mos_curve_vds', 'Output curve slice Vds, V (输出曲线族读取电压，不是Vin)', ['', 'm'], 'device'),
    ('Vgp_on',   'Miller plateau Vgp(on), V (开通米勒平台)', ['', 'm'], 'device'),
    ('Vgp_off',  'Miller plateau Vgp(off), V (关断米勒平台)', ['', 'm'], 'device'),
    ('Qg_th',    'Gate threshold charge Qg(th), C (栅极门限电荷)', ['n'], 'device'),
    ('Qgs',      'Gate-source charge Qgs, C (栅源电荷)',    ['n'], 'device'),
    ('Qgd',      'Miller charge Qgd, C (米勒平台电荷)',     ['n'], 'device'),
    ('Rg_drive', 'Driver resistance Rg_drive, Ohm (驱动器内阻)', [''], 'device'),
    ('Rs_on',    'Gate series Ron, Ohm (开通栅极串联电阻)', [''], 'device'),
    ('Rs_off',   'Gate series Roff, Ohm (关断栅极串联电阻)', [''], 'device'),
    ('Rg',       'Internal gate resistance Rg, Ohm (MOS内栅阻)', [''], 'device'),
    ('k_sw',     'Switching-loss factor k (电感0.25/电阻0.167)', [], 'device'),
    ('Qrr',      'Diode reverse-recovery Qrr, C (反向恢复电荷)', ['n'], 'device'),
    ('Vgs',      'Gate drive voltage, V (栅极驱动电压)', ['', 'm'], 'device'),
    ('ma_slope', 'Slope compensation ma, A/s (斜坡补偿, 原边电感电流斜率)', ['k'], 'device'),
    ('llc_lr', '谐振电感 Lr', ['u', 'm'], 'stage'),
    ('llc_cr', '谐振电容 Cr', ['n', 'u'], 'stage'),
    ('llc_lm', '励磁电感 Lm', ['u', 'm'], 'stage'),
    ('llc_fmin', '最低开关频率', ['k'], 'stage'),
    ('llc_fmax', '最高开关频率', ['k'], 'stage'),
    ('llc_dead_time', '上下桥臂死区', ['n', 'u'], 'stage'),
    ('llc_tank_r', '谐振腔串联等效电阻', ['m', ''], 'stage'),
    ('llc_rect_r', '单颗整流管等效串联电阻', ['m', ''], 'device'),
    ('llc_qoss', '单颗 MOS 换流电荷 Qoss', ['n'], 'device'),
    ('llc_diode_cj', '单颗整流管等效结电容', ['p', 'n'], 'device'),
    ('llc_hhc_sense', 'Cr 电压采样增益', [], 'ctrl'),
    ('llc_hhc_ramp', '混合滞环补偿斜坡', ['k'], 'ctrl'),
    ('llc_kp', 'LLC 比例增益', [], 'ctrl'),
    ('llc_ki', 'LLC 积分增益', [], 'ctrl'),
    ('llc_ocp', '谐振电流保护峰值', [''], 'ctrl'),
    ('llc_uvlo', '输入欠压阈值', [''], 'ctrl'),
    ('llc_ovp', '输出过压阈值', [''], 'ctrl'),
    ('llc_soft_start', '软启动时间', ['m'], 'ctrl'),
    # magnetics
    ('inductor_dcr', '成品电感 DCR', ['m', ''], 'mag'),
    ('inductor_rated_current', '成品电感额定 RMS 电流', ['', 'm'], 'mag'),
    ('inductor_saturation_current', '成品电感饱和电流', ['', 'm'], 'mag'),
    ('inductor_extra_loss', '成品电感附加损耗', ['', 'm'], 'mag'),
    ('inductor_thermal_resistance', '成品电感等效热阻', [''], 'mag'),
    ('Bmax', 'Max flux density Bmax, T (设计最大磁通密度)', [], 'mag'),
    ('Bsat', 'Saturation flux Bsat, T (饱和磁密)',        [], 'mag'),
    ('Ku',    'Window fill factor Ku (窗口填充系数)',     [], 'mag'),
    ('mu_r', '磁材相对磁导率（0=材料预设）', [], 'mag'),
    ('rho',   'Wire resistivity rho, Ohm*m (导线电阻率)', [], 'mag'),
    ('Rth_transformer', 'Transformer to ambient Ri-a, K/W (变压器至环境热阻)', [], 'mag'),
    ('h_conv', 'Inductor convection coeff h, W/m^2K (电感对流系数)', [], 'mag'),
    ('temp_rise_limit', '磁件温升评审上限, K', [], 'mag'),
    ('k_core', 'Steinmetz k (磁损系数 k)',               [], 'mag'),
    ('a_core', 'Steinmetz alpha (磁损系数 α)',           [], 'mag'),
    ('b_core', 'Steinmetz beta (磁损系数 β)',            [], 'mag'),
    ('MLT', '旧版平均匝长（兼容保存）', ['c', 'm'], 'mag'),
    ('Np', 'Transformer primary turns Np (原边匝数, 0=auto)', [], 'mag'),
    ('Ns', 'Transformer secondary turns Ns (副边匝数, 0=auto)', [], 'mag'),
    ('d_wire_p', 'Primary wire dia, mm (原边线径, 0=auto)', ['m'], 'mag'),
    ('d_wire_s', 'Secondary wire dia, mm (副边线径, 0=auto)', ['m'], 'mag'),
    ('n_strand_p', 'Primary parallel strands (原边并绕数)', [], 'mag'),
    ('n_strand_s', 'Secondary parallel strands (副边并绕数)', [], 'mag'),
    ('parallel_wires_p', '原边线圈并绕数（相同整根线）', [], 'mag'),
    ('parallel_wires_s', '副边线圈并绕数（相同整根线）', [], 'mag'),
    ('llc_lr_turns', '谐振电感 Lr 匝数（0=自动）', [], 'mag'),
    ('llc_lr_leakage_H', '计入 Lr 的原边折算漏感', ['u', 'm'], 'mag'),
    ('llc_lr_strands', '谐振电感 Lr 单根绞线股数', [], 'mag'),
    ('llc_lr_wire_diameter', '谐振电感 Lr 裸铜单股直径', ['m'], 'mag'),
    ('llc_lr_design_peak', '谐振电感 Lr 校核峰值电流', [], 'mag'),
    ('llc_lr_min_ae', '谐振电感 Lr 磁路最小截面', [], 'mag'),
    ('llc_lr_bobbin_radius', '谐振电感 Lr 绕线起始半径', ['m'], 'mag'),
    ('llc_lr_window_width', '谐振电感 Lr 净窗口轴宽', ['m'], 'mag'),
    ('llc_lr_window_height', '谐振电感 Lr 净窗口径深', ['m'], 'mag'),
    # controller
    ('KP',   'Controller KP (控制器增益)',               [], 'ctrl'),
    ('fz1',  'Zero fz1, Hz (零点)',                      ['', 'k', 'M'], 'ctrl'),
    ('fz2',  'Zero fz2, Hz (零点)',                      ['', 'k', 'M'], 'ctrl'),
    ('fp1',  'Pole fp1, Hz (极点)',                      ['', 'k', 'M'], 'ctrl'),
    ('fp2',  'Pole fp2, Hz (极点)',                      ['', 'k', 'M'], 'ctrl'),
]

# bilingual display labels for the topology / control-mode combo boxes;
# the *values* used by the compute engine stay the English keys
TOPO_LABEL = {'BUCK': 'BUCK (降压)', 'BOOST': 'BOOST (升压)',
              'BUCK-BOOST': 'BUCK-BOOST (升降压)',
              'FLYBACK': 'FLYBACK (反激)',
              'QR-FLYBACK': 'FLYBACK-QR (准谐振反激)',
              'ACF-FORWARD': 'ACF-FORWARD (有源钳位正激)',
              'LLC': 'LLC (谐振变换器)'}
TOPO_KEY = {v: k for k, v in TOPO_LABEL.items()}
CTRL_LABEL = {'Voltage Mode': 'Voltage Mode (电压模式)',
              'Peak Current Mode': 'Peak Current Mode (峰值电流模式)',
              'Constant On-Time': 'COT (恒定导通时间)',
              'Hybrid Hysteretic': 'HHC (混合滞环控制)'}
CTRL_KEY = {v: k for k, v in CTRL_LABEL.items()}
CONTROLLER_CHOICES = ('auto', 'type2', 'type3')

SECTION_TITLES = {'spec': 'Specifications (规格参数)', 'stage': 'Power Stage (功率级)',
                  'forward': '有源钳位正激 (独立励磁 / 钳位参数)',
                  'device': 'Power Devices (功率器件)',
                  'mag': 'Magnetics (磁件)', 'ctrl': 'Controller (控制器/补偿器)'}

# one-line guidance shown at the top of every step (design flow)
STEP_GUIDE = [
    '末两图显示 Q1 开通与关断的栅源、漏源电压。逐颗电容电流见「电容纹波」。',
    '应力和损耗按器件列出。读取实际额定值与降额判定请打开「器件 BOM 与规格」。',
    '查看峰值磁密、估算温升、匝数与气隙。',
    '环路结果对应当前输入、负载和补偿器。模型适用范围见下方说明。',
]

# First four power-page charts; the last two are Q1 turn-on / turn-off.
def _power_signals(topo):
    from power_charts import power_signals
    return power_signals(topo)

from isolated_ui import IsolatedUI


class PowerSupplyAnalyzer(WindingUI, IsolatedUI, ParameterPanelUI, MultiOutputResultsUI, EngineeringUI):
    def __init__(self, root, *, initial_config=None, on_return=None, container=None):
        self.root = root
        from scrollable_results import install_input_wheel
        install_input_wheel(root)
        self.power_supply_name = None
        self._report_source_name = None
        self.container = root if container is None else container
        self._embedded = container is not None
        self._workspace_return = on_return
        if not self._embedded:
            self.root.title("Switching Power Supply Design & Loop Analyzer  " + APP_VERSION)
            width = min(1600, max(1000, root.winfo_screenwidth() - 40))
            height = min(950, max(600, root.winfo_screenheight() - 90))
            root.geometry(f'{width}x{height}')
            root.minsize(1000, 600)

        from ui_preferences import font_size
        self._font_k = font_size()/13
        _polish_matplotlib()            # colours only; sizes come from _apply_fonts
        _setup_style(root, self._font_k)
        self._font_timer = None
        self._wrap_widgets = []

        # application icon (source mode: icon.png; the exe embeds icon.ico)
        try:
            icon = resource_path('icon.png')
            if os.path.isfile(icon):
                self.root.iconphoto(True, tk.PhotoImage(file=icon))
        except Exception:
            pass

        self.units = {'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'm': 1e-3, 'c': 1e-2,
                      'k': 1e3, 'M': 1e6, '': 1}
        self.update_pending = False
        self.update_timer = None
        # Let editing settle before an expensive multi-winding periodic solve.
        self.update_delay = 450
        self._calculation_worker = LatestCalculationWorker(cache_size=3)
        self._calculation_poll_job = None
        self._acceptance_auto_job = None
        self._design_ready_job = None
        self._eff_curve_signature = None
        self._eff_curve_result = None
        self._export_after_calculation = False
        self._control_ready = False
        self._control_warmup_job = None
        self._control_poll_job = None
        self._control_loading = False
        self._control_error = None
        self._loop_signature = None
        self._loop_models = None
        self._loop_error = None
        self._loop_pending_signature = None
        self._loop_tune_pending = None
        self._lazy_output_cards = True
        self._initial_update_job = None
        self._closing = False
        self._building = True
        self._last = None            # latest design dict shared by the tabs
        self._component_management = {}
        self._spice_config = {}
        self._cot_config = {}
        self._llc_magnetic_config = {}
        self._parasitic_config = {}
        self._pcb_link = {}
        self._engineering_acceptance = {}
        self._acceptance_range_result = None
        self._acceptance_evidence_reference = None
        self._acceptance_evidence_cache = None
        self._rendered_tabs = set()  # notebook indexes matching _last
        self._feedback_redraw_job = None

        self.params = {}
        self.unit_opts = {}
        self.param_labels = []
        self._param_widgets = {}
        self._param_sections = {}
        self._folded_sections = set()
        self._param_layout_job = None
        self._snapshot_valid = False
        self.input_case_note = tk.StringVar(value='输入工况待计算')
        self._init_engineering_state()
        self._init_isolated_state()
        self._init_winding_state()
        self._build_params()

        # margin / status displays
        self.margin_info = {k: tk.StringVar(value=v) for k, v in
                            [('pm', 'PM: --'), ('gm', 'GM: --'),
                             ('fc', 'fc: --')]}
        # caveat shown in the loop tab: the output-cap ESR zero is only modelled
        # buck/boost/buck-boost/flyback/
        # QR plants use an ideal output cap and do NOT include it.
        self.loop_esr_note = tk.StringVar(value='')
        self.controller_note = tk.StringVar(value='')
        self.status_var = tk.StringVar(value='正在准备首屏… (Preparing workspace)')

        self.create_widgets()
        from config_io import read_default_config
        from example_models import prepare
        from example_catalog import example_feedback_defaults
        from tolerance_defaults import example_tolerance_defaults
        self._apply_config(initial_config if initial_config is not None
                           else example_tolerance_defaults(example_feedback_defaults(prepare(read_default_config()))))
        self._building = False

        # Apply topology-dependent defaults before traces are attached; this
        # avoids scheduling a redundant second first-screen calculation.
        self.on_topology_change(reset_target=False)
        for var in self.params.values():
            var.trace('w', lambda *a: self.schedule_update())
        self.params['topology'].trace('w', lambda *a: self.on_topology_change())
        self.params['controller_type'].trace('w', lambda *a: self._on_controller_change())
        self.params['control_mode'].trace('w', lambda *a: self._on_controller_change())
        self.params['buck_phases'].trace('w', self._on_buck_phase_change)
        self._collect_wrap_widgets()
        self.container.bind('<Configure>', self._on_root_resize, add='+')
        self.container.bind('<Destroy>', self._calculation_window_destroyed, add='+')
        if not self._embedded:
            self.root.protocol('WM_DELETE_WINDOW', self.on_close)

        # Let Tk show the shell before calculating/redrawing the first tab.
        # Loop analysis is loaded on demand, not as idle background work.
        self._initial_update_job = self.root.after_idle(self._run_initial_update)

    def _run_initial_update(self):
        self._initial_update_job = None
        if not self._closing:
            self.request_update()

    def _start_control_warmup(self):
        """Load loop-only libraries when a loop/review page first needs them."""
        self._control_warmup_job = None
        if self._closing or self._control_ready or self._control_loading:
            return
        import threading
        self._control_loading=True
        self._control_error=None

        def worker():
            try:
                import control  # noqa: F401
            except Exception as error:
                self._control_error=str(error)
            else:
                self._control_ready = True
            finally:
                self._control_loading=False
        threading.Thread(target=worker, name='control-warmup', daemon=True).start()
        def poll():
            self._control_poll_job = None
            if self._closing:
                return
            if self._control_ready:
                self._rendered_tabs.discard(self.nb.index(self.tab_loop))
                self._rendered_tabs.discard(self.nb.index(self.tab_review))
                self._refresh_visible_tab()
            elif self._control_error is not None:
                self.loop_esr_note.set('环路依赖加载失败：'+self._control_error)
            else:
                self._control_poll_job = self.root.after(100, poll)
        self._control_poll_job = self.root.after(100, poll)

    def _refresh_loop_margins(self):
        """Fill toolbar margin values without recomputing/redrawing the page."""
        if self._closing or not self._control_ready or self._last is None or not self._snapshot_valid:
            return
        try:
            if self.nb.select() in (str(self.tab_loop), str(self.tab_review)):
                self._update_loop(self._last['p'], draw=False)
        except Exception:
            pass

    # --------------------------------------------------- responsive fonts
    def _collect_wrap_widgets(self):
        """Record every wrapping label so its wraplength follows the window
        scale; one-line guide labels get a wraplength here in the first place
        so they wrap instead of clipping on narrow windows."""
        self._wrap_widgets = []

        def walk(w):
            if isinstance(w, ttk.Label):
                wl = w.cget('wraplength')
                if wl and wl > 0:
                    self._wrap_widgets.append((w, wl))
                elif 'Guide' in str(w.cget('style')):
                    w.configure(wraplength=1500)
                    self._wrap_widgets.append((w, 1500))
            for c in w.winfo_children():
                walk(c)

        walk(self.container)

    def _on_root_resize(self, event):
        if event.widget is not self.container or self._building:
            return
        # Resizing changes layout, never the user's chosen font size.
        self._resize_left()

    def _choose_font_size(self,value):
        from ui_preferences import save_font_size
        value=save_font_size(value)
        self._font_choice.set(str(value))
        self.set_font_size(value)

    def set_font_size(self, value):
        self._apply_scale(value / 13)

    def _apply_scale(self, k):
        """Re-apply fonts / wraplengths / chart text sizes at scale k."""
        self._font_timer = None
        self._font_k = k
        _apply_fonts(ttk.Style(self.root), k)
        for w, base in self._wrap_widgets:
            try:
                w.configure(wraplength=int(base * k))
            except Exception:
                pass
        self._resize_left()
        self._schedule_parameter_scrollregion()
        # Font/viewport changes are presentation-only: keep the numerical solve.
        self._rendered_tabs.clear()
        self._result_rasters.invalidate(self)
        self._layout_result_navigation()
        self._refresh_visible_tab()

    def on_close(self):
        if self._embedded:
            return self._workspace_return(self) if self._workspace_return else None
        center = getattr(self, '_simulation_center', None)
        if center is not None and not center.closed and center.running():
            center.close()
            self.status_var.set('当前仿真正在停止，日志会保留。')
            return
        if self._workspace_return and not self._workspace_return(self):
            return
        self.dispose()
        try:
            self.root.destroy()
        finally:
            if self._workspace_return is None:
                os._exit(0)

    def dispose(self):
        """Release work owned by this editor before its container is removed."""
        if self._closing:
            return
        self._closing = True
        if getattr(self, '_pcb_preview', None) is not None:
            self._pcb_preview.close()
        self._cancel_pi(close=True)
        if getattr(self, '_comp_picker', None) is not None:
            self._comp_picker.close()
        diagnosis=getattr(self,'_diagnosis_window',None)
        if diagnosis is not None and diagnosis.winfo_exists():
            diagnosis.destroy()
        if getattr(self, '_mousewheel_binding', None):
            self.root._root()._unbind(('bind', 'all', '<MouseWheel>'), self._mousewheel_binding)
        self._calculation_worker.close()
        Tooltip.hide_all(self.root)
        if getattr(self, '_demo_report_stop', None) is not None:
            self._demo_report_stop.set()
        self._work_cancel.set()
        center = getattr(self, '_simulation_center', None)
        if center is not None and not center.closed:
            center.close()
        for job in (self.update_timer, self._font_timer, self._feedback_redraw_job,
                    self._initial_update_job, self._control_warmup_job, self._control_poll_job, self._work_poll,
                    self._param_layout_job, self._calculation_poll_job, self._acceptance_auto_job,
                    getattr(self, '_design_ready_job', None)):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass

    # ------------------------------------------------------------------ params
    def _build_params(self):
        for key, _label, units, _sec in PARAM_SPECS:
            default = DEFAULT_PARAMS.get(key, DEFAULT_PARAMS['V_in'] if key in ('V_in_min', 'V_in_max') else 0.0)
            unit = self._natural_unit(default, units)
            # entry values are stored *in the selected unit* (e.g. L = 4.7 with
            # unit 'u'); get_param() converts back to SI.
            self.params[key] = tk.DoubleVar(value=default / self.units[unit])
            self.params[key + '_unit'] = tk.StringVar(value=unit)
            self.unit_opts[key] = units
        self.params['topology'] = tk.StringVar(
            value=TOPO_LABEL[DEFAULT_PARAMS['topology']])
        self.params['control_mode'] = tk.StringVar(value=CTRL_LABEL[DEFAULT_PARAMS['control_mode']])
        self.params['llc_bridge'] = tk.StringVar(value=DEFAULT_PARAMS['llc_bridge'])
        self.params['controller_type'] = tk.StringVar(value='auto')
        self.params['input_voltage_case'] = tk.StringVar(value='min')
        self.params['core_choice'] = tk.StringVar(value='auto')
        self.params['inductor_design_enabled'] = tk.BooleanVar(value=True)
        # Shared clamp variables are created before the left-side editor;
        # the right-side clamp page now contains results only.
        self.rcd_K = tk.DoubleVar(value=0.95)
        self.rcd_Kc = tk.DoubleVar(value=1.5)
        self.rcd_dC = tk.DoubleVar(value=0.10)
        self.params.update(rcd_K=self.rcd_K, rcd_Kc=self.rcd_Kc, rcd_dC=self.rcd_dC)

        # Retain historical analysis fields for configuration round-trips.
        self.params['target_eta'] = tk.DoubleVar(value=DEFAULT_PARAMS['target_eta'])
        self.params['load_frac'] = tk.DoubleVar(value=DEFAULT_PARAMS['load_frac'])
        self.params['sweep_var'] = tk.StringVar(value='f_sw')
        self.params['sweep_min'] = tk.DoubleVar(value=50)
        self.params['sweep_min_unit'] = tk.StringVar(value='k')
        self.params['sweep_max'] = tk.DoubleVar(value=500)
        self.params['sweep_max_unit'] = tk.StringVar(value='k')
        self.params['sweep_n'] = tk.DoubleVar(value=41)

    @staticmethod
    def _natural_unit(value, units):
        """Choose the unit from 'units' that shows 'value' between 0.1..1000."""
        if not units or value == 0:
            return units[-1] if units else ''
        exp = int(np.floor(np.log10(abs(value)) / 3))
        pref = ['p', 'n', 'u', 'm', '', 'k', 'M']
        if 'c' in units and exp == -2:
            return 'c'
        unit = pref[max(-4, min(2, exp)) + 4]
        if unit in units:
            return unit
        order = [units.index(u) if u in ('p', 'n', 'u', 'm', '', 'k', 'M') else -1
                 for u in units]
        return units[int(np.argmin([abs(o - (max(-4, min(2, exp)) + 4))
                                    for o in order]))]

    def get_param(self, name):
        """SI value of a parameter (value * unit)."""
        if name == 'V_in' and 'input_voltage_case' in self.params:
            key = 'V_in_max' if self.params['input_voltage_case'].get() == 'max' else 'V_in_min'
            return self.get_param(key)
        v = self.params[name].get()
        u = self.params.get(name + '_unit')
        return v * self.units[u.get()] if u is not None else v

    def set_param(self, name, value):
        """Set a parameter from an SI value, picking a nice display unit."""
        if name == 'V_in' and 'V_in_min' in self.params:
            # Compatibility with old tools: a scalar input means a single
            # operating point, never an invented +/- tolerance range.
            self.set_param('V_in_min', value)
            self.set_param('V_in_max', value)
        units = self.unit_opts.get(name, [''])
        if not units:
            self.params[name].set(value)
            return
        exp = int(np.floor(np.log10(abs(value) + 1e-30) / 3)) if value != 0 else 0
        exp = max(-4, min(2, exp))
        pref = ['p', 'n', 'u', 'm', '', 'k', 'M']
        unit = 'c' if ('c' in units and exp == -2) else pref[exp + 4]
        if unit not in units:
            unit = units[-1]
        self.params[name].set(value / self.units[unit] if unit else value)
        self.params[name + '_unit'].set(unit)

    def _topo_key(self):
        return TOPO_KEY.get(self.params['topology'].get(),
                            self.params['topology'].get())

    def _ctrl_key(self):
        raw = self.params['control_mode'].get()
        return CTRL_KEY.get(raw, raw)

    def _cot_active(self):
        return self._topo_key() == 'BUCK' and self._ctrl_key() == 'Constant On-Time'

    def _buck_phase_count(self):
        try:
            return self.get_param('buck_phases')
        except (ValueError, tk.TclError):
            return None

    def _sync_buck_control_mode(self):
        from llc_settings import CONTROL_MODES, HYBRID_MODE
        topology, mode = self._topo_key(), self._ctrl_key()
        if topology == 'LLC':
            if mode not in CONTROL_MODES:
                self.params['control_mode'].set(CTRL_LABEL['Voltage Mode'])
        elif topology == 'BUCK':
            phases = self._buck_phase_count()
            if phases is not None and phases > 1 and not self._cot_active():
                self.params['control_mode'].set(CTRL_LABEL['Constant On-Time'])
            elif mode == HYBRID_MODE:
                self.params['control_mode'].set(CTRL_LABEL['Voltage Mode'])
        elif mode in ('Constant On-Time', HYBRID_MODE):
            self.params['control_mode'].set(CTRL_LABEL['Voltage Mode'])

    def _on_buck_phase_change(self, *_):
        if not self._building:
            self._sync_buck_control_mode()
            self._filter_params()

    def _controller_key(self):
        return resolve_controller_type(self.params['controller_type'].get(), self._ctrl_key())

    def _on_controller_change(self):
        """Refresh controller-dependent controls and available analysis pages."""
        if self._building:
            return
        self._sync_buck_control_mode()
        self._update_controller_note()
        self._sync_topology_pages()
        self._filter_params()
        self.schedule_update()

    def _update_controller_note(self):
        kind = self._controller_key()
        self.controller_note.set(
            'COT 电压外环：PI 根据归一化电压误差调节发脉冲频率。Kp、Ki 均为 0 时按工况自动取基准值。' if self._cot_active() else
            'LLC 电压外环：PI 调节开关频率或滞环阈值。开关时序、谐振腔及保护使用同一工程参数。' if self._topo_key() == 'LLC' else
            '二型: 原点极点 + fz1 零点 + fp1 高频极点；fz2/fp2 未启用，阻容计算忽略。' if kind == 'type2' else
            '三型: 原点极点 + fz1/fz2 零点 + fp1/fp2 高频极点。')
        if hasattr(self,'tune_result'):
            self.tune_result.set('')

    def get_params(self, *, check_curve_sources=True):
        """All parameters as SI dict."""
        if hasattr(self,'llc_mag_editor'):
            self.llc_mag_editor.check_layout()
        if check_curve_sources:
            self._validate_curve_requests()
        p = {}
        for key, _l, _u, _s in PARAM_SPECS:
            # Inactive topology/rail-owned values stay in the saved design,
            # but never enter this topology's calculation (even if partially
            # typed before switching). Folding/search do not affect ownership.
            p[key] = self.get_param(key) if self._scalar_parameter_active(key) else DEFAULT_PARAMS.get(key, DEFAULT_PARAMS['V_in'])
        p['input_voltage_case'] = self.params['input_voltage_case'].get()
        p['mos_miller_mode']=self.params['mos_miller_mode'].get()
        p['mos_miller_curve']=__import__('copy').deepcopy(self._mos_miller_curve)
        p['mos_charge_mode']=self.params['mos_charge_mode'].get()
        p['mos_charge_curve']=__import__('copy').deepcopy(self._mos_charge_curve)
        p['diode_curves']=__import__('copy').deepcopy(self._diode_curves)
        p['device_curve_settings']=__import__('copy').deepcopy(self._device_curve_settings)
        if self._device_luts:
            p['device_luts']=copy.deepcopy(self._device_luts)
            if (self._device_luts.get('Q1:rds', {}).get('preset')
                    and p['mos_charge_mode']=='curve' and self._topo_key()!='LLC'):
                # Keep the example's inactive gate constants for deck export
                # and input identity. The selected curves own the loss model.
                for key in ('Qg','Qg_th','Qgs','Qgd','Vgp_on','Vgp_off'):
                    if not self._scalar_parameter_active(key):
                        try:
                            saved = self.get_param(key)
                        except (tk.TclError, ValueError):
                            continue  # unfinished, inactive edits
                        if np.isfinite(saved):
                            p[key] = saved
        p['component_management']=__import__('copy').deepcopy(self._component_management)
        p['spice_config']=__import__('copy').deepcopy(self._spice_config)
        p['cot_config']=copy.deepcopy(getattr(self,'_cot_config',{}))
        p['llc_magnetic_config']=copy.deepcopy(self._llc_magnetic_config)
        p['parasitic_config']=__import__('copy').deepcopy(self._parasitic_config)
        p['engineering_acceptance']=copy.deepcopy(self._engineering_acceptance)
        p['external_limits'] = copy.deepcopy(self._tolerance_panel.external_limits) if hasattr(self, '_tolerance_panel') else {}
        p.update(self._capacitor_parameters())
        for key in ('Rd_diode','Rd_din','Rd_dout'):p[key]=0.
        p['mos_manual_events']=(self._manual_events_value()
                                if self._topo_key()!='LLC' and self._mos_resolved_mode()=='manual' else {})
        if self._psr_active():
            p.update(f_sw=250e3, A_sense=11.)
        p['topology'] = self._topo_key()
        p['control_mode'] = self._ctrl_key()
        p['llc_bridge'] = self.params['llc_bridge'].get()
        p['controller_type'] = normalize_controller_type(self.params['controller_type'].get())
        p['inductor_design_enabled'] = self.params['inductor_design_enabled'].get()
        p['cin2_enable'] = self.params.get('cin2_enable', tk.BooleanVar(value=False)).get()
        p['cout2_enable'] = self.params.get('cout2_enable', tk.BooleanVar(value=False)).get()
        p['d_in_enable'] = self.params.get('d_in_enable', tk.BooleanVar(value=False)).get()
        p['d_out_enable'] = self.params.get('d_out_enable', tk.BooleanVar(value=False)).get()
        # winding current density is a DERIVED result (I_rms / strand area);
        # this fixed value is only used to auto-size the wire when the user
        # has not entered a wire diameter / turns.
        p['J'] = DEFAULT_PARAMS['J']
        # tr/tf are internal edge-time defaults (ESL slew)
        p['tr'] = DEFAULT_PARAMS['tr']
        p['tf'] = DEFAULT_PARAMS['tf']
        p['core_choice'] = self.params.get('core_choice',
                                           tk.StringVar(value='auto')).get()
        p['core_choice_L'] = self.params.get('core_choice_L',
                                             tk.StringVar(value='auto')).get()
        if self._topo_key() not in ('ACF-FORWARD','LLC') or self._multiple_active():
            p['core_choice_L'] = 'auto'
        p['core_shape'] = self.params.get('core_shape',
                                          tk.StringVar(value='auto')).get()
        p['core_material'] = self.params['core_material'].get()
        p.update(self._custom_core_parameters())
        from isolated_outputs import ISOLATED
        if p['topology'] in (*ISOLATED,'LLC'):
            p.update(self._winding_config())
        p.update(target_eta=self.params['target_eta'].get(),
                 fc_target=self.get_param('fc_target'),
                 pm_target=self.params['pm_target'].get())
        from input_voltage_range import normalize_input_voltage_spec
        return normalize_input_voltage_spec(self._isolated_parameters(p))

    # ------------------------------------------------------------------ gui
    def create_widgets(self):
        main = ttk.Frame(self.container, padding='12 10 12 8')
        main.grid(row=0, column=0, sticky='nsew')
        self.container.columnconfigure(0, weight=1)
        self.container.rowconfigure(0, weight=1)

        if not self._embedded:
            self._build_calculator_banner(main)

        # The splitter lets the parameter editor and plots each take the width they need.
        split = self._design_split = ttk.Panedwindow(main, orient='horizontal')
        split.grid(row=1, column=0, columnspan=2, sticky='nsew')
        left = ttk.Frame(split, style='WorkspaceCard.TFrame', padding=(8, 6))
        self.left = left
        self._parameter_pane_width = None
        self._parameter_pane_dragging = False
        self._parameter_pane_visible = True
        split.add(left, weight=0)
        split.bind('<ButtonPress-1>', self._start_parameter_pane_drag, add='+')
        split.bind('<ButtonRelease-1>', self._finish_parameter_pane_drag, add='+')
        split.bind('<Configure>', self._resize_left, add='+')
        self._param_filter_host = ttk.Frame(left, style='WorkspaceToolbar.TFrame')
        self._param_filter_host.pack(fill='x', pady=(0, 8))
        canvas = tk.Canvas(left, width=390, highlightthickness=0,
                           background=BG, borderwidth=0)
        hsb = ttk.Scrollbar(left, orient='horizontal', command=canvas.xview)
        self._parameter_hscroll = hsb
        vsb = ttk.Scrollbar(left, orient='vertical', command=self._scroll_params)
        canvas.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        canvas._input_yview = self._scroll_params
        vsb.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        self.left_canvas = canvas
        self.left_inner = ttk.Frame(canvas)
        # Attach the form at its viewport width in _map_parameter_canvas.
        # Mapping a tall six-output form at its natural width first triggers
        # thousands of temporary geometry changes, even in a hidden editor.
        self._param_canvas_window = canvas.create_window((0, 0), anchor='nw')
        canvas.bind('<Configure>', self._schedule_parameter_scrollregion)
        self.left_inner.bind('<Configure>', self._parameter_content_resized)
        self.left_inner.columnconfigure(0, weight=1)

        self._build_param_panel(self.left_inner)
        self._mousewheel_binding = self.root.bind_all('<MouseWheel>', self._on_mousewheel, add='+')

        # Responsive result navigation keeps all pages reachable on narrow screens.
        results = ttk.Frame(split)
        split.add(results, weight=1)
        self._build_case_bar(results)
        self._result_navigation = ttk.Frame(results)
        self._result_navigation.pack(fill='x', pady=(0, 6))
        self._result_buttons = {}
        self._result_nav_layout = None
        self._result_nav_selected = None
        self._result_nav_combo = ttk.Combobox(self._result_navigation, state='readonly', width=1)
        self._result_nav_combo.bind('<<ComboboxSelected>>', self._choose_result_page)
        self._result_navigation.bind('<Configure>', self._layout_result_navigation)
        nb = ttk.Notebook(results, style='Workspace.TNotebook')
        nb.pack(fill='both', expand=True)
        main.columnconfigure(1, weight=1)
        main.rowconfigure(1, weight=1)

        self.tab_topology = ttk.Frame(nb)
        self.tab_bom = ttk.Frame(nb)
        self.tab_power = ttk.Frame(nb)
        self.tab_stress = ttk.Frame(nb)
        self.tab_mag = ttk.Frame(nb)
        self.tab_loop = ttk.Frame(nb)
        self.tab_cross = ttk.Frame(nb)
        self.tab_eff = ttk.Frame(nb)
        self.tab_cap = ttk.Frame(nb)
        self.tab_rcd = ttk.Frame(nb)
        self.tab_comp = ttk.Frame(nb)
        self.tab_tolerance = ttk.Frame(nb)
        self.tab_review = ttk.Frame(nb)
        nb.add(self.tab_topology, text=' ① 拓扑 ')
        nb.add(self.tab_bom, text=' ② 器件 BOM 与规格 ')
        nb.add(self.tab_power, text=' ③ 功率级 ')
        nb.add(self.tab_stress, text=' ④ 器件 ')
        nb.add(self.tab_mag, text=' ⑤ 磁件 ')
        nb.add(self.tab_loop, text=' ⑥ 环路 ')
        nb.add(self.tab_cross, text=' 交叉调整率 ', state='hidden')
        nb.add(self.tab_eff, text=' ⑦ 效率 ')
        nb.add(self.tab_cap, text=' ⑧ 电容纹波 ')
        nb.add(self.tab_rcd, text=' ⑨ RCD钳位 ')
        nb.add(self.tab_comp, text=' ⑩ 补偿参数 ')
        from tolerance_report import TITLE as tolerance_title
        nb.add(self.tab_tolerance, text=f' ⑪ {tolerance_title} ')
        nb.add(self.tab_review, text=' ⑫ 工程验证与验收 ')
        self.tab_pcb = ttk.Frame(nb)
        self._pcb_preview = None
        self._pcb_restore_pane = None
        nb.add(self.tab_pcb, text=' ⑬ PCB 预览 ')
        self.nb = nb
        self._result_pages = {
            'topology': self.tab_topology, 'bom': self.tab_bom, 'power': self.tab_power,
            'stress': self.tab_stress, 'mag': self.tab_mag, 'loop': self.tab_loop,
            'cross': self.tab_cross, 'eff': self.tab_eff, 'cap': self.tab_cap,
            'rcd': self.tab_rcd, 'comp': self.tab_comp, 'tolerance': self.tab_tolerance,
            'review': self.tab_review, 'pcb': self.tab_pcb,
        }
        nb.bind('<<NotebookTabChanged>>', self._on_result_page_changed)

        if not hasattr(self.root, '_design_hidden_rasters'):
            self.root._design_hidden_rasters = HiddenRasterCache()
        self._result_rasters = self.root._design_hidden_rasters

        self._build_topology_tab()
        self._bom_editor = self._bom_scroll = None
        self._build_power_tab()
        self._build_stress_tab()
        self._build_mag_tab()
        self._build_loop_tab()
        self._build_cross_regulation(self.tab_cross)
        self._build_eff_tab()
        self._build_cap_tab()
        self._build_rcd_tab()
        self._build_comp_tab()
        self._build_tolerance_tab()
        self._build_review_tab()

        from software_architecture_ui import add_architecture_menu

        menubar = tk.Menu(self.root)
        filemenu = tk.Menu(menubar, tearoff=0)
        filemenu.add_command(label='保存配置…', command=self.save_config)
        filemenu.add_command(label='打开配置…', command=self.load_config)
        filemenu.add_command(label='导出设计报告…',
                             command=self._export_report_ui)
        from report_demo_ui import add_demo_option
        add_demo_option(filemenu, self.root)
        filemenu.add_separator()
        filemenu.add_command(label='返回系统架构' if self._embedded else '退出', command=self.on_close)
        menubar.add_cascade(label='文件', menu=filemenu)
        examples = tk.Menu(menubar, tearoff=0)
        from example_catalog import available_examples
        for filename, label in available_examples().items():
            examples.add_command(label=label, command=lambda name=filename:self.load_isolated_example(name))
        menubar.add_cascade(label='示例', menu=examples)
        automatic = tk.Menu(menubar, tearoff=0)
        automatic.add_command(label='按规格生成初版（Buck / Boost / 反激 / LLC）…', command=self.open_initial_design)
        automatic.add_command(label='撤回上次初版或示例',command=self.restore_previous_design)
        automatic.add_command(label='自动计算参数依据', command=self.open_auto_design_basis)
        menubar.add_cascade(label='自动设计', menu=automatic)
        add_architecture_menu(menubar, self.root)
        add_help_menu(menubar, self.root, self.show_about)
        self.workspace_menu = menubar
        if not self._embedded:
            self.root.config(menu=menubar)
            self.root.bind('<F1>', lambda _event: open_reader(self.root))
            self.root.bind('<Control-s>', lambda _e: self.save_config())
            self.root.bind('<Control-o>', lambda _e: self.load_config())
            self.root.bind('<Control-e>', lambda _e: self._export_report_ui())

        # status bar
        bar = ttk.Label(self.container, textvariable=self.status_var,
                        style='Muted.TLabel', relief='flat',
                        background='#ffffff', padding=(10, 5))
        bar.grid(row=1, column=0, sticky='ew')
        bar.configure(borderwidth=1, relief='solid')
        self.root.option_add('*TCombobox*Listbox.font', (FAM, 10))

        self._resize_left()

    def _build_calculator_banner(self, parent):
        from ui_preferences import font_control

        banner = self._calculator_banner = ttk.Frame(parent, style='Banner.TFrame', padding=(14, 8))
        banner.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        banner.columnconfigure(0, weight=1)
        titlebar = self._calculator_banner_title = ttk.Frame(banner, style='Banner.TFrame')
        titlebar.grid(row=0, column=0, sticky='w')
        ttk.Label(titlebar, text='开关电源设计与环路分析', style='Banner.TLabel').pack(side='left')
        if self._workspace_return:
            ttk.Button(titlebar, text='← 返回系统架构', style='Banner.TButton',
                       command=self.on_close).pack(side='left', padx=14)
        actions = self._calculator_banner_actions = ttk.Frame(banner, style='Banner.TFrame')
        actions.grid(row=0, column=1, sticky='e')
        self._calculator_banner_rows = None
        help_style = ttk.Style(self.root)
        help_style.configure('Help.Banner.TButton', background='#c9f3eb', foreground='#123e42')
        help_style.map('Help.Banner.TButton', background=[('active', '#a9e9dc')])
        ttk.Button(actions, text='帮助中心', style='Help.Banner.TButton',
                   command=lambda: open_reader(self.root)).pack(side='right', padx=(8, 0))
        export_button = ttk.Menubutton(actions, text='导出报告 ▾', style='Banner.TButton')
        export_menu = tk.Menu(export_button, tearoff=False)
        from report_demo_ui import populate_unit_report_menu
        populate_unit_report_menu(export_menu, self)
        export_button.configure(menu=export_menu)
        export_button.pack(side='right', padx=(8, 0))
        ttk.Button(actions, text='仿真配置中心', style='Banner.TButton',
                   command=self._open_simulation_center).pack(side='right', padx=(8, 0))
        ttk.Button(actions, text='重新计算', style='Banner.TButton',
                   command=self.request_update).pack(side='right', padx=(8, 0))
        self._font_choice = font_control(actions, self._choose_font_size)
        ttk.Button(actions, text=GITHUB_LABEL, style='Banner.TButton',
                   command=lambda: open_github(self.root)).pack(side='right', padx=(0, 8))
        banner.bind('<Configure>', self._layout_calculator_banner)

    def _build_case_bar(self, results):
        bar = self._case_bar = ttk.Frame(results, style='WorkspaceToolbar.TFrame', padding=5)
        bar.pack(fill='x', pady=(0, 6))
        bar.columnconfigure(1, weight=1)
        cases = self._case_switch = ttk.Frame(bar, style='WorkspaceToolbar.TFrame')
        cases.grid(row=0, column=0, sticky='w')
        self._case_choices = {}
        for key in ('min', 'max'):
            choice = ttk.Radiobutton(cases, style='Case.Toolbutton', value=key,
                variable=self.params['input_voltage_case'], text='Vin ' + key, cursor='hand2')
            choice.pack(side='left', padx=1)
            Tooltip(choice, '切换所有结果页的输入工况。两端共用同一套硬件。')
            self._case_choices[key] = choice
        actions = self._case_actions = ttk.Frame(bar, style='WorkspaceToolbar.TFrame')
        actions.grid(row=0, column=2, sticky='e')
        self._parameter_toggle = ttk.Button(actions, text='专注看图', style='Jump.TButton',
            command=lambda: self._set_parameter_pane_visible(not self._parameter_pane_visible))
        self._parameter_toggle.pack(side='right')
        Tooltip(self._parameter_toggle, '收起参数栏和多行导航。仍可切换页面，按 Ctrl+F 返回参数搜索。')
        self._jump_button = ttk.Button(actions, text='跳转  Ctrl+K', style='Jump.TButton',
            command=self._open_page_jump)
        self._jump_button.pack(side='right', padx=4)
        self._reading_state = ttk.Label(bar, text='待计算', style='Case.TLabel', foreground=WARN)
        self._reading_state.grid(row=0, column=1, padx=5)
        self._readings = ttk.Frame(bar, style='WorkspaceToolbar.TFrame')
        self._reading_buttons = []
        for key, hint in (('power', '查看功率级波形'), ('cap', '查看电容纹波与分流'), ('eff', '查看效率和损耗分配')):
            button = ttk.Button(self._readings, style='Readout.TButton', cursor='hand2',
                                command=lambda target=key: self.restore_result_page(target))
            button.pack(side='left', padx=2)
            Tooltip(button, hint)
            self._reading_buttons.append(button)
        self._bar_layout = None
        for widget in (bar, cases, actions, self._readings, self._reading_state):
            widget.bind('<Configure>', self._layout_case_bar)
        binding = self.root.bind('<Control-k>', self._open_page_jump, add='+')
        bar.bind('<Destroy>', lambda event: self.root.unbind('<Control-k>', binding))

    def _layout_case_bar(self, event=None):
        width = self._case_bar.winfo_width() - 12
        if width < 10:
            return
        center = self._readings if self._snapshot_valid else self._reading_state
        sides = self._case_switch.winfo_reqwidth() + self._case_actions.winfo_reqwidth()
        stacked = sides + 8 > width
        required = max(center.winfo_reqwidth(), self._readings.winfo_reqwidth())
        second = stacked or sides + required + 12 > width
        layout = (stacked, second, center, center.winfo_reqwidth() + 10 <= width)
        if layout == self._bar_layout:
            return
        self._bar_layout = layout
        self._case_switch.grid_configure(columnspan=3 if stacked else 1, sticky='' if stacked else 'w')
        self._case_actions.grid_configure(row=int(stacked), column=0 if stacked else 2,
            columnspan=3 if stacked else 1, sticky='' if stacked else 'e', pady=(4, 0) if stacked else 0)
        self._readings.grid_remove()
        self._reading_state.grid_remove()
        if layout[-1] and (not second or not self._snapshot_valid or self._parameter_pane_visible):
            center.grid(row=int(second)+int(stacked), column=0 if second else 1,
                        columnspan=3 if second else 1, padx=5, pady=(4, 0) if second else 0)

    def _update_readings(self, state=None):
        if state:
            self._reading_state.configure(text=state, foreground=BAD if '失败' in state else WARN)
        else:
            result = self._last['res']
            operating = result['op']
            feedback = '反馈路' if operating.get('outputs') else '输出'
            values = (f"峰值电流  {_result_si(operating['I_L_pk'], 'A')}",
                      f"{feedback}纹波  {_result_si(result['wf']['ripple_pp'], 'Vpp')}",
                      f"计算效率  {result['eta']:.1%}")
            for button, text in zip(self._reading_buttons, values):
                button.configure(text=text)
        self._layout_case_bar()

    def _open_page_jump(self, event=None):
        if not self._case_bar.winfo_ismapped():
            return
        from result_jump import open_jump
        open_jump(self)
        return 'break'

    def _choose_result_page(self, _event=None):
        combo = self._result_nav_combo
        pages = self._result_nav_layout[0]
        if 0 <= combo.current() < len(pages):
            page = pages[combo.current()]
            if self.nb.tab(page, 'state') == 'normal':
                self.nb.select(page)
            else:
                combo.current(pages.index(self.nb.select()))

    def _on_result_page_changed(self, _event=None):
        previous = self._result_buttons.get(self._result_nav_selected)
        selected = self.nb.select()
        if selected == str(self.tab_pcb):
            if self._pcb_restore_pane is None:
                self._pcb_restore_pane = self._parameter_pane_visible
                self._set_parameter_pane_visible(False)
        elif self._pcb_restore_pane is not None:
            restore, self._pcb_restore_pane = self._pcb_restore_pane, None
            self._set_parameter_pane_visible(restore)
            self._layout_result_navigation()
        if selected != self._result_nav_selected:
            if previous is not None:
                previous.state(['!selected'])
            current = self._result_buttons.get(selected)
            if current is not None:
                current.state(['selected'])
            self._result_nav_selected = selected
        if self._result_nav_layout is not None:
            visible, columns = self._result_nav_layout
            if columns == 0 and selected in visible:
                index = visible.index(selected)
                if index != self._result_nav_combo.current():
                    self._result_nav_combo.current(index)
        self._refresh_visible_tab()

    def _create_result_canvas(self, figure, *, master):
        return EfficientFigureCanvasTkAgg(figure, master=master,
                                           hidden_rasters=self._result_rasters, owner=self)

    def _layout_result_navigation(self, _event=None):
        if not hasattr(self, 'nb'):
            return
        nav, nb = self._result_navigation, self.nb
        current = nb.select()
        self._result_nav_selected = current
        visible = []
        compact = nav.winfo_width() < 900
        short = {str(self.tab_bom): '② 器件 BOM', str(self.tab_review): '⑫ 工程验收',
                 str(self.tab_tolerance): '⑪ 硬件容差'} if compact else {}
        for tab in nb.tabs():
            state = nb.tab(tab, 'state')
            if state == 'hidden':
                if tab in self._result_buttons:
                    self._result_buttons[tab].state(['!selected'])
                continue
            caption = short.get(tab) or nb.tab(tab, 'text').strip()
            if tab not in self._result_buttons:
                self._result_buttons[tab] = ttk.Button(nav, text=caption, style='WorkspaceNav.TButton',
                    command=lambda page=tab: nb.select(page))
                if tab in (str(self.tab_bom), str(self.tab_review), str(self.tab_tolerance)):
                    Tooltip(self._result_buttons[tab], nb.tab(tab, 'text').strip())
            button = self._result_buttons[tab]
            if button.cget('text') != caption:
                button.configure(text=caption)
            button.state(['selected' if tab == current else '!selected',
                          'disabled' if state == 'disabled' else '!disabled'])
            visible.append(tab)
        if not visible or nav.winfo_width() < 5:
            return
        widths = [self._result_buttons[tab].winfo_reqwidth() + 6 for tab in visible]
        minimum_columns = (len(visible) + 2) // 3
        columns = 0
        for count in range(len(visible), minimum_columns - 1, -1):
            if not self._parameter_pane_visible and current != str(self.tab_pcb):
                break
            rows = (len(visible) + count - 1) // count
            if count * (rows - 1) + 1 == len(visible) and count > minimum_columns:
                continue
            required = sum(max(widths[col::count]) for col in range(count))
            if required <= nav.winfo_width():
                columns = count
                break
        layout = (tuple(visible), columns)
        combo = self._result_nav_combo
        if columns == 0:
            captions = tuple(nb.tab(page, 'text').strip() for page in visible)
            if combo.cget('values') != captions:
                combo.configure(values=captions)
            if current in visible and combo.current() != visible.index(current):
                combo.current(visible.index(current))
        if layout == self._result_nav_layout:
            return
        previous_columns = self._result_nav_layout[1] if self._result_nav_layout else 0
        self._result_nav_layout = layout
        for button in self._result_buttons.values():
            button.grid_remove()
        combo.grid_remove()
        for col in range(max(1, columns, previous_columns)):
            active = col < max(1, columns)
            nav.columnconfigure(col, weight=int(active))
        if columns == 0:
            combo.grid(row=0, column=0, sticky='ew', pady=(0, 4))
            return
        for i, tab in enumerate(visible):
            row, col = divmod(i, columns)
            self._result_buttons[tab].grid(row=row, column=col, sticky='ew', padx=(0, 6), pady=(0, 4))

    def _start_parameter_pane_drag(self, event):
        self._parameter_pane_dragging = str(self._design_split.identify(event.x, event.y)) == '0'

    def _finish_parameter_pane_drag(self, _event):
        if self._parameter_pane_dragging:
            self._parameter_pane_dragging = False
            self._parameter_pane_width = self._design_split.sashpos(0)
            self._resize_left()

    def _set_parameter_pane_visible(self, visible):
        if self._parameter_pane_visible == visible:
            return
        self._parameter_pane_visible = visible
        if visible:
            self._design_split.insert(0, self.left, weight=0)
            self._resize_left()
            self._schedule_parameter_scrollregion()
        else:
            self._design_split.forget(self.left)
        self._parameter_toggle.configure(text='专注看图' if visible else '显示参数栏')
        self._bar_layout = None
        self._layout_case_bar()
        self._layout_result_navigation()

    def _resize_left(self, _evt=None):
        """Fit the sidebar to the viewport while respecting a user-set width."""
        if not self._parameter_pane_visible or self._parameter_pane_dragging:
            return
        split = self._design_split
        width = split.winfo_width()
        if width < 420:
            return
        upper = min(int(width * .65), width - 310)
        preferred = min(round(width * (.53 if self._font_k > 1.8 else .48)),
                        max(round(380 * self._font_k), int(width * .28)))
        target = min(upper, max(240, self._parameter_pane_width or preferred))
        if abs(split.sashpos(0) - target) > 1:
            split.sashpos(0, target)

    def _layout_calculator_banner(self,_event=None):
        if not hasattr(self,'_calculator_banner_actions'):return
        width=self._calculator_banner.winfo_width()
        if width<100:return
        split=self._calculator_banner_title.winfo_reqwidth()+self._calculator_banner_actions.winfo_reqwidth()+50>width
        if split!=self._calculator_banner_rows:
            self._calculator_banner_rows=split
            self._calculator_banner_actions.grid(row=1 if split else 0,column=0 if split else 1,columnspan=2 if split else 1,sticky='e',pady=(6,0) if split else 0)

    def _on_mousewheel(self, event):
        """Scroll the parameter pane when the pointer is anywhere over it."""
        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
            if widget in (self._precision_panel.tree, self._curve_tree):
                return  # The native tree binding has already scrolled its own rows.
            while widget is not None and widget is not self.left and not isinstance(widget, (tk.Tk, tk.Toplevel)):
                widget = widget.master
            if widget is self.left and event.delta:
                Tooltip.hide_all(self.root)
                self._cancel_parameter_scroll()
                self.left_canvas.yview_scroll(-int(event.delta / 120), 'units')
                return 'break'
        except Exception:
            pass

    def _scroll_params(self, *args):
        Tooltip.hide_all(self.root)
        self._cancel_parameter_scroll()
        self.left_canvas.yview(*args)

    # ---------------------------------------------------------- config I/O
    def _acceptance_apply(self, data):
        """Save review metadata without running an electrical calculation."""
        from engineering_acceptance import normalize
        self._engineering_acceptance = normalize(data)
        if self._last is not None:
            wrapper = dict(self._last)
            for key in ('p', 'calculation_params'):
                if key in wrapper:
                    wrapper[key] = dict(wrapper[key],
                        engineering_acceptance=copy.deepcopy(self._engineering_acceptance))
            self._last = wrapper
        if hasattr(self, '_tolerance_panel'):
            self._invalidate_tolerance_result()
        self._export_after_calculation = False
        self.status_var.set('已应用验收设置。保存工程可保留设置与记录。')

    def _acceptance_get_range_result(self):
        from engineering_acceptance import input_fingerprint
        current = self._current_spec()
        cached = self._acceptance_range_result
        if cached and input_fingerprint(cached['base_spec']) == input_fingerprint(current):
            return cached
        if self._snapshot_valid and self._last:
            saved = self._last['p']
            if input_fingerprint(saved) == input_fingerprint(current):
                key = 'Vinmax' if saved.get('input_voltage_case') == 'max' else 'Vinmin'
                return dict(base_spec=saved, fixed_hardware=False, cases=[
                    dict(id=key, voltage=saved['V_in'], p=saved,
                         result=self._last['res'], checks=self._last.get('checks', []))])
        return cached

    def _acceptance_get_joint_record(self):
        """Resolve an explicitly retained local run record, not arbitrary logs."""
        dialog = getattr(self, '_joint_simulation_dialog', None)
        if dialog is not None and isinstance(getattr(dialog, 'result', None), dict):
            live = dialog.result
            if live.get('adopted_config'):
                return live
        history = getattr(self, '_joint_simulation', None) or {}
        if history.get('adopted_config'):
            return history
        path = history.get('manifest_path')
        if not path:
            return history
        from pathlib import Path
        try:
            source = Path(path)
            if source.suffix.lower() != '.json' or not source.is_file() or source.stat().st_size > 32*1024*1024:
                return history
            marker = (str(source.resolve()), source.stat().st_mtime_ns, source.stat().st_size)
            cached = getattr(self, '_acceptance_joint_record_cache', None)
            if cached is None or cached[0] != marker:
                from transformer_geometry import strict_json
                record = strict_json(source.read_bytes())
                if not isinstance(record, dict):
                    return history
                self._acceptance_joint_record_cache = (marker, record)
            return self._acceptance_joint_record_cache[1]
        except (OSError, ValueError, TypeError):
            return history

    def _acceptance_refresh_endpoints(self):
        try:
            if self._acceptance_auto_job is not None:
                self.root.after_cancel(self._acceptance_auto_job)
                self._acceptance_auto_job = None
            if self._export_after_calculation or self._calculation_worker.busy or not self._snapshot_valid:
                self._schedule_acceptance()
                return
            request = dict(p=copy.deepcopy(self._current_spec()))
            self._calculation_worker.submit('acceptance_endpoints', request,
                _calculate_acceptance_endpoints, cache=True)
            self.status_var.set('正在计算验收的两个输入端点。')
            self.acceptance_panel.show_progress()
            self._ensure_calculation_poll()
        except Exception as exc:
            messagebox.showerror('工程验证与验收', str(exc), parent=self.root)

    def _acceptance_get_spice_evidence(self):
        reference = self._acceptance_evidence_reference
        if not reference:
            return None
        from pathlib import Path
        try:
            source = Path(reference['path'])
            stat = source.stat()
            marker = (reference['path'], reference['payload_sha256'], stat.st_mtime_ns, stat.st_size)
            cached = self._acceptance_evidence_cache
            if cached is None or cached[0] != marker:
                from acceptance_evidence_io import load_evidence
                _, envelope = load_evidence(source, reference=reference)
                self._acceptance_evidence_cache = (marker, envelope)
            return self._acceptance_evidence_cache[1]
        except (OSError, ValueError, KeyError) as exc:
            return dict(source='证据引用不可用：'+str(exc), evidence_error=str(exc))

    def _acceptance_import_evidence(self):
        path = filedialog.askopenfilename(parent=self.root, title='导入电路比较或联合仿真证据',
            filetypes=[('仿真证据 JSON / ZIP', '*.json *.zip')])
        if not path:
            return
        try:
            from acceptance_evidence_io import load_evidence
            reference, _ = load_evidence(path)
            self._acceptance_evidence_reference = reference
            self._acceptance_evidence_cache = None
            self.acceptance_panel.refresh()
            self.status_var.set('已导入仿真证据。查看验收页的硬件匹配结果。')
        except (OSError, ValueError) as exc:
            messagebox.showerror('导入验收证据', str(exc), parent=self.root)

    def _config_dict(self):
        """Serialisable dict of every UI parameter (value + unit)."""
        if hasattr(self,'llc_mag_editor'):
            self.llc_mag_editor.check_layout()
        cfg = {}
        for key, var in self.params.items():
            if key.endswith('_unit'):
                continue
            if isinstance(var, tk.DoubleVar):
                uvar = self.params.get(key + '_unit')
                prefix = uvar.get() if uvar is not None else ''
                try:
                    value = float(var.get())
                    if not np.isfinite(value):
                        raise ValueError(f'{key} 必须为有限数值')
                except (ValueError, tk.TclError) as exc:
                    inactive_scalar = key in self._param_widgets and not self._scalar_parameter_active(key)
                    inactive_rcd = key in ('rcd_K', 'rcd_Kc', 'rcd_dC') and self._topo_key() not in ('FLYBACK', 'QR-FLYBACK')
                    inactive_rcd = inactive_rcd or (key=='rcd_K' and hasattr(self,'coupling_enabled')
                                                   and self.coupling_enabled.get() and self._coupling_supported())
                    if not (inactive_scalar or inactive_rcd):
                        widgets = self._param_widgets.get(key)
                        label = widgets[0].cget('text').strip(' *') if widgets else key
                        error = ValueError(f'{label}需要有效数值。')
                        if widgets:
                            error.input_widget = widgets[1]
                        raise error from exc
                    fallback = {'rcd_K': .95, 'rcd_Kc': 1.5, 'rcd_dC': .10}.get(key, DEFAULT_PARAMS.get(key))
                    value = fallback / self.units[prefix]
                cfg[key] = dict(v=value, u=prefix)
            else:
                try:
                    cfg[key] = dict(v=var.get(), u='')
                except Exception:
                    pass
        cfg['__version__'] = MANUAL_VERSION
        if getattr(self,'_auto_design_basis',None):
            cfg['__auto_design_basis'] = copy.deepcopy(self._auto_design_basis)
        if getattr(self, '_transformer_simulation', None):
            cfg['__transformer_simulation'] = copy.deepcopy(self._transformer_simulation)
        if getattr(self, '_joint_simulation', None):
            cfg['__joint_simulation'] = copy.deepcopy(self._joint_simulation)
        if getattr(self, '_pcb_link', None):
            cfg['__pcb_link'] = copy.deepcopy(self._pcb_link)
        if self._acceptance_evidence_reference:
            cfg['__acceptance_evidence'] = copy.deepcopy(self._acceptance_evidence_reference)
        cfg['mos_miller_curve']=__import__('copy').deepcopy(self._mos_miller_curve)
        cfg['mos_charge_curve']=__import__('copy').deepcopy(self._mos_charge_curve)
        cfg['diode_curves']=__import__('copy').deepcopy(self._diode_curves)
        cfg['device_curve_settings']=__import__('copy').deepcopy(self._device_curve_settings)
        if self._device_luts:
            cfg['device_luts']=copy.deepcopy(self._device_luts)
        cfg['component_management']=__import__('copy').deepcopy(self._component_management)
        cfg['spice_config']=__import__('copy').deepcopy(self._spice_config)
        cfg['llc_magnetic_config']=copy.deepcopy(self._llc_magnetic_config)
        cfg['cot_config']=copy.deepcopy(getattr(self,'_cot_config',{}))
        cfg['parasitic_config']=__import__('copy').deepcopy(self._parasitic_config)
        cfg['engineering_acceptance']=copy.deepcopy(self._engineering_acceptance)
        cfg['__tolerance'] = self._tolerance_panel.project_profile()
        cfg['external_limits'] = cfg['__tolerance'].pop('external_limits')
        cfg.update(self._capacitor_parameters())
        for key in ('Rd_diode','Rd_din','Rd_dout'):cfg[key]=dict(v=0.,u='')
        cfg['mos_manual_events']=self._manual_events_value(strict=False)
        cfg['__comp'] = self._comp_state()
        cfg.update(self._isolated_config())
        cfg.update(self._winding_config())
        cfg.update(self._custom_core_parameters())
        cfg['V_in'] = dict(v=self.get_param('V_in'), u='')
        return cfg

    def _comp_state(self):
        """Tab-8 compensator designer state for the config file: direction,
        topology, type-II flag and every entered RC value (value + unit)."""
        d = {'topo': self.comp_type.get(),
             'type2': bool(self.comp_type2.get()),
             'dir': self.comp_dir.get(),
             'vars': {}}
        if self._comp_key().startswith('tl431') and getattr(self, '_opto', None) is not None:
            d['opto'] = copy.deepcopy(self._opto)
        for key, var in self.comp_vars.items():
            if key.endswith('_unit'):
                continue
            try:
                u = self.comp_vars.get(key + '_unit')
                d['vars'][key] = {'v': float(var.get()),
                                  'u': (u.get() if u else '')}
            except Exception:
                pass
        return d

    def _apply_comp_state(self, st):
        """Restore the compensation designer state from a config dict (old configs
        without the __comp key are simply skipped)."""
        from compensation_report import network_key
        self._opto = copy.deepcopy(st.get('opto'))
        try:
            key=network_key(st.get('key') or st.get('topo'))
            self.comp_type.set(dict(self.COMP_TOPOS)[key])
        except ValueError:
            pass
        self.comp_type2.set(bool(st.get('type2', False)))
        self.comp_dir.set('rev' if st.get('dir') == 'rev' else 'fwd')
        self._on_comp_dir_change()          # rebuild inputs for dir + topo
        for key, d in (st.get('vars') or {}).items():
            if key not in self.comp_vars:
                continue                    # parts of another mode/topology
            try:
                self.comp_vars[key].set(float(d.get('v', 0.0)))
                uk = key + '_unit'
                if uk in self.comp_vars and d.get('u') is not None:
                    self.comp_vars[uk].set(str(d.get('u', '')))
            except Exception:
                pass

    def save_config(self):
        path = filedialog.asksaveasfilename(
            defaultextension='.json', filetypes=[('JSON config', '*.json')],
            title='保存电源参数配置 (Save parameter config)')
        if not path:
            return
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(self._config_dict(), f, ensure_ascii=False, indent=2)
            from pathlib import Path
            self._report_source_name = Path(path).stem
            if self._geometry_source is None:
                self._geometry_source=(Path(path).name,Path(path).read_bytes())
            self.status_var.set(f'配置已保存: {os.path.basename(path)}')
        except Exception as e:
            messagebox.showerror('Save config', str(e))

    def _export_report_ui(self):
        """Re-use a valid snapshot, or export after its asynchronous replacement."""
        from report_demo_ui import demo_enabled
        if demo_enabled(self.root):
            return self._export_report_demo()
        self._export_after_calculation = True
        if self._snapshot_valid:
            self._queue_report_efficiency_curve()
        else:
            self.request_update(preserve_export=True)

    def _queue_report_efficiency_curve(self):
        if not self._snapshot_valid or self._last is None or self._closing:
            self._export_after_calculation = False
            return
        try:
            request = dict(p=self._report_input_parameters(self._last['p']))
        except Exception as exc:
            self._export_after_calculation = False
            self.status_var.set('报告参数无效，请先检查评审目标和绕制设置。')
            messagebox.showerror('Export report', str(exc))
            return
        if str(self.cross_button.cget('state'))=='disabled':
            self._mark_cross_regulation_stale()
        self._calculation_worker.submit('report_input_range', request,
                                       _calculate_input_report, cache=True)
        if self._eff_curve_result is None:
            self._eff_curve_signature = None
            self._rendered_tabs.discard(self.nb.index(self.tab_eff))
        self.status_var.set('正在计算报告所需的输入工况。编辑设计会取消本次导出。')
        self._ensure_calculation_poll()

    def _report_input_parameters(self, parameters):
        """Freeze review targets/layout before preparing numerical report data."""
        report_params = dict(parameters)
        report_params.update(target_eta=self.params['target_eta'].get(),
                             fc_target=self.get_param('fc_target'),
                             pm_target=self.params['pm_target'].get())
        report_params['engineering_acceptance'] = copy.deepcopy(self._engineering_acceptance)
        report_params['external_limits'] = copy.deepcopy(self._tolerance_panel.external_limits)
        return report_params

    def _choose_design_report_path(self, report_title):
        from design_report_identity import report_file_stem
        report_filetype = tk.StringVar(value='Word 工程报告')
        path = filedialog.asksaveasfilename(
            defaultextension='.docx',
            filetypes=[('Word 工程报告', '*.docx'), ('Excel 模块对照报告', '*.xlsx'),
                       ('HTML 交互报告', '*.html'), ('Markdown 摘要', '*.md')],
            typevariable=report_filetype,
            initialfile=report_file_stem(report_title)+'.docx',
            title='导出设计报告 (Export design report)')
        if not path:
            return
        # Some save dialogs retain the initial .docx suffix across format changes.
        selected_suffix = {'Excel 模块对照报告':'.xlsx', 'HTML 交互报告':'.html',
                           'Markdown 摘要':'.md'}.get(report_filetype.get())
        if selected_suffix and os.path.splitext(path)[1].lower() in ('','.docx'):
            corrected = os.path.splitext(path)[0]+selected_suffix
            if os.path.exists(corrected) and not messagebox.askyesno(
                    '确认覆盖',f'文件已存在，是否覆盖？\n\n{corrected}',parent=self.root):
                return
            path = corrected
        suffix = os.path.splitext(path)[1].lower()
        return path if suffix in ('.docx', '.xlsx', '.html', '.htm', '.md') else path + '.docx'

    def _export_report_demo(self):
        import multiprocessing
        from design_report_identity import design_report_title
        from desktop_design_report import run_design_report
        from report_demo_ui import begin_demo

        if getattr(self, '_demo_report_job', None) is not None:
            self.status_var.set('当前设计报告正在生成。')
            return
        try:
            parameters = self.get_params()
            parameters.update(self._rcd_parameters())
            parameters = self._report_input_parameters(parameters)
            name = getattr(self, 'power_supply_name', None) or getattr(self, '_report_source_name', None)
            title = design_report_title(parameters, name)
            path = self._choose_design_report_path(title)
            if not path:
                return
            request = dict(parameters=parameters, name=name, title=title, path=os.path.abspath(path),
                           evidence=self._acceptance_get_spice_evidence(), compensation_state=self._comp_state(),
                           mos_real_time=self.mos_real_time.get(), tolerance_result=self._tolerance_panel.current_result(parameters))
        except (ValueError, OSError, tk.TclError) as error:
            messagebox.showerror('导出设计报告', str(error), parent=self.root)
            return
        ctx = multiprocessing.get_context('spawn')
        stop, events = ctx.Event(), ctx.Queue()
        demo = begin_demo(self.root, 'design', title, cancel=stop.set)
        if demo is None:
            events.close()
            return
        job = ctx.Process(target=run_design_report, args=(request, events, stop), daemon=True)
        try:
            job.start()
        except Exception as error:
            events.close()
            demo.finish('failed', str(error))
            return
        self._demo_report_job = job
        self._demo_report_stop = stop
        self.status_var.set('演示模式 · 正在按当前输入计算并导出设计报告。')

        def poll():
            final = None
            for _ in range(100):
                try:
                    kind, value = events.get_nowait()
                except queue.Empty:
                    break
                if kind == 'progress':
                    demo.post(**value)
                else:
                    final = (kind, value)
                    break
            if final is None and (job.is_alive() or not events.empty()):
                self.root.after(90, poll)
                return
            self._demo_report_job = self._demo_report_stop = None
            job.join(timeout=.05)
            events.close()
            kind, value = final or ('error', '报告进程提前退出。')
            if kind == 'done':
                state = 'partial' if value['incomplete'] else 'complete'
                label = '设计报告已保存，部分工况待复核。' if value['incomplete'] else '设计报告已生成。'
                demo.finish(state, label, value['path'])
            else:
                label = str(value)
                demo.finish('cancelled' if kind == 'cancelled' else 'failed', label)
            if not self._closing:
                self.status_var.set(label)

        self.root.after(90, poll)

    def export_report(self, recompute=True, efficiency_curve=None, range_result=None):
        """Export both endpoints from one prepared calculation."""
        if (recompute and not self.update_all()) or not self._snapshot_valid:
            messagebox.showerror('Export report', '当前设计尚未成功计算，请先检查输入参数。')
            return
        from design_report_identity import design_report_title
        power_supply_name = getattr(self, 'power_supply_name', None) or getattr(self, '_report_source_name', None)
        report_spec = range_result['base_spec'] if range_result is not None else self._last['p']
        report_title = design_report_title(report_spec, power_supply_name)
        path = self._choose_design_report_path(report_title)
        if not path:
            return
        try:
            L = self._last
            # Review targets share the design snapshot; keep the export copy
            # independent of the cached numerical results.
            report_params = self._report_input_parameters(L['p'])
            self.root.configure(cursor='watch')
            self.status_var.set('输入工况已算完，正在生成报告图表与排版。')
            self.root.update_idletasks()
            if range_result is None:
                # Explicit synchronous API/batch callers retain their behavior;
                # all GUI buttons prepare this data through the worker first.
                range_result = _calculate_input_report(dict(p=report_params), lambda: False)
            range_result = dict(range_result, power_supply_name=power_supply_name,
                base_spec=dict(range_result['base_spec'], external_limits=copy.deepcopy(self._tolerance_panel.external_limits)),
                engineering_acceptance_evidence=self._acceptance_get_spice_evidence())
            for case in range_result['cases']:
                if case.get('p') is not None:
                    changed = [key for key in ('target_eta', 'fc_target', 'pm_target', 'winding_config')
                               if key in report_params and case['p'].get(key) != report_params[key]]
                    if changed:
                        raise ValueError('报告准备后评审目标或绕制设置已变化，请重新导出：'+', '.join(changed))
            is_markdown = os.path.splitext(path)[1].lower() == '.md'
            tolerance_panel = getattr(self, '_tolerance_panel', None)
            tolerance = tolerance_panel.current_result(report_params) if tolerance_panel is not None and not is_markdown else None
            result = write_design_report(path, range_result, report_title,
                compensation_state=self._comp_state(), mos_real_time=self.mos_real_time.get(), tolerance_result=tolerance)
            if not is_markdown:
                format_name = result['format_name']
                failures = result['failed_cases']
                failure_count = len(failures) if isinstance(failures, (list, tuple)) else failures
                displayed = result.get('displayed_case_count', len(range_result['cases']))
                extra = ''
                if format_name == 'Excel':
                    extra = f"{result['sheet_count']} 个工作表。\n"
                elif format_name == 'HTML':
                    extra = f"{result['chart_count']} 项可交互曲线。双击 HTML 文件离线查看。\n"
                cross = range_result.get('cross_regulation')
                if cross:
                    extra += (f"交叉调整率：{cross.get('successful_cases',0)} / {cross.get('total_cases',0)} 个负载角点有效。\n"
                              if cross.get('supported') else '交叉调整率：当前模型不支持，报告已列出原因。\n')
                messagebox.showinfo(f'{format_name} 设计报告',
                    f"报告展示 {displayed} 个输入工况，{failure_count} 个工况失败。\n"
                    + extra +
                    f"共 {result['figure_count']} 张图表、{result['check_count']} 项核查。"
                    f"{'报告不完整，请查看失败工况。' if result['incomplete'] else '请查看总览对比与各工况详情。'}\n\n{path}")
            self.status_var.set(f'设计报告已导出: {os.path.basename(path)}')
        except Exception as e:
            messagebox.showerror('Export report', str(e))
        finally:
            self.root.configure(cursor='')

    def _apply_config(self, cfg):
        """Apply a loaded config dict (value + unit) to the UI parameters."""
        was_building = self._building
        self._building = True
        try:
            self._load_config_values(cfg)
        finally:
            self._building = was_building
        if not was_building:
            self.on_topology_change(reset_target=False)
            self.schedule_update()
        if hasattr(self,'llc_mag_editor'):
            self.llc_mag_editor.remember_layout()
        self._design_load_revision = getattr(self, '_design_load_revision', 0) + 1

    def _load_config_values(self, cfg):
        cfg = dict(cfg)
        from tolerance_ui import normalize_profile
        tolerance_profile = normalize_profile(cfg.get('__tolerance'))
        if 'external_limits' in cfg:
            tolerance_profile['external_limits'] = copy.deepcopy(cfg['external_limits'])
        from inductor_selection import DEFAULTS as INDUCTOR_DEFAULTS
        for key, default in INDUCTOR_DEFAULTS.items():
            cfg.setdefault(key, default)
        from llc_settings import DEFAULTS as LLC_DEFAULTS
        for key, default in LLC_DEFAULTS.items():
            cfg.setdefault(key, default)
        from component_management import normalize_management
        component_data = normalize_management(cfg.get('component_management'))
        from engineering_acceptance import normalize as normalize_acceptance
        acceptance_data = normalize_acceptance(cfg.get('engineering_acceptance'))
        from acceptance_evidence_io import normalize_reference
        acceptance_reference = normalize_reference(cfg.get('__acceptance_evidence'))
        from config_io import decode_config
        from cot_settings import active as cot_active, validate as validate_cot
        spice_context = decode_config({key: cfg.get(key, DEFAULT_PARAMS[key])
                                      for key in ('topology', 'control_mode', 'buck_phases', 'f_sw')})
        if spice_context['topology'] == 'LLC':
            from llc_magnetic_model import magnetic_model
            for key in ('Np','Ns'):
                cfg.setdefault(key,0.)
            magnetic_model(dict(DEFAULT_PARAMS, **decode_config(cfg)))
        if spice_context['topology'] == 'BUCK':
            spice_context['buck_phases'] = validate_cot(spice_context)
        if cot_active(spice_context):
            from cot_settings import configuration as cot_configuration
            cot_data = cot_configuration(dict(spice_context,cot_config=cfg.get('cot_config') or {}))
            if 'phase_parameters' not in (cfg.get('cot_config') or {}):
                cot_data.pop('phase_parameters',None)
            from cot_buck_spice import normalize_cot_settings
            spice_data = normalize_cot_settings(cfg.get('spice_config'), spice_context['f_sw'])
        else:
            cot_data = copy.deepcopy(cfg.get('cot_config') or {})
            from spice_export import normalize_settings
            spice_data = normalize_settings(cfg.get('spice_config'))
        if 'control_mode' not in cfg:
            from nonisolated import PROFILES
            reference = PROFILES.get(spice_data.get('niso_profile'), {})
            cfg['control_mode'] = reference.get('mode', DEFAULT_PARAMS['control_mode'])
        from parasitics import normalize as normalize_parasitics
        parasitic_data = normalize_parasitics(cfg['parasitic_config']) if cfg.get('parasitic_config') else {}
        # A missing transfer parameter means legacy fixed plateaus, never
        # the gfs left over from the previously opened device/configuration.
        cfg.setdefault('gfs', dict(v=0., u=''))
        for key, default in (('buck_phases', 1), ('cot_ton_s', 0.), ('cot_min_off_s', 0.),
                             ('cot_kp_hz', 0.), ('cot_ki_hz_per_s', 0.)):
            cfg.setdefault(key, DEFAULT_PARAMS.get(key, default))
        from device_curve_sources import validate_settings
        source_settings=validate_settings(cfg.get('device_curve_settings',{}))
        from device_lut import validate_bank as validate_luts
        table_data=validate_luts(cfg.get('device_luts',{}))
        cfg.setdefault('mos_miller_mode',dict(v='auto',u=''))
        curve_mode=decode_config({'mos_miller_mode':cfg['mos_miller_mode']})['mos_miller_mode']
        if curve_mode not in ('auto','manual','curve','gfs'):raise ValueError('未知 MOS 平台来源')
        from mos_curves import validate_curve
        curve_data=validate_curve(cfg['mos_miller_curve']) if cfg.get('mos_miller_curve') else {}
        if not source_settings and curve_mode=='curve' and not curve_data:raise ValueError('曲线模式缺少 MOS 曲线数据')
        cfg.setdefault('mos_charge_mode',dict(v='manual',u=''))
        charge_mode=decode_config({'mos_charge_mode':cfg['mos_charge_mode']})['mos_charge_mode']
        if charge_mode not in ('manual','curve'):raise ValueError('未知栅电荷来源')
        from mos_gate_charge import validate_charge
        charge_data=validate_charge(cfg['mos_charge_curve']) if cfg.get('mos_charge_curve') else {}
        from diode_curves import validate_bank
        diode_data=validate_bank(cfg.get('diode_curves',{}))
        if not source_settings and charge_mode=='curve' and not charge_data:raise ValueError('栅电荷模式缺少 Vgs–Qg 曲线')
        gate_gfs = decode_config({'gfs': cfg['gfs']})['gfs']
        if curve_mode in ('auto','gfs') and (isinstance(gate_gfs, bool) or not isinstance(gate_gfs, (int, float)) or not np.isfinite(gate_gfs) or gate_gfs < 0):
            raise ValueError('MOS 有效跨导 gfs 必须为有限非负数，0 为固定平台模式')
        cfg.setdefault('mos_curve_vds',dict(v=0.,u=''))
        # Legacy files used a single input voltage. Preserve it as a fixed range.
        if 'V_in_min' not in cfg and 'V_in_max' not in cfg:
            old = cfg.get('V_in', dict(v=DEFAULT_PARAMS['V_in'], u=''))
            cfg.update(V_in_min=old, V_in_max=old, input_voltage_case='min')
        elif 'V_in_min' not in cfg:
            cfg['V_in_min'] = cfg['V_in_max']
        elif 'V_in_max' not in cfg:
            cfg['V_in_max'] = cfg['V_in_min']
        cfg.setdefault('input_voltage_case', 'min')
        # Validate component groups before replacing any part of the open design.
        from capacitor_banks import bank
        from winding_layout import validate_winding_config
        candidate = dict(DEFAULT_PARAMS, **decode_config(cfg))
        rails, coupling = self._prepare_isolated_outputs(candidate)
        capacitors = {side: bank(candidate, side) for side in self._cap_editors}
        winding = validate_winding_config(cfg.get('winding_config'))
        cores = self._prepare_custom_cores(candidate)
        events = self._prepare_manual_events(candidate)
        compensation = cfg.get('__comp')
        if not isinstance(compensation, dict):
            compensation = dict(topo='opamp3')
        if not isinstance(compensation.get('vars') or {}, dict):
            raise ValueError('补偿网络参数须为参数映射。')

        self._geometry_source=None
        self._mos_miller_curve=curve_data
        self._mos_charge_curve=charge_data
        self._diode_curves=diode_data
        self._device_curve_settings=source_settings
        self._device_luts=table_data
        self._component_management=component_data
        self._engineering_acceptance=acceptance_data
        self._acceptance_range_result=None
        self._acceptance_evidence_reference=acceptance_reference
        self._acceptance_evidence_cache=None
        self._spice_config=spice_data
        self._cot_config=cot_data
        self._llc_magnetic_config=copy.deepcopy(cfg.get('llc_magnetic_config') or {})
        if hasattr(self,'llc_mag_editor'):
            self.llc_mag_editor.measured_layout=None
        self._parasitic_config=parasitic_data
        self._pcb_link=copy.deepcopy(cfg['__pcb_link']) if isinstance(cfg.get('__pcb_link'),dict) else {}
        self._auto_design_basis=copy.deepcopy(cfg.get('__auto_design_basis'))
        self._transformer_simulation = copy.deepcopy(cfg.get('__transformer_simulation'))
        self._joint_simulation = copy.deepcopy(cfg.get('__joint_simulation'))
        if hasattr(self, 'topology_view'):
            self._precision_panel.pending()
            self._precision_panel.current = None
            self._precision_panel.reset()
            self._shown_precision_page = 'grades'
            self._precision_page.set('grades')
            if self._bom_scroll is not None:
                self._bom_scroll.destroy()
                self._bom_editor = self._bom_scroll = None
            self._rendered_tabs.discard(self.nb.index(self.tab_bom))
            self._topology_ref = None
            self.topology_rows.clear()
            self._topology_links.set_rows([])
            self.topology_view.clear()
            self.topology_selection.set('点击图中的器件或位号定位参数。')
        self._set_manual_events(events)
        for key, data in cores.items():
            self._custom_core_vars[key].set(data)
        self._set_winding_config(winding)
        self._load_isolated_config(candidate, rails, coupling)
        self._param_auto_saved.clear()
        self.params['controller_type'].set('auto')
        for k, d in cfg.items():
            if k in ('K','Kc','dC'): k='rcd_'+k
            if k == 'V_in':
                continue  # derived from the canonical range and selected case
            if k == '__version__' or k not in self.params:
                continue
            var = self.params[k]
            try:
                if not isinstance(d,dict):
                    if isinstance(var,tk.DoubleVar) and k+'_unit' in self.params:
                        self.set_param(k,float(d))
                    else: var.set(d)
                    continue
                u = str(d.get('u', ''))
                if isinstance(var, tk.DoubleVar):
                    var.set(float(d['v'] if 'v' in d else var.get()))
                    uk = k + '_unit'
                    if uk in self.params:
                        self.params[uk].set(u)
                else:
                    var.set(d['v'] if 'v' in d else var.get())
            except Exception:
                pass
        self._apply_comp_state(compensation)
        self.params['controller_type'].set(normalize_controller_type(self.params['controller_type'].get()))
        self._sync_curve_source_params()
        for side, values in capacitors.items():
            self._cap_editors[side].load(values)
            self._cap_bank_active[side] = candidate.get(side+'_capacitors') is not None
        if self._topo_key() not in TOPOLOGIES:
            self.params['topology'].set(TOPO_LABEL['BUCK'])
        self._sync_buck_control_mode()
        # Loading may trigger view traces before all new values are assigned.
        # Rebuild hand-input caches solely from this configuration's final data.
        self._param_auto_saved.clear()
        self._tolerance_panel.load_project_profile(tolerance_profile)

    def load_config(self):
        path = filedialog.askopenfilename(
            filetypes=[('JSON config', '*.json')],
            title='打开电源参数配置 (Load parameter config)')
        if not path:
            return
        try:
            from pathlib import Path
            raw=Path(path).read_bytes()
            cfg=json.loads(raw.decode('utf-8-sig'))
            self._apply_config(cfg)
            self._last_design_backup=None
            self._report_source_name = Path(path).stem
            self._geometry_source=(Path(path).name,raw)
            self.status_var.set(f'配置已加载: {os.path.basename(path)}')
        except Exception as e:
            messagebox.showerror('Load config', str(e))

    def load_forward_example(self):
        path = resource_path(os.path.join('examples', '40W_ACF_FORWARD.json'))
        try:
            with open(path, encoding='utf-8') as f:
                self._apply_config(json.load(f))
                self._last_design_backup=None
            self._report_source_name = None
            self.request_update()
            self.status_var.set('已加载 40W 有源钳位正激: 30V → 30V, 250kHz；L 为独立输出电感')
        except Exception as e:
            messagebox.showerror('正激示例', str(e))

    # ------------------------------------------------------------ help dialogs
    def show_flow(self):
        flow = (
            '设计流程 (Design flow, 参照参考书 Erickson ch.2~12)\n'
            '────────────────────────────────────────\n'
            '① 拓扑示意\n'
            '   选择拓扑 → 核对连接、器件位号与当前参数\n'
            '② 器件 BOM 与规格\n'
            '   按位号编辑厂家、型号、封装及额定值，查看降额结果\n'
            '③ 功率级 & 波形  (ch.2/3)\n'
            '   填规格与 L/C/匝比 → 核对 CCM/DCM、占空比、\n'
            '   器件电流、输出纹波以及 Q1 的 t1–t8 开通 / 关断图\n'
            '④ 器件应力  (ch.4)\n'
            '   核对 MOSFET/二极管 Vds/Vr、Id/If 应力与损耗,\n'
            '   按 ≥1.2~1.5 倍裕量选型\n'
            '⑤ 磁件设计  (ch.10~12)\n'
            '   选磁芯/匝数/气隙/线径; 校核 Bpk < Bsat (饱和裕量)\n'
            '   变压器 ΔT = P×Ri-a，独立电感 ΔT = P/(h·A)\n'
            '⑥ 环路设计  (ch.8/9)\n'
            '   设定 fc≈fsw/10、PM≈60° → K因子自动整定;\n'
            '   核对 PM/GM/穿越频率, 注意 Boost/反激 RHP 零点\n'
            '⑦ 效率 & 优化  (ch.3)\n'
            '   损耗分解、效率与负载曲线，效率仅作参考\n'
            '⑧ 电容纹波  ⑨ RCD / 有源钳位  ⑩ 补偿参数\n'
            '⑪ 硬件容差边界与分布评估  ⑫ 工程验证与验收\n'
            '\n公式说明和入门教程见“帮助”菜单。')
        tk.messagebox.showinfo('设计流程 (Design Flow)', flow)

    def open_calculation_reference(self):
        """Open the shipped calculation reference with the user's DOCX app."""
        self._open_help_document('计算方法与公式说明.docx', '计算说明')

    def open_design_tutorial(self):
        """Open the separate worked-example tutorial without regenerating it."""
        self._open_help_document('多路反激电源设计入门教程.docx', '入门教程')

    def open_switching_power_supply_guide(self):
        self._open_help_document('开关电源介绍与计算方法.docx', '开关电源介绍与计算方法')

    def open_initial_design(self):
        from initial_design_ui import show
        return show(self)

    def _remember_design(self):
        self._last_design_backup=copy.deepcopy((self._config_dict(),getattr(self,'_geometry_source',None),
                                               getattr(self,'_report_source_name',None)))

    def restore_previous_design(self):
        backup=getattr(self,'_last_design_backup',None)
        if backup is None:
            self.status_var.set('此单元没有可撤回的初版或示例。')
            return
        if not messagebox.askyesno('撤回初版或示例','恢复采用前的参数？采用后对当前单元的修改也会撤回。',parent=self.root):
            return
        self._apply_config(copy.deepcopy(backup[0]))
        self._geometry_source,self._report_source_name=backup[1:]
        self._last_design_backup=None
        self.request_update()
        self.status_var.set('已恢复采用前的单元参数。')

    def open_auto_design_basis(self):
        from design_engine.sizing_basis import DOCUMENT
        self._open_help_document(DOCUMENT, '自动计算参数依据')

    def _open_help_document(self, name, title):
        open_word(name, title, getattr(self, 'root', None))

    def open_book(self):
        # search the exe folder, the PyInstaller bundle, then the source tree
        cand = [os.path.join(os.path.dirname(sys.executable), '参考资料',
                             'fundamentals of power electronics.pdf'),
                resource_path(os.path.join('参考资料',
                                           'fundamentals of power electronics.pdf')),
                os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             '参考资料', 'fundamentals of power electronics.pdf')]
        path = next((p for p in cand if os.path.isfile(p)), None)
        if path is None:
            tk.messagebox.showinfo('参考书',
                                   '未找到参考书 PDF (fundamentals of power '
                                   'electronics.pdf)。把 参考资料/ 文件夹放到 exe 同目录即可。')
            return
        try:
            os.startfile(path)
        except Exception as e:
            tk.messagebox.showinfo('参考书', f'无法打开: {e}')

    def show_manual(self):
        return show_manual(self.root)

    def show_about(self):
        tk.messagebox.showinfo(
            'About (关于)',
            'Switching Power Supply Design & Loop Analyzer\n'
            '开关电源设计与环路分析工具\n\n'
            f'维护者 {AUTHOR}\n{GITHUB_URL}\n\n'
            f'Version: {APP_VERSION} (参考书: Fundamentals of Power Electronics, '
            f'Erickson & Maksimović)\n'
            'Topologies: Buck / Boost / Buck-Boost / Flyback / QR-Flyback / ACF-Forward\n'
            '拓扑: 降压 / 升压 / 升降压 / 反激 / 准谐振反激 / 有源钳位正激\n\n'
            '设计检查: 电容纹波电流 / 器件应力 / 磁件饱和与温升 / 环路稳定\n'
            '帮助 → 计算方法与公式说明 / 开关电源介绍与计算方法 / 多路反激电源设计入门教程 / 自动计算参数依据')

    # ------------------------------------------------------------ param panel
    def _add_section(self, parent, title):
        import re
        match = re.search(r'\(([^()]+)\)', title)
        title = match[1] if match else title
        container = ttk.Frame(parent)
        container.pack(fill='x', pady=(0, 9))
        header = ttk.Label(container, text='▼ '+title, style='WorkspaceSection.TLabel',
                           padding=(9, 6), takefocus=True, cursor='hand2')
        header.pack(fill='x')
        f = ttk.Frame(container, padding=6, relief='solid', borderwidth=1)
        f.pack(fill='x')
        f._section_container, f._section_header, f._section_title = container, header, title
        header.bind('<Button-1>', lambda _e: self._fold_section(f))
        header.bind('<Return>', lambda _e: self._fold_section(f))
        header.bind('<space>', lambda _e: self._fold_section(f))
        Tooltip(header, '点击标题折叠 / 展开；搜索会临时展开匹配内容。')
        return f

    def _param_row(self, parent, row, key, label, units):
        return ParameterPanelUI._param_row(self, parent, row, key, label, units)

    def _build_param_panel(self, parent):
        return ParameterPanelUI._build_param_panel(self, parent, PARAM_SPECS, TOPO_LABEL, CTRL_LABEL)

    def on_material_change(self):
        m = self.mat_combo.get()
        if m in mag.STEINMETZ_MATERIALS:
            d = mag.STEINMETZ_MATERIALS[m]
            self.params['k_core'].set(d['k'])
            self.params['a_core'].set(d['a'])
            self.params['b_core'].set(d['b'])

    def on_core_shape_change(self):
        """First level of the core picker: shape -> refresh the model list."""
        shape = self.params['core_shape'].get()
        models = (['auto'] + mag.core_model_list(shape)
                  if shape != 'auto' else ['auto'] + list(mag.CORE_DB.keys()))
        models.insert(1,mag.CUSTOM_CORE)
        self.core_combo.configure(values=models)
        if self.params['core_choice'].get() not in models:
            self.params['core_choice'].set('auto')

    def on_core_model_change(self):
        """Second level: keep the shape consistent with a chosen model."""
        model = self.params['core_choice'].get()
        if model == 'auto':
            return
        for sh, models in mag.CORE_SHAPES.items():
            if model in models:
                self.params['core_shape'].set(sh)
                break

    def on_topology_change(self, reset_target=True):
        if self._building:
            return
        topo = self._topo_key()
        self._sync_buck_control_mode()
        self._update_controller_note()
        # default tuning target: fsw/10
        try:
            fs = self.get_param('f_sw')
        except (ValueError, tk.TclError):
            fs = 0  # keep the previous target while an edit is incomplete
        if fs > 0 and reset_target:
            fc = fs/10
            if topo == 'LLC':
                fc = min(1000., fs/40)
            if topo == 'ACF-FORWARD':
                try:
                    fc = compute_operating_point(self.get_params())['fc_recommended_max']
                except (ValueError, tk.TclError):
                    pass
            self.set_param('fc_target', fc)
        # Parameter filtering owns section visibility/order, including the
        # forward-only group while a search hides neighbouring sections.
        self._sync_topology_pages()
        self.guide_rcd.configure(text=(
            '波形显示低侧钳位复位和励磁电流。参数见左侧「功率级与钳位」。'
            if topo == 'ACF-FORWARD' else
            '波形显示原边漏感尖峰和钳位电容电压。参数见左侧「功率级与钳位」。'))
        # step guides
        self.guide_power.configure(text=STEP_GUIDE[0])
        self.guide_stress.configure(text=STEP_GUIDE[1])
        self.guide_mag.configure(text=STEP_GUIDE[2])
        self.guide_loop.configure(text=STEP_GUIDE[3])
        self._filter_params()

    def _sync_topology_pages(self):
        """Hide incompatible pages without changing their lazy-render indexes."""
        if not hasattr(self, 'tab_comp'):
            return
        topo = self._topo_key()
        if hasattr(self, 'llc_mag_editor'):
            if topo == 'LLC':
                if not self.llc_mag_editor.winfo_manager():
                    self.llc_mag_editor.pack(fill='x', before=self.mag_conclusion_label)
                self.llc_mag_editor.sync()
            else:
                self.llc_mag_editor.pack_forget()
            winding_supported = topo in ('FLYBACK', 'QR-FLYBACK', 'ACF-FORWARD', 'LLC')
            if not winding_supported and self.mag_nb.select() == str(self.tab_mag_winding):
                self.mag_nb.select(self.tab_mag_design)
            self.mag_nb.tab(self.tab_mag_winding,
                            state='normal' if winding_supported else 'hidden')
            if winding_supported:
                self.mag_preview_button.pack(side='right', padx=5)
            else:
                self.mag_preview_button.pack_forget()
        pfm = bool(self._psr_active() and self._snapshot_valid and self._last
                   and self._last['p'].get('feedback_mode') == 'PSR-MP6005'
                   and self._last['op'].get('regulation_region') == 'PFM-estimate')
        states = {
            self.tab_rcd: topo in ('FLYBACK', 'QR-FLYBACK', 'ACF-FORWARD'),
            self.tab_comp: not (self._psr_active() or self._cot_active()),
            self.tab_loop: not pfm,
        }
        navigation_changed = False
        selected = self.nb.select()
        if selected and any(str(tab) == selected and not shown for tab, shown in states.items()):
            self.nb.select(self.tab_topology)
        for tab, shown in states.items():
            state = 'normal' if shown else 'hidden'
            if self.nb.tab(tab, 'state') != state:
                self.nb.tab(tab, state=state)
                navigation_changed = True
        clamp_title = ' ⑨ 有源钳位 ' if topo == 'ACF-FORWARD' else ' ⑨ RCD钳位 '
        if self.nb.tab(self.tab_rcd, 'text') != clamp_title:
            self.nb.tab(self.tab_rcd, text=clamp_title)
            navigation_changed = True
        if navigation_changed:
            self._layout_result_navigation()
        if hasattr(self, '_comp_selector'):
            self._sync_compensation_editor(topo == 'LLC')
        if hasattr(self, 'loop_tune_frame'):
            cot = self._cot_active()
            pi = cot or topo == 'LLC'
            self.comp_picker_button.configure(state='disabled' if pi or self._psr_active() else 'normal')
            guide = STEP_GUIDE[3]
            title = 'Venable K 因子自动整定'
            if cot:
                guide, title = 'COT 外环按当前工况计算功率级、PI 补偿和回路增益。', 'COT PI 自动整定'
            if topo == 'LLC':
                guide, title = 'LLC 外环采用周期事件线性化模型。可查看频率响应和负载阶跃。', 'LLC PI 自动整定'
            self.guide_loop.configure(text=guide)
            self.loop_tune_frame.configure(text=title)
            self.tune_type_label.configure(text='模型' if pi else '类型')
            self.tune_type_combo.configure(textvariable=self.cot_tune_type if pi else self.tune_type,
                                           state='disabled' if pi else 'readonly')
        self._sync_inline_output_context()

    def _rcd_parameters(self):
        if self._topo_key() in ('FLYBACK', 'QR-FLYBACK'):
            matrix = bool(hasattr(self,'coupling_enabled') and self.coupling_enabled.get()
                          and self._topo_key()=='FLYBACK' and self._effective_feedback_mode()=='SSR')
            return dict(K=.95 if matrix else float(self.rcd_K.get()), Kc=float(self.rcd_Kc.get()),
                        dC=min(max(float(self.rcd_dC.get()), 0.0), 1.0))
        return dict(K=0.95, Kc=1.5, dC=0.10)

    # ------------------------------------------------------------ actions
    def schedule_update(self):
        if self._building or self._closing:
            return
        self._cancel_pi()
        self._calculation_worker.invalidate()
        self._export_after_calculation = False
        if self._snapshot_valid:
            self._set_result_states('待计算 · 参数已更新')
        self._snapshot_valid = False
        self._update_readings('待计算')
        if self._bom_editor is not None:
            self._bom_editor.mark_stale()
        self._refresh_param_summaries()
        self._sync_device_curve_controls()
        self._mark_winding_stale()
        self._mark_transformer_readouts_stale()
        self._mark_cross_regulation_stale()
        self._mark_mos_gate_stale()
        self._eff_curve_signature = None
        self._eff_curve_result = None
        self._loop_result = None
        self._loop_signature = None
        self._loop_error = None
        self._loop_models = None
        self._loop_tune_pending = None
        for var in getattr(self, 'margin_info', {}).values():
            var.set('环路: 待计算')
        self._invalidate_tolerance_result()
        if self.update_timer is not None:
            self.root.after_cancel(self.update_timer)
        # The coupled solver is substantially more costly than the nominal
        # analytical model; a longer debounce coalesces an entire edit gesture.
        heavy = bool(hasattr(self, 'coupling_enabled') and self.coupling_enabled.get()
                     and self._coupling_supported())
        self.update_timer = self.root.after(700 if heavy else self.update_delay,
                                            self.request_update)

    def _calculation_window_destroyed(self, event):
        if event.widget is self.container:
            self._cancel_pi(close=True)
            self._calculation_worker.close()

    def _ensure_calculation_poll(self):
        if self._calculation_poll_job is None and not self._closing:
            self._calculation_poll_job = self.root.after(50, self._poll_calculations)

    def request_update(self, *, preserve_export=False):
        """UI entry: Tk reads inputs; the numerical worker never sees widgets."""
        if self._closing:
            return False
        ready_job = getattr(self, '_design_ready_job', None)
        if ready_job is not None:
            self.root.after_cancel(ready_job)
            self._design_ready_job = None
        self._mark_cross_regulation_stale()
        self._mark_mos_gate_stale()
        if not preserve_export:
            self._export_after_calculation = False
        if self.update_timer is not None:
            self.root.after_cancel(self.update_timer)
            self.update_timer = None
        try:
            p = self.get_params()
            p.update(self._rcd_parameters())
            self._snapshot_valid = False
            self._precision_panel.pending('计算中 · 正在更新器件模型')
            self._update_readings('计算中…')
            if self._bom_editor is not None:
                self._bom_editor.mark_stale()
            self._mark_winding_stale()
            worker = self._calculation_worker
            import threading
            ready = threading.Event()
            if self._param_layout_job is not None:
                # Finish the current input-panel reflow before a CPU-heavy
                # worker competes with thousands of Tcl geometry callbacks.
                # Never run update()/update_idletasks() recursively here.
                def allow_calculation():
                    self._design_ready_job = None
                    ready.set()
                def after_layout():
                    self._design_ready_job = self.root.after(40, allow_calculation)
                self._design_ready_job = self.root.after_idle(after_layout)
            else:
                ready.set()

            def calculate(snapshot, cancelled):
                while not ready.wait(.02):
                    if cancelled():
                        raise CalculationCancelled()
                return worker.calculate_design(snapshot, cancelled)

            self._calculation_worker.submit('design', p,
                calculate, cache=True)
            self.status_var.set('正在计算当前设计。')
            self._ensure_calculation_poll()
            return True
        except Exception as error:
            self._calculation_worker.invalidate()
            self._show_calculation_error(error)
            self._export_after_calculation = False
            return False

    def _poll_calculations(self):
        self._calculation_poll_job = None
        if self._closing:
            return
        try:
            self._drain_cross_progress()
            while True:
                result = self._calculation_worker.results.get_nowait()
                if not self._calculation_worker.is_current(result.generation):
                    continue
                if result.kind == 'design':
                    if result.error is not None:
                        self._show_calculation_error(result.error)
                        self._export_after_calculation = False
                        continue
                    self._publish_design(result.parameters, result.value['res'],
                                         calculation_params=result.value['p'])
                    if self._export_after_calculation:
                        self._queue_report_efficiency_curve()
                elif result.kind == 'acceptance_endpoints':
                    from engineering_acceptance import input_fingerprint
                    if result.error is not None:
                        self.status_var.set('验收两端计算失败：'+str(result.error))
                    elif input_fingerprint(result.parameters['p']) == input_fingerprint(self._current_spec()):
                        self._acceptance_range_result = result.value
                        self.status_var.set('验收两端计算已更新；仿真和实测仍按各自证据判定。')
                    if hasattr(self, 'acceptance_panel'):
                        self.acceptance_panel.refresh()
                        if result.error is not None:
                            self.acceptance_panel.message.set('两端校核失败。'+str(result.error))
                elif result.kind == 'report_input_range':
                    if not self._export_after_calculation:
                        continue
                    self._export_after_calculation = False
                    self._rendered_tabs.discard(self.nb.index(self.tab_eff))
                    if not self._snapshot_valid or self._last is None or result.parameters['p'] != self._last['p']:
                        continue
                    if result.error is not None:
                        self.status_var.set(f'两端报告数据计算失败: {result.error}')
                        continue
                    def export_when_current(job=result):
                        if (not self._closing and self._snapshot_valid
                                and self._calculation_worker.is_current(job.generation)
                                and self._last is not None and job.parameters['p'] == self._last['p']):
                            self.export_report(recompute=False, range_result=job.value)
                    self.root.after_idle(export_when_current)
                elif result.kind == 'efficiency':
                    if not self._snapshot_valid or self._last is None:
                        continue
                    if parameter_signature(result.parameters) != parameter_signature(self._last.get('calculation_params', self._last['p'])):
                        continue
                    if result.error is not None:
                        self._eff_curve_result = dict(error=str(result.error))
                    else:
                        self._eff_curve_result = result.value
                    self._render_efficiency_curve()
                    _draw_canvas(self.canvas_loss)
                elif result.kind == 'coupled_loop':
                    self._finish_coupled_loop(result)
                elif result.kind == 'cross_regulation':
                    self._finish_cross_regulation(result)
        except queue.Empty:
            pass
        except Exception as error:
            # A plotting/presentation failure must not kill the job poller.
            self.status_var.set(f'显示计算结果: {error}')
        if self._calculation_worker.busy or not self._calculation_worker.results.empty():
            self._ensure_calculation_poll()

    def _tab_updaters(self):
        """Zero-arg refreshers in notebook order, reading the latest design."""
        L = self._last
        engine_p = L.get('calculation_params', L['p'])
        return (
            lambda: self._update_topology(L['op'], engine_p),
            self._refresh_components,
            lambda: self._update_power(L['op'], L['wf'], L['res'], engine_p),
            lambda: self._update_stress(L['op'], L['res']),
            lambda: self._update_mag(L['op'], engine_p, L['res'], L['wf']),
            lambda: self._update_loop(L['p']),
            self._refresh_cross_inputs,
            lambda: self._update_eff(L['op'], engine_p, L['res']),
            lambda: self._update_cap(L['op'], engine_p, L['res']),
            lambda: self._update_rcd(L['op'], engine_p),
            lambda: self._update_comp(L['op'], engine_p),
            self._invalidate_tolerance_result,
            self._refresh_acceptance,
            self._refresh_pcb_preview,
        )

    def _refresh_pcb_preview(self):
        if self._pcb_preview is None:
            from pcb_preview_tab import PcbPreviewTab
            self._pcb_preview = PcbPreviewTab(self)
        self._pcb_preview.refresh()

    def _open_pcb_preview(self, ref=None):
        self.nb.select(self.tab_pcb)
        self._refresh_pcb_preview()
        if ref:
            self._pcb_preview.requested = ref
            self._pcb_preview.refresh()

    def selected_result_page(self):
        selected = self.nb.select()
        return next((key for key, tab in self._result_pages.items() if str(tab) == selected), None)

    def restore_result_page(self, key):
        tab = self._result_pages.get(key)
        if tab is not None and self.nb.tab(tab, 'state') == 'normal':
            self.nb.select(tab)

    def _refresh_visible_tab(self):
        """Redraw only the visible notebook tab.  update_all() clears
        _rendered_tabs on every design change, so the visible tab always
        redraws there and the others render on their first visit."""
        if self._last is None or not self._snapshot_valid:
            if self.nb.select() == str(self.tab_bom):
                self._refresh_components()
            elif self.nb.select() == str(self.tab_review):
                self._refresh_acceptance()
            elif self.nb.select() == str(self.tab_pcb):
                self._refresh_pcb_preview()
            return
        try:
            idx = self.nb.index(self.nb.select())
        except Exception:
            return
        self._refresh_expanded_feedback(idx)
        loop_index = self.nb.index(self.tab_loop)
        review_index = self.nb.index(self.tab_review)
        if idx in (loop_index, review_index) and not self._control_ready:
            # Python registers a module before executing its imports. A second
            # visit in that window must not start a synchronous solve on Tk.
            loaded = sys.modules.get('control')
            if (loaded is not None and not self._control_loading
                    and not getattr(loaded.__spec__, '_initializing', False)):
                self._control_ready=True
            else:
                self._start_control_warmup()
                if idx == loop_index:
                    self.loop_esr_note.set('正在按需加载环路分析库… 可切换页面继续操作。')
                    return
        if idx in self._rendered_tabs:
            if self.nb.select() == str(self.tab_pcb):
                self._refresh_pcb_preview()
            return
        self._rendered_tabs.add(idx)
        try:
            # Review must complete current loop checks even when the library
            # was loaded on an earlier design but hidden during this solve.
            if (idx == review_index and self._control_ready and
                    parameter_signature(self._last['p'])!=self._loop_signature):
                self._update_loop(self._last['p'], draw=False, refresh_review=False)
            self._tab_updaters()[idx]()
        except Exception as e:
            self._rendered_tabs.discard(idx)
            self.status_var.set(f'页面刷新失败。{e}')

    def _refresh_expanded_feedback(self, current_index):
        for page, view in ((self.tab_topology, self.topology_view), (self.tab_comp, self._comp_diagram_view)):
            if not view.large_view_open:
                continue
            if self.nb.tab(page, 'state') == 'hidden':
                view.close_large()
                continue
            index = self.nb.index(page)
            if index != current_index and index not in self._rendered_tabs:
                try:
                    self._tab_updaters()[index]()
                except Exception as exc:
                    self.status_var.set(f'电路大图刷新失败：{exc}')
                else:
                    self._rendered_tabs.add(index)

    # ------------------------------------------------------------ compute
    def calculate_transfer_functions(self, p, op=None):
        from plants import build_loop_models
        if self._snapshot_valid and self._last and p == self._last['p']:
            p = self._last.get('calculation_params', p)
            op = self._last['op'] if op is None else op
        elif op is None:
            from input_voltage_range import calculate_input_operating_point
            snapshot = calculate_input_operating_point(p)
            p, op = snapshot['p'], snapshot['op']
        models, self._last_plant = build_loop_models(p, op)
        return models

    # ------------------------------------------------------------ update
    def update_all(self):
        """Synchronous API retained for batch callers and existing test tools.

        UI controls use request_update(); an identical successful design is
        re-used here, so explicit report exports do not repeat a physical solve.
        """
        if self.update_timer is not None:
            self.root.after_cancel(self.update_timer)
            self.update_timer = None
        self._calculation_worker.invalidate()
        self._export_after_calculation = False
        try:
            p = self.get_params()
            # feed the RCD (RC) clamp choice into the design so the device
            # stress (clamped drain peak) and the loss breakdown (snubber
            # resistor power) reflect the selected K / Kc / dC on the RCD tab.
            p.update(self._rcd_parameters())
            if self._last is not None and self._last['p'] == p:
                res = self._last['res']
                calculation_params = self._last.get('calculation_params', p)
            else:
                snapshot = self._calculation_worker.cached('design', p)
                if snapshot is None:
                    snapshot = self._calculation_worker.calculate_design(p)
                    self._calculation_worker.remember('design', p, snapshot)
                res, calculation_params = snapshot['res'], snapshot['p']
            return self._publish_design(p, res, calculation_params=calculation_params)
        except Exception as error:
            self._show_calculation_error(error)
            return False

    def _publish_design(self, p, res, calculation_params=None):
        """Only Tk's main thread may apply a numerical result to the interface."""
        try:
            op, wf = res['op'], res['wf']
            if self._eff_curve_result is None:
                # A manual recalculation may have superseded a pending curve.
                self._eff_curve_signature = None

            # status bar
            topo_label = TOPO_LABEL.get(op['topology'], op['topology'])
            if p['topology'] == 'QR-FLYBACK':
                f_ok = op['f_sw'] <= op['f_max']
                self.status_var.set(
                    f"准谐振反激 · {'工作频率在上限内' if f_ok else '工作频率超限'} · "
                    f"工作频率 {_result_si(op['f_sw'], 'Hz')} · 原边峰值电流 {_result_si(op['I_L_pk'], 'A')} · "
                    f"计算效率 {res['eta'] * 100:.1f}%")
            else:
                self.status_var.set(
                    f"{topo_label} · {op['mode']} · 峰值电流 {_result_si(op['I_L_pk'], 'A')} · "
                    f"{'反馈路' if op.get('outputs') else '输出'}纹波 {_result_si(wf['ripple_pp'], 'Vpp')} · "
                    f"计算效率 {res['eta'] * 100:.1f}%")

            # toolbar loop margins: cheap numbers only, kept fresh on every
            # design change; the Bode plots redraw only when that tab shows.
            # Skipped while the lazy `control` import has not finished (the
            # background warm-up or the first visit fills them in).
            calculation_params = calculation_params or p
            # Review records do not change the electrical solve. Keep the
            # published wrapper current without mutating cached input dicts.
            p = dict(p, engineering_acceptance=copy.deepcopy(self._engineering_acceptance))
            calculation_params = dict(calculation_params,
                engineering_acceptance=copy.deepcopy(self._engineering_acceptance))
            self._last = dict(op=op, wf=wf, res=res, p=p, calculation_params=calculation_params)
            self._prune_output_result_cards(res)
            self._update_isolated_results(calculation_params,res)
            self._update_transformer_electrical_readouts(calculation_params,res)
            self._update_mos_gate_readout(res)
            self._snapshot_valid = True
            self._update_readings()
            from transformer_preview_ui import refresh_from_result
            refresh_from_result(self, res)
            self._update_diode_result_readout(res)
            self._refresh_param_summaries()
            self._sync_topology_pages()
            from design_checks import check_catalog
            self._last['checks'] = check_catalog(calculation_params, res)
            self._last_design = res
            # The active tab refreshes below. A detached evidence window also
            # needs current values while its parent tab is hidden.
            if self.acceptance_panel.evidence_window is not None and self.nb.select() != str(self.tab_review):
                self._refresh_acceptance()
            # redraw ONLY the visible tab; the others refresh on first visit
            self._rendered_tabs.clear()
            self._result_rasters.invalidate(self)
            self._refresh_visible_tab()
            return True
        except Exception as error:
            self._show_calculation_error(error)
            return False

    def _set_result_states(self, text):
        for name in ('topology_stats', 'power_stats', 'stress_conclusion', 'mag_check',
                     'loop_conclusion', 'loop_step_caption', 'loss_summary', 'cap_summary', 'rcd_result'):
            variable = getattr(self, name, None)
            if variable is not None:
                variable.set(text)

    def _show_calculation_error(self, error):
        self.status_var.set(f'计算失败。{error}')
        self._set_result_states('计算失败 · 检查当前输入')
        self._snapshot_valid = False
        self._precision_panel.pending('计算未完成 · 请先核对输入与模型数据')
        self._update_readings('计算失败 · 请检查输入')
        if self._bom_editor is not None:
            self._bom_editor.mark_stale()
        self._mark_winding_stale()
        self._mark_transformer_readouts_stale()
        self._mark_mos_gate_stale()
        self._loop_result = None
        self._loop_signature = None
        for var in self.margin_info.values():
            var.set('环路: 未计算')
        self.loop_esr_note.set(str(error))
        for axis in self.ax_loop.flat:
            axis.clear()
            axis.text(.5, .5, '参数无效，环路结果已清空', ha='center', va='center',
                      transform=axis.transAxes)
        _draw_canvas(self.canvas_loop)
        if self.loop_view.get() == '反馈路负载阶跃':
            self._draw_loop_load_step(dict(available=False, reason='参数无效，反馈路波形已清空。'))
        self._invalidate_tolerance_result()
        if self.nb.select() == str(self.tab_review) or self.acceptance_panel.evidence_window is not None:
            self._refresh_acceptance()

    # ============================================================ ① topology
    def _build_topology_tab(self):
        f = self._build_isolated_controls(self.tab_topology)
        from topology_canvas import TopologyCanvas
        from topology_parameter_links import TopologyParameterLinks
        self.topology_rows = {}
        self._topology_ref = None
        self._topology_links = TopologyParameterLinks(self,
            lambda ref: self._select_topology_ref(ref, source='parameters'))

        canvas_style = ttk.Style(f)
        canvas_style.configure('TopologyTool.TButton', font=(FAM, -14), padding=(7,4))
        canvas_style.configure('TopologyMeta.TLabel', font=(FAM, -14), foreground='#33465b')
        canvas_style.configure('Topology.TNotebook.Tab', font=(FAM, -15), padding=(10,5))
        self._isolated_result_book.configure(style='Topology.TNotebook')
        heading = ttk.Frame(f, padding=(6, 4))
        heading.pack(fill='x')
        self.topology_stats = tk.StringVar(value='待计算')
        self._result_label(heading, textvariable=self.topology_stats, style='ResultConclusion.TLabel').pack(fill='x')
        self.fig_topology, self.ax_topology = _subplots(figsize=(11.5, 4.4))
        footer = ttk.Frame(f, padding=(8, 4))
        footer.pack(side='bottom', fill='x')
        self.topology_selection = tk.StringVar(value='点击图中的器件或位号定位参数。')
        self._result_label(footer, textvariable=self.topology_selection, style='Muted.TLabel').pack(fill='x')
        self.topology_view = TopologyCanvas(f, self._select_topology_ref,
                                            expand_label='放大查看', expand_region='feedback_loop')
        self.topology_view.pack(fill='both', expand=True, padx=5)

    def _update_topology(self, op, p):
        from feedback_topology import draw_feedback_stage
        from topology_diagram import draw_topology
        hits, power_pins = {}, {}
        rows = draw_topology(self.ax_topology, p, op, interactive=True, hits=hits,
                             control_ports=True, control_anchors=power_pins)
        cot = op.get('cot')
        controller = f"{cot['phases']} 相 COT  ·  每相 " if cot else ''
        voltage = -op['V_out'] if op['topology'] == 'BUCK-BOOST' else op['V_out']
        self.topology_stats.set(f"{TOPO_LABEL.get(op['topology'], op['topology'])} · "
                                f"输入 {_result_si(op['V_in'], 'V')} → 输出 {_result_si(voltage, 'V')} · "
                                f"总输出 {_result_si(op['P_out'], 'W')} · {controller}开关频率 {_result_si(op['f_sw'], 'Hz')}")
        self.topology_rows = {row['ref']: row for row in rows}
        regions = draw_feedback_stage(self.ax_topology, p, op, self._comp_state(), hits,
                                     self.topology_rows, power_pins)
        self._topology_links.set_rows(rows)
        self.topology_view.set_scene(self.ax_topology, hits, regions=regions)
        self._show_topology_selection(self._topology_ref)

    def _show_topology_selection(self, ref):
        row = self.topology_rows.get(ref)
        self._topology_ref = ref if row else None
        self._topology_links.select(self._topology_ref)
        self.topology_view.highlight(self._topology_ref)
        self.topology_selection.set(f"{ref} · {row['role']} · {row['values']}" if row else '点击图中的器件或位号定位参数。')

    def _select_topology_ref(self, ref, *, source='topology'):
        if self._closing:
            return False
        if source == 'bom':
            if not self._snapshot_valid:
                return True  # Component metadata remains editable without a valid solve.
            self._ensure_topology_scene()
            if ref not in self.topology_rows:
                self._show_topology_selection(None)
                return True
        if ref not in self.topology_rows:
            return False

        def locate():
            if source != 'parameters':
                return self._topology_links.locate(ref)

        if source == 'bom' or self._bom_editor is None:
            if locate() is False:
                return False
        else:
            editor = self._bom_editor
            if not editor.select_ref(ref if ref in editor.rows else None, before_commit=locate):
                return False
        self._show_topology_selection(ref)
        if ref in self._precision_panel.rows:
            self._precision_panel.focus_ref(ref)
        if source == 'parameters' and self.nb.select() == str(self.tab_topology):
            self.topology_view.reveal(ref)
        return True

    def _ensure_topology_scene(self):
        index = self.nb.index(self.tab_topology)
        if index not in self._rendered_tabs:
            self._tab_updaters()[index]()
            self._rendered_tabs.add(index)

    def _view_bom_ref(self, ref):
        if not self._snapshot_valid:
            return
        self._ensure_topology_scene()
        if ref not in self.topology_rows:
            self.status_var.set(f'{ref} 在当前拓扑图中无对应位号。')
            return
        self.nb.select(self.tab_topology)
        self._isolated_result_book.select(self._isolated_result_pages[0])
        self._show_topology_selection(ref)
        self.topology_view.reveal(ref)

    def _component_context(self):
        if self._snapshot_valid and self._last:
            # The table is a view of the published electrical snapshot. Reading
            # hundreds of live Tk fields here competes with the numerical
            # worker for the GIL and can stall a notebook change for seconds.
            p = dict(self._last.get('calculation_params', self._last['p']),
                     component_management=copy.deepcopy(self._component_management))
            return p, self._last['res']
        p = self.get_params(check_curve_sources=False)
        p.update(self._rcd_parameters())
        res = self._last['res'] if self._snapshot_valid and self._last else None
        return p, res

    def _open_simulation_center(self, tab='circuit', *, comparison=False):
        try:
            from simulation_center import show
            return show(self, tab, comparison=comparison)
        except Exception as exc:
            messagebox.showerror('仿真配置中心',str(exc),parent=self.root)

    def _export_joint_ui(self):
        return self._open_simulation_center('joint')

    def _export_spice_ui(self,comparison=False):
        return self._open_simulation_center('circuit',comparison=comparison)

    def _open_cot_settings(self):
        try:
            from cot_ui import show
            p=self.get_params(check_curve_sources=False)
            if p['topology']!='BUCK':return
            def apply(data):
                from cot_settings import active, configuration
                current=self.get_params(check_curve_sources=False)
                if not active(current):
                    raise ValueError('当前设计已切换，请返回 COT Buck 后再应用。')
                configuration(dict(current,cot_config=data))
                self._cot_config=copy.deepcopy(data)
                self.schedule_update()
                self.status_var.set('COT 工程配置已应用；保存工程可保留控制、逐相和保护参数。')
            return show(self.root,p,apply)
        except Exception as exc:
            messagebox.showerror('COT 工程配置',str(exc),parent=self.root)

    def _refresh_components(self, *, sync_topology=True):
        if self._bom_editor is None:
            from component_ui import ComponentManager
            from scrollable_results import ScrollableResults
            self._bom_scroll = ScrollableResults(self.tab_bom)
            self._bom_scroll.pack(fill='both', expand=True)
            self._bom_editor = ComponentManager(
                self._bom_scroll.content, self._component_context, self._component_changed,
                viewport=self._bom_scroll.canvas,
                on_select=lambda ref: self._select_topology_ref(ref, source='bom'),
                on_view_topology=self._view_bom_ref,
                on_library_change=lambda: self._precision_panel.refresh(force=True),
                on_grade_saved=self._precision_panel.focus_ref,
            )
        editor = self._bom_editor
        if not self._snapshot_valid:
            editor.mark_stale()
            return
        editor.refresh()
        if sync_topology and self._topology_ref in editor.rows and editor.current != self._topology_ref:
            editor.select_ref(self._topology_ref)

    def _component_changed(self, data):
        import copy
        self._component_management = copy.deepcopy(data)
        self._invalidate_tolerance_result()
        if any(b['enabled'] for b in self._device_luts.values()):
            self.schedule_update()
            self.status_var.set('器件资料已更新，正在核对多维表与 BOM 型号。')
            return
        # Metadata-only changes reuse solved currents/voltages, avoiding a costly
        # coupled multi-winding solve. All projections and exports see new ratings.
        if self._last and self._snapshot_valid:
            for key in ('p','calculation_params'):
                if key in self._last:
                    self._last[key] = dict(self._last[key], component_management=copy.deepcopy(data))
            from design_checks import check_catalog
            checks = check_catalog(self._last.get('calculation_params', self._last['p']),
                                   self._last['res'], self._last['res'].get('loop'))
            self._last['checks'] = self._last['res']['checks'] = checks
            self._rendered_tabs.discard(self.nb.index(self.tab_review))
            self._rendered_tabs.discard(self.nb.index(self.tab_topology))
            self._precision_panel.refresh()
            self._refresh_visible_tab()
        self.status_var.set('关键器件资料/降额规则已应用；请保存设计 JSON。未重复求解功率级。')

    # ============================================================ ② power tab
    def _build_power_tab(self):
        f = self._build_results_scroll(self.tab_power, 'power')
        self.power_stats = tk.StringVar(value='待计算')
        self._result_label(f, textvariable=self.power_stats, style='ResultConclusion.TLabel').pack(fill='x', pady=(2, 4))
        top = ttk.Frame(f, style='Guide.TFrame', padding='8 4')
        top.pack(fill='x', pady=(2, 4))
        self.guide_power = self._result_label(top, text=STEP_GUIDE[0],
                                     style='Guide.TLabel')
        self.guide_power.pack(fill='x')

        options = ttk.Frame(f)
        options.pack(fill='x', padx=8)
        self.mos_real_time = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text='MOS 波形使用真实时间轴',
                        variable=self.mos_real_time, command=self._redraw_power).pack(side='left')

        self.fig_power, self.ax_power = _subplots(2, 3, figsize=(11.5, 6.6))
        self.ax_power_drain = tuple(ax.twinx() for ax in self.ax_power.ravel()[-2:])
        self.canvas_power = self._create_result_canvas(self.fig_power, master=f)
        self.canvas_power.get_tk_widget().pack(fill='both', expand=True)
        self._bind_result_overview('power', self.canvas_power)

        chk = ttk.Frame(f, style='Guide.TFrame', padding='8 4')
        chk.pack(fill='x', pady=(4, 0))
        ttk.Label(chk, text='计算依据与选型参考',
                  style='Guide.TLabel').pack(anchor='w')
        self.power_checks = tk.StringVar(value='')
        self._result_label(chk, textvariable=self.power_checks, style='Guide.TLabel').pack(fill='x', padx=8)

        self.mos_notes = tk.StringVar()
        self._result_label(f, textvariable=self.mos_notes, style='Muted.TLabel').pack(fill='x', padx=8, pady=3)
        self.parasitic_host=ttk.LabelFrame(f,text='寄生换流 · 独立局部估算',padding=8)
        self.parasitic_note=tk.StringVar()
        self._result_label(self.parasitic_host,textvariable=self.parasitic_note,style='Muted.TLabel').pack(fill='x')
        self.fig_parasitic=None
        self.canvas_parasitic=None
        self._build_output_result_host(f, 'power')

    def _redraw_power(self):
        if self._last is not None and self._snapshot_valid:
            L = self._last
            self._update_power(L['op'], L['wf'], L['res'], L['p'])

    def _update_power(self, op, wf, res, p):
        try:
            topo = op['topology']
            self._prepare_result_overview('power')
            if topo == 'LLC':
                from llc_design import draw_waveforms
                for axis in self.ax_power_drain:
                    axis.set_visible(False)
                draw_waveforms(self.ax_power.ravel(), op, wf)
                self._mos_voltage_data = None
                x = op['llc']
                self.guide_power.configure(text='谐振电流、整流换流和桥臂死区共用时间轴。')
                self.power_stats.set(
                    f"开通前残压 {x['v_zvs']:.2f} V · 谐振电流有效值 {op['I_L_rms']:.3f} A · "
                    f"开关频率 {fmt_eng(op['f_sw'], 'Hz')} · 谐振频率 {fmt_eng(x['fr_Hz'], 'Hz')}")
                self.mos_notes.set('\n'.join(x['notes']))
                self.power_checks.set('')
                _draw_canvas(self.canvas_power)
                return
            for axis in self.ax_power_drain:
                axis.set_visible(True)

            cot = op.get('cot')
            self.guide_power.configure(text=('末两图是代表相的高侧 MOSFET 换流估算。'
                                             if cot else STEP_GUIDE[0]))
            if cot:
                stats = (f"{cot['phases']} 相 COT · 每相开关频率 {_result_si(op['f_sw'], 'Hz')} · "
                         f"汇流电流纹波 {_result_si(cot['total_output_current_ripple_A'], 'App')}")
                if cot['reverse_current']:
                    stats += '  ·  强制同步，电感谷值为负'
            elif topo == 'QR-FLYBACK':
                stats = (f"BCM · 工作频率 {_result_si(op['f_sw'], 'Hz')} · "
                         f"原边峰值电流 {_result_si(op['I_L_pk'], 'A')} · "
                         f"{'频率超限' if op['f_sw'] > op['f_max'] else '频率在上限内'}")
            else:
                stats = (f"{op['mode']} · 占空比 {op['D']:.1%} · "
                         f"电感电流峰值 {_result_si(op['I_L_pk'], 'A')} · "
                         f"电感电流纹波 {_result_si(op['dI_L'], 'App')}")
            has_curve = wf.get('ripple_impedance_model') == 'curve'
            ripple = wf['ripple_pp_total'] if has_curve else wf['ripple_pp']
            output = f"OUT{op['feedback_output']}" if res.get('outputs') else '输出'
            ripple_text = f"{output}纹波 {_result_si(ripple, 'Vpp')}" + ('（阻抗曲线模型）' if has_curve else '')
            self.power_stats.set(f"{ripple_text} · {stats}")

            from power_charts import draw_power_signals, draw_power_switching
            if res.get('outputs'):
                from multi_output_charts import draw_shared_power_signals
                draw_shared_power_signals(self.ax_power.ravel()[:4], op, wf)
            else:
                draw_power_signals(self.ax_power.ravel()[:4], topo, wf)
            self._mos_voltage_data = draw_power_switching(
                self.ax_power.ravel()[-2:], op, p, res,
                real_time=self.mos_real_time.get(), drain_axes=self.ax_power_drain)
            notes = list(self._mos_voltage_data['notes'])
            if cot:
                notes.insert(0, f"{'自适应' if cot['adaptive'] else '固定'}导通时间 · 相差 {cot['phase_shift_deg']:.4g}° · "
                                f"导通 {fmt_eng(cot['ton_s'], 's')} · 关断 {fmt_eng(cot['toff_s'], 's')}")
                notes.append(cot['scope'])
            self.mos_notes.set('  '.join(notes))
            data=op.get('parasitics') or {}
            if data.get('edges'):
                if self.fig_parasitic is None:
                    self.fig_parasitic=Figure(figsize=(10,5),dpi=100)
                    self.canvas_parasitic=self._create_result_canvas(self.fig_parasitic,master=self.parasitic_host)
                    self.canvas_parasitic.get_tk_widget().pack(fill='both',expand=True)
                self.parasitic_host.pack(fill='both',expand=True,padx=8,pady=8)
                self.parasitic_note.set(data['scope'])
                self.fig_parasitic.clear();self.fig_parasitic.set_size_inches(10,2.8*len(data['edges']))
                self.canvas_parasitic.get_tk_widget().configure(height=280*len(data['edges']))
                from parasitic_ringing import draw
                draw(self.fig_parasitic,data);_draw_canvas(self.canvas_parasitic)
            else:self.parasitic_host.pack_forget()
            self._scale_result_text('power')
            self.fig_power.set_layout_engine('tight',pad=1.0,h_pad=1.6,w_pad=1.6)
            _draw_canvas(self.canvas_power)
            self.power_checks.set(self._power_checks(op, wf, res, p))
            self._update_output_result_cards('power', op, res)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.power_stats.set(f'功率级显示失败。{e}')
            self.status_var.set('功率级显示失败。')

    @staticmethod
    def _power_checks(op, wf, res, p):
        """Steady-state design checklist (Erickson ch.2/3 + ripple-current)."""
        from design_checks import check_catalog
        catalog = {c['id']:c for c in check_catalog(p,res,res.get('loop'))}
        from isolated_outputs import selected_params
        p=selected_params(p)
        out = []
        topo = op['topology']
        cot = op.get('cot')
        if cot:
            ripple_limit = p['ripple_target'] * op['V_out']
            overlap = '有相位重叠' if cot['overlap'] else '相位未重叠'
            out.append(f"每相电感谷值 {fmt_eng(op['I_L_min'], 'A')} · {overlap} · "
                       f"交错重复频率 {fmt_eng(cot['ripple_frequency_Hz'], 'Hz')}")
            out.append(f"公共输出低频纹波 {fmt_eng(wf['ripple_pp'], 'V')}，目标 {fmt_eng(ripple_limit, 'V')} "
                       f"{'✓' if wf['ripple_pp'] <= ripple_limit else '⚠'}")
        elif op['mode'] == 'BCM':                    # QR flyback (variable f)
            f_ok = op['f_sw'] <= op['f_max']
            C_ok = __import__('capacitor_banks').total(op) >= op['C_min']
            out.append(
                f"准谐振 BCM: 工作频率 f_sw(计算) = {fmt_eng(op['f_sw'], 'Hz')}  "
                f"(f_max 限制 = {fmt_eng(op['f_max'], 'Hz')}) "
                f"{'✓' if f_ok else '⚠ 超频，复核励磁电感、匝比及负载'}  |  "
                f"C={fmt_eng(op['C_out'], 'F')} {'≥' if C_ok else '<'} "
                f"C_min={fmt_eng(op['C_min'], 'F')} {'✓' if C_ok else '⚠'}")
            out.append(
                f"频率组成: T_on={op['T_on'] * 1e6:.2f}us + "
                f"T_demag={op['T_demag'] * 1e6:.2f}us + "
                f"T_ring=π√(Lm·Coss)={op['T_ring'] * 1e6:.2f}us  |  "
                f"反射电压 V_r={fmt_eng(op['V_r'], 'V')}  "
                f"谷底延迟用 Coss={p['Coss'] * 1e12:.0f} pF (器件参数)")
            if np.isfinite(op['rhp_zero']):
                out.append(f"右半平面零点 {fmt_eng(op['rhp_zero'], 'Hz')}。建议环路穿越频率远低于 "
                           f"{fmt_eng(op['rhp_zero'] / 5, 'Hz')}。")
            else:
                out.append('当前 BCM 环路模型无右半平面零点。')
        else:
            ok_mode = op['mode'] == 'CCM'
            L_check = catalog['L_min']
            if topo == 'FLYBACK':
                mode_text = f"{op['mode']}，原边谷值 {fmt_eng(op['I_L_min'], 'A')}"
                L_text = f"Lm={fmt_eng(op['L'], 'H')}"
                if L_check['state'] == 'reference':
                    L_text += f"，纹波初选参考 {fmt_eng(L_check['limit'], 'H')}"
                else:
                    L_text += '，CCM 初选不适用'
            else:
                mode_text = op['mode'] + (' ✓' if ok_mode else ' ⚠ DCM')
                L_result = {'na': '不适用', 'pass': '✓'}.get(L_check['state'], '⚠ 初选建议')
                L_text = f"L={fmt_eng(op['L'], 'H')}，CCM 初选 {fmt_eng(op['L_min'], 'H')} {L_result}"
            C_ok = __import__('capacitor_banks').total(op) >= op['C_min']
            r_ok = wf['ripple_pp'] <= p['ripple_target'] * op['V_out']
            out.append(
                f"模式 {mode_text}  |  {L_text}  |  "
                f"C(总)={fmt_eng(__import__('capacitor_banks').total(op), 'F')} {'≥' if C_ok else '<'} C_min={fmt_eng(op['C_min'], 'F')} "
                f"{'✓' if C_ok else '⚠'}  |  "
                f"纹波={fmt_eng(wf['ripple_pp'], 'V')} vs 目标 {p['ripple_target'] * op['V_out']:.3g} V "
                f"{'✓' if r_ok else '⚠'}")
            if topo=='FLYBACK':
                out.append(L_check['note'])
            if topo in ('BOOST', 'BUCK-BOOST', 'FLYBACK'):
                if np.isfinite(op['rhp_zero']):
                    out.append(f"RHP 零点 = {fmt_eng(op['rhp_zero'], 'Hz')} → 环路 fc 应 ≪ "
                               f"{fmt_eng(op['rhp_zero'] / 5, 'Hz')}")
                else:
                    out.append("RHP 零点 = 无 (DCM 无右半平面零点) → fc 不受 RHP 限制")
        # capacitor ripple current (always the key check)
        if topo == 'ACF-FORWARD':
            out.append(f"正激: L 为输出滤波电感, Lm={fmt_eng(op['Lm_forward'],'H')} | "
                       f"Vclamp={op['V_clamp']:.1f} V, Vreset={op['V_reset']:.1f} V | "
                       f"fc 建议≤{fmt_eng(op['fc_recommended_max'],'Hz')}; 未默认计入 ZVS 收益")
        i_c_rms = wf['i_c_rms']
        p_cap = res['P_cap']
        scope = ''
        if res.get('outputs'):
            selected = next(row for row in res['outputs'] if row['id'] == op['feedback_output'])
            p_cap = selected['P_cap']
            scope = f"主反馈 OUT{op['feedback_output']} · "
        rec = 2.0 * i_c_rms                    # ~50% derating of the rating
        out.append(
            scope+f"电容纹波电流 I_c(rms) = {fmt_eng(i_c_rms, 'A')} → 本路 ESR 损耗 "
            f"{p_cap:.3f} W; 选电容额定纹波电流 ≥ {fmt_eng(rec, 'A')} "
            f"(按 ~50% 降额, 参考: Knowles 电容纹波电流热设计)")
        if wf.get('esl_spike_pp') and wf['esl_spike_pp'] > 0.1:
            out.append(f"ESL 开关尖峰 ≈ {fmt_eng(wf['esl_spike_pp'], 'V')} (高频, "
                       f"由 ESL×di/dt 估算, 建议并联小陶瓷电容吸收; 不计入纹波目标)")
        out.append(f"预设 η = {op['eta_guess'] * 100:.2f}% → 最终计算 η = {res['eta'] * 100:.2f}%   "
                   f"总损耗 = {res['P_total']:.3f} W  "
                   f"(半导体 {res['P_semi']:.3f} + 磁件 {res['P_mag']:.3f} + "
                   f"电容(入/出) {res['P_cap_in']:.3f}/{res['P_cap']:.3f} + 采样 {res['P_sense']:.3f} + "
                   f"RCD {res.get('P_rcd', 0.0):.3f} + 钳位电容 {res.get('P_clamp', 0.0):.3f} + "
                   f"防反二极管(入/出) {res.get('P_din', 0.0):.3f}/{res.get('P_dout', 0.0):.3f})")
        out.append('η为模型估算: 未计附加损耗(温度/辅助电路/输入整流/EMI 等), '
                   '非最终实物效率, 见⑥页注')
        return '\n'.join(out)

    # ============================================================ ② stress tab
    def _build_stress_tab(self):
        f = self._build_results_scroll(self.tab_stress, 'stress')
        self.stress_conclusion = tk.StringVar(value='待计算')
        self._result_label(f, textvariable=self.stress_conclusion,
                           style='ResultConclusion.TLabel').pack(fill='x', pady=(2, 4))
        top = ttk.Frame(f, style='Guide.TFrame', padding='8 4')
        top.pack(fill='x', pady=(2, 4))
        self.guide_stress = self._result_label(top, text=STEP_GUIDE[1],
                                      style='Guide.TLabel')
        self.guide_stress.pack(fill='x')

        body = ttk.Frame(f)
        body.pack(fill='both', expand=True)
        for col in range(2):
            body.columnconfigure(col, weight=1)
        self.sw_tree = self._make_stress_tree(body, 0, '开关管应力')
        self.di_tree = self._make_stress_tree(body, 1, '整流器件应力')
        self.swl_tree = self._make_stress_tree(body, 2, '开关管损耗')
        self.dil_tree = self._make_stress_tree(body, 3, '整流器件损耗')

        self.fig_stress, self.ax_stress = _subplots(1, 2, figsize=(11.5, 2.4))
        self.fig_stress.set_layout_engine('constrained')
        self.canvas_stress = self._create_result_canvas(self.fig_stress, master=f)
        self.canvas_stress.get_tk_widget().pack(fill='x', pady=(4, 0))
        self._bind_result_overview('stress', self.canvas_stress)

        self.stress_note = tk.StringVar(value='')
        self._result_label(f, textvariable=self.stress_note, style='Muted.TLabel').pack(fill='x', pady=3)
        self._build_output_result_host(f, 'stress')

    def _make_stress_tree(self, parent, col, title):
        frame = ttk.LabelFrame(parent, text=title, padding=4)
        frame.grid(row=col//2, column=col%2, sticky='nsew', padx=3, pady=3)
        tree = ttk.Treeview(frame, columns=('v',), show='tree', height=9)
        tree.heading('#0', text='指标')
        tree.column('#0', width=190)
        tree.column('v', width=120, anchor='e')
        tree.pack(fill='both', expand=True)
        return tree

    def _update_stress(self, op, res):
        try:
            self._prepare_result_overview('stress')
            stress = device_stress(op)
            self.stress_conclusion.set(
                f"主开关漏源电压峰值 {_result_si(stress['switch']['V_max'], 'V')} · "
                f"主开关电流峰值 {_result_si(stress['switch']['I_pk'], 'A')} · "
                f"半导体总损耗 {_result_si(res['semi']['P_total'], 'W')}")
            if op.get('cot'):
                self._update_cot_stress(op, res, stress)
                return
            if op.get('llc'):
                self._update_llc_stress(op, res, stress)
                return
            self.guide_stress.configure(text=STEP_GUIDE[1])
            for tree, caption in zip((self.sw_tree, self.di_tree, self.swl_tree, self.dil_tree),
                                     ('开关管应力', '整流器件应力', '开关管损耗', '整流器件损耗')):
                tree.master.configure(text=caption)
            note_sw = stress['switch'].get('note', '')
            if op['topology'] in ('FLYBACK', 'QR-FLYBACK'):
                Kc_t = float(self.rcd_Kc.get())
                if Kc_t and Kc_t > 1.0:
                    note_sw += (f"  |  Vds 平台 {op.get('clamp',{}).get('V_plateau',op['V_in']+op['V_r']):.3g} V；"
                                f"包络峰值 {op.get('clamp',{}).get('V_peak',op['V_sw_max']):.3g} V；"
                                f"Kc 钳位上限 {op['clamp']['V_ceiling']:.3g} V（未叠加振铃裕度，另核实降额）")
            self._fill_tree(self.sw_tree, [
                ('漏源电压峰值 Vds', fmt_eng(stress['switch']['V_max'], 'V')),
                ('稳态阻断电压', fmt_eng(stress['switch']['V_block'], 'V')),
                ('漏极电流有效值', fmt_eng(stress['switch']['I_rms'], 'A')),
                ('漏极电流峰值', fmt_eng(stress['switch']['I_pk'], 'A')),
                ('漏极电流平均值', fmt_eng(stress['switch']['I_avg'], 'A')),
            ])
            if op['topology'] == 'QR-FLYBACK':
                from switching_stress import rectifier_prediction

                prediction = rectifier_prediction(op,op.get('feedback_output',1))
                plateau = prediction.get('plateau_V',stress['diode']['V_block'])
                peak = prediction.get('peak_V')
                voltage_rows = [('反向阻断平台',fmt_eng(plateau,'V')),
                                ('开通换流反压首峰',fmt_eng(peak,'V') if peak is not None else '待补计算')]
            else:
                voltage_rows = [('反向电压峰值 Vr',fmt_eng(stress['diode']['V_max'],'V')),
                                ('稳态反向阻断电压',fmt_eng(stress['diode']['V_block'],'V'))]
            self._fill_tree(self.di_tree, voltage_rows + [
                ('正向电流有效值', fmt_eng(stress['diode']['I_rms'], 'A')),
                ('正向电流峰值', fmt_eng(stress['diode']['I_pk'], 'A')),
                ('正向电流平均值', fmt_eng(stress['diode']['I_avg'], 'A')),
            ])
            sw = res['semi']['switch']
            self._fill_tree(self.swl_tree, [
                ('米勒平台模型', sw['gate']['label']),
                *([('查表等效 Rds(on)',fmt_eng(sw['Rds_effective'],'Ω'))] if 'Rds_effective' in sw else []),
                ('换流电流（开通 / 关断）', f"{sw['gate']['I_on']:.4g} / {sw['gate']['I_off']:.4g} A"),
                ('平台电压（开通 / 关断）', f"{sw['gate']['Vgp_on']:.4g} / {sw['gate']['Vgp_off']:.4g} V"),
                ('导通损耗', f'{sw["P_cond"]:.3f} W'),
                ('开通损耗', f'{sw["P_sw_on"]:.3f} W'),
                ('开通时间 t2 + t3', f'{((sw.get("t2", 0) + sw.get("t3", 0)) * 1e9):.1f} ns'),
                ('关断损耗', f'{sw["P_sw_off"]:.3f} W'),
                ('关断时间 t6 + t7', f'{((sw.get("t6", 0) + sw.get("t7", 0)) * 1e9):.1f} ns'),
                ('输出电容损耗 Coss', f'{sw["P_coss"]:.3f} W'),
                ('栅极驱动损耗', f'{sw["P_gate"]:.3f} W'),
                ('总损耗', f'{sw["P_total"]:.3f} W'),
            ])
            di = res['semi']['diode']
            if di.get('sr'):
                self._fill_tree(self.dil_tree, [
                    ('同步整流导通损耗', f'{di["P_sr_cond"]:.3f} W'),
                    ('死区体二极管损耗', f'{di["P_body"]:.3f} W'),
                    ('栅极驱动损耗', f'{di["P_gate"]:.3f} W'),
                    ('两颗同步管总损耗', f'{di["P_total"]:.3f} W'),
                ])
            else:
                self._fill_tree(self.dil_tree, [
                    ('导通损耗', f'{di["P_cond"]:.3f} W'),
                    ('反向恢复损耗', f'{di["P_rr"]:.3f} W'),
                    ('总损耗', f'{di["P_total"]:.3f} W'),
                ])
            # loss components bar chart
            ax1, ax2 = self.ax_stress
            swc = ['导通', '开通', '关断', 'Coss', '栅极驱动']
            swv = [sw['P_cond'], sw['P_sw_on'], sw['P_sw_off'],
                   sw['P_coss'], sw['P_gate']]
            _loss_bars(ax1, swc, swv, f'主 MOSFET 损耗 · {sw["P_total"]:.3f} W', '#c0392b')
            if di.get('sr'):
                dk = ['导通', '死区体二极管', '栅极驱动']
                dv = [di['P_sr_cond'], di['P_body'], di['P_gate']]
                diode_title = f'SR 损耗 · {di["P_total"]:.3f} W'
            else:
                dk = ['导通', '反向恢复']
                dv = [di['P_cond'], di['P_rr']]
                diode_title = f'整流器件损耗 · {di["P_total"]:.3f} W'
            if op['topology'] == 'ACF-FORWARD':
                aux, free = res['semi']['auxiliary'], res['semi']['freewheel']
                dk += ['续流管导通', '续流反向恢复', '钳位 MOSFET']
                dv += [free['P_cond'], free['P_rr'], aux['P_total']]
                extra_sw = [(f'钳位 MOSFET {k}', fmt_eng(stress['auxiliary'][k], u))
                            for k,u in [('V_max','V'),('I_rms','A'),('I_pk','A')]]
                self._fill_tree(self.sw_tree, [
                    ('主 MOSFET Vds max', fmt_eng(stress['switch']['V_max'],'V')),
                    ('主 MOSFET Id rms', fmt_eng(stress['switch']['I_rms'],'A')),
                    ('主 MOSFET Id peak', fmt_eng(stress['switch']['I_pk'],'A'))]+extra_sw)
                self._fill_tree(self.di_tree, [
                    ('正向管 Vr max', fmt_eng(stress['diode']['V_max'],'V')),
                    ('正向管 If rms', fmt_eng(stress['diode']['I_rms'],'A')),
                    ('续流管 Vr max', fmt_eng(stress['freewheel']['V_max'],'V')),
                    ('续流管 If rms', fmt_eng(stress['freewheel']['I_rms'],'A'))])
                diode_title = '副边整流 / 续流与辅助开关损耗'
            _loss_bars(ax2, dk, dv, diode_title, '#2980b9')
            if res.get('outputs'):
                self._draw_multi_stress_overview(op, res, _loss_bars)
            self._scale_result_text('stress')
            _draw_canvas(self.canvas_stress)

            ns = res['semi']['n_switches']
            nd = res['semi']['n_diodes']
            from stress_notes import DIODE_STRESS_NOTE, QR_DIODE_SCOPE
            diode_note = (QR_DIODE_SCOPE if op['topology']=='QR-FLYBACK' else
                          stress['diode'].get('note') or DIODE_STRESS_NOTE)
            notes = [self._multi_stress_note(res) if res.get('outputs') else f'{ns} 颗开关管 · {nd} 颗整流器件',
                     note_sw.strip(), diode_note]
            self.stress_note.set('\n'.join(filter(None, notes)))
            self._update_output_result_cards('stress', op, res)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.stress_conclusion.set(f'器件应力显示失败。{e}')
            self.status_var.set('器件应力显示失败。')

    def _update_llc_stress(self, op, res, stress):
        x=op['llc']
        self.guide_stress.configure(text='LLC 单颗器件应力与损耗。开通前残压来自连续死区换流计算。')
        for tree,title in ((self.sw_tree,'单颗桥臂 MOS'),(self.di_tree,'单颗副边整流管'),
                           (self.swl_tree,'单颗 MOS 损耗'),(self.dil_tree,'整流与 Cr')):
            tree.master.configure(text=title)
        self._fill_tree(self.sw_tree,[
            ('稳态阻断平台',fmt_eng(stress['switch']['V_block'],'V')),
            ('器件选型电压',fmt_eng(stress['switch']['V_max'],'V')),
            ('沟道 RMS',fmt_eng(op['I_sw_rms'],'A')),
            ('导通区峰流',fmt_eng(op['I_sw_pk'],'A')),
            ('开通前 Vds 残压',fmt_eng(x['v_zvs'],'V')),
        ])
        self._fill_tree(self.di_tree,[
            ('反向峰压',fmt_eng(op['V_d_max'],'V')),
            ('导通电流 RMS',fmt_eng(op['I_d_rms'],'A')),
            ('峰值正向电流',fmt_eng(op['I_d_pk'],'A')),
            ('平均正向电流',fmt_eng(op['I_d_avg'],'A')),
        ])
        sw,di=(res['semi'][key] for key in ('switch','diode'))
        fields=(('导通','P_cond'),('残压开通','P_coss'),('栅极驱动','P_gate'))
        self._fill_tree(self.swl_tree,[(label,fmt_eng(sw[key],'W')) for label,key in fields])
        self._fill_tree(self.dil_tree,[
            ('单颗整流管传导损耗',fmt_eng(di['P_cond'],'W')),
            ('Cr 端压绝对峰值',fmt_eng(x['cr_peak_V'],'V')),
            ('Cr 纹波电流 RMS',fmt_eng(op['I_L_rms'],'A')),
        ])
        axis_mos,axis_diode=self.ax_stress
        _loss_bars(axis_mos,[label for label,_ in fields],[sw[key] for _,key in fields],
                   '单颗桥臂 MOS 估算损耗','#1558b0')
        _loss_bars(axis_diode,['整流传导','谐振串联电阻'],[4*di['P_total'],res['P_tank']],
                   '整流桥与谐振支路合计','#8e44ad')
        self.stress_note.set(f"{x['switch_count']} 颗原边 MOS，4 颗整流管。"
                             f"启动峰流、寄生尖峰与器件降额见开关仿真白盒。")
        _draw_canvas(self.canvas_stress)

    def _update_cot_stress(self, op, res, stress):
        cot = op['cot']
        count = cot['phases']
        self.guide_stress.configure(text='同步 Buck：应力为每相单管值。两张损耗图分别按全部高侧和全部低侧器件合计。')
        labels = [('Vds 模型包络', 'V_max', 'V'), ('Vds 阻断', 'V_block', 'V'),
                  ('电流有效值', 'I_rms', 'A'), ('电流绝对峰值', 'I_pk', 'A'),
                  ('电流平均值', 'I_avg', 'A')]
        for tree, loss_tree, ax, key, title, color in (
                (self.sw_tree, self.swl_tree, self.ax_stress[0], 'switch', '高侧 Q1', '#c0392b'),
                (self.di_tree, self.dil_tree, self.ax_stress[1], 'auxiliary', '同步低侧 Q2', '#2980b9')):
            tree.master.configure(text='每相 '+title+' 应力')
            loss_tree.master.configure(text='每相 '+title+' 损耗')
            item = stress[key]
            self._fill_tree(tree, [(name, fmt_eng(item[field], unit)) for name, field, unit in labels]
                                  + [('说明', item.get('note', ''))])
            losses = res['semi'][key]
            parts = [(name, losses[field]) for name, field in (
                ('导通', 'P_cond'), ('开通', 'P_sw_on'), ('关断', 'P_sw_off'),
                ('Coss', 'P_coss'), ('栅极驱动', 'P_gate')) if field in losses]
            self._fill_tree(loss_tree, [(name, fmt_eng(value, 'W')) for name, value in parts]
                                       + [('总计', fmt_eng(losses['P_total'], 'W'))])
            _loss_bars(ax, [name for name, _ in parts], [count*value for _, value in parts],
                       f"全部{title} · {fmt_eng(count*losses['P_total'], 'W')}", color)
        self.stress_note.set(f"{count} 相共 {2*count} 个 MOS，半导体损耗合计 {fmt_eng(res['semi']['P_total'], 'W')}。"
                             '低侧损耗按导通、Coss 和栅驱动估算，死区和体二极管换流留作复核。')
        self._scale_result_text('stress')
        _draw_canvas(self.canvas_stress)
        self._update_output_result_cards('stress', op, res)

    @staticmethod
    def _fill_tree(tree, items):
        tree.delete(*tree.get_children())
        for i, (k, v) in enumerate(items):
            tag = 'odd' if i % 2 else 'even'
            tree.insert('', 'end', text=k, values=(v,), tags=(tag,))
        tree.tag_configure('even', background='#ffffff')
        tree.tag_configure('odd', background='#f2f5f9')

    # ============================================================ ③ magnetics
    def _build_mag_tab(self):
        self.mag_nb = ttk.Notebook(self.tab_mag)
        self.mag_nb.pack(fill='both', expand=True)
        self.tab_mag_design = ttk.Frame(self.mag_nb)
        self.tab_mag_winding = ttk.Frame(self.mag_nb)
        self.mag_nb.add(self.tab_mag_design, text='磁件设计与温升')
        self.mag_nb.add(self.tab_mag_winding, text='变压器可绕制评估')
        self._build_winding_tab(self.tab_mag_winding)
        f = self.tab_mag_design
        self.mag_check = tk.StringVar(value='待计算')
        self.mag_conclusion_label = self._result_label(f, textvariable=self.mag_check, style='ResultConclusion.TLabel')
        self.mag_conclusion_label.pack(fill='x', pady=(2, 4))
        top = ttk.Frame(f, style='Guide.TFrame', padding='8 4')
        top.pack(fill='x', pady=(2, 4))
        from transformer_preview_ui import open_preview
        self.mag_preview_button = ttk.Button(top, text='3D 结构预览…',
                                            command=lambda: open_preview(self))
        self.mag_preview_button.pack(side='right', padx=5)
        self.guide_mag = ttk.Label(top, text=STEP_GUIDE[2],
                                   style='Guide.TLabel')
        self.guide_mag.pack(side='left')

        from llc_magnetic_editor import LLCMagneticEditor
        self.llc_mag_editor = LLCMagneticEditor(f, self)
        body = self.mag_body = ttk.Panedwindow(f, orient='horizontal')
        body.pack(fill='both', expand=True)
        plot = ttk.Frame(body, width=620)
        right = ttk.Frame(body, width=460)
        plot.pack_propagate(False)
        right.pack_propagate(False)
        body.add(plot, weight=3)
        body.add(right, weight=2)
        def initial_split(event):
            if event.width > 400 and body.winfo_ismapped():
                body.sashpos(0, int(event.width * .52))
                body.unbind('<Configure>', split_binding)
        split_binding = body.bind('<Configure>', initial_split, add='+')
        self.fig_mag, (self.ax_mag_b, self.ax_mag_loss) = _subplots(
            2, 1, figsize=(6.0, 6.0))
        self.fig_mag.set_layout_engine('constrained')
        self.canvas_mag = self._create_result_canvas(self.fig_mag, master=plot)
        self.canvas_mag.get_tk_widget().pack(fill='both', expand=True)
        from magnetic_report_ui import MagneticReport
        self.mag_report = MagneticReport(right)
        self.mag_report.pack(fill='both', expand=True)
        self.mag_text = self.mag_report

    def _set_magnetic_report(self, p, res):
        from magnetic_report_view import build_report
        view = build_report(p, res)
        self.mag_report.render(view)
        self.mag_check.set(view['summary'])
        xf = (res.get('mag') or {}).get('transformer') or {}
        if hasattr(self, 'transformer_gap_readout') and xf.get('gap_design'):
            from transformer_gap import summary
            self.transformer_gap_readout.set(summary(xf['gap_design']))

    def _b_waveforms(self, op, wf, res):
        """B(t) waveforms of the designed magnetic device(s)."""
        md = res.get('mag') or {}
        out = []
        ind = md.get('inductor')
        if ind and ind.get('ok') and ind.get('design_enabled') is not False:
            N, Ae = ind['N'], ind['Ae']
            L, i = ind['L'] if op.get('llc') else op['L'], wf['iL']
            out.append(dict(name='电感 (L)', t=wf['t'], B=L * i / (N * Ae),
                            B_pk=ind['B_pk'], dT=ind.get('dT', 0.0)))
        xf = md.get('transformer')
        if xf and xf.get('ok'):
            if op.get('llc'):
                from llc_magnetic_model import core_linkage
                B = core_linkage(op['llc']['magnetic'],wf['i_p'],wf['i_mag'])/(xf['Np']*xf['Ae'])
                out.append(dict(name='LLC 变压器励磁',t=wf['t'],B=B,
                                B_pk=xf['B_pk'],dT=xf.get('dT',0.)))
            if op['topology'] == 'ACF-FORWARD':
                B = op['Lm_forward']*wf['i_mag']/(xf['Np']*xf['Ae'])
                out.append(dict(name='正激变压器 T', t=wf['t'], B=B,
                                B_pk=xf['B_pk'], dT=xf.get('dT',0)))
            if op['topology'] in ('FLYBACK', 'QR-FLYBACK'):
                Np, Ae = xf['Np'], xf['Ae']
                B = op['L'] * wf['i_p'] / (Np * Ae)
                out.append(dict(name='变压器 (T, 原边磁通)', t=wf['t'], B=B,
                                B_pk=xf['B_pk'], dT=xf.get('dT', 0.0)))
        return out

    def _update_mag(self, op, p, res, wf):
        try:
            if op.get('llc'):
                self.llc_mag_editor.sync()
            md = res.get('mag') or {}
            ind = md.get('inductor') or {}
            if ind.get('design_enabled') is False:
                self.ax_mag_b.clear(); self.ax_mag_loss.clear()
                self.ax_mag_b.set_axis_off()
                self.ax_mag_b.text(.5, .56, '外购成品电感 · 不进行磁芯与绕组设计',
                    transform=self.ax_mag_b.transAxes, ha='center', va='center', fontsize=12)
                rise = ind.get('dT')
                self.ax_mag_b.text(.5, .36, '温升待补 DCR、附加损耗和热阻' if rise is None else f'单颗估算温升 {rise:.1f} K · 详见磁件报告',
                    transform=self.ax_mag_b.transAxes, ha='center', va='center', fontsize=10)
                _loss_bars(self.ax_mag_loss, ['直流铜损', '用户附加损耗'], [ind['P_cu'], ind['P_extra']],
                           '成品电感已计入的损耗', ['#1558b0','#8e44ad'])
                _draw_canvas(self.canvas_mag)
                self._set_magnetic_report(p, res)
                self._update_winding(op, p, res)
                return
            Bsat = p['Bsat']
            ax_b, ax_loss = self.ax_mag_b, self.ax_mag_loss
            ax_b.clear()
            ax_loss.clear()
            ax_b.set_axis_on()

            devices = self._b_waveforms(op, wf, res)
            colors = ['#1558b0', '#8e44ad', '#c0392b']
            for dev, col in zip(devices, colors):
                t, B = dev['t'], dev['B']
                ax_b.plot(t * 1e6, B * 1e3, lw=1.1, color=col,
                          label=dev['name'])
            if devices:
                from magnetic_plot import show_flux_range
                show_flux_range(ax_b,[dev['B']*1e3 for dev in devices],Bsat*1e3)
            ax_b.set_title('磁通密度与饱和界限', fontsize=10, pad=9)
            ax_b.set_xlabel('时间 / µs', fontsize=9); ax_b.set_ylabel('B / mT', fontsize=9)
            ax_b.tick_params(labelsize=8)
            ax_b.legend(fontsize=8, loc='lower right')
            ax_b.grid(True)

            parts = []
            if md.get('inductor') and md['inductor'].get('ok'):
                ind = md['inductor']
                parts.append(('L core', ind['P_core'], ind['P_cu']))
            if md.get('transformer') and md['transformer'].get('ok'):
                xf = md['transformer']
                parts.append(('T core', xf['P_core'], xf['P_cu']))
            if parts:
                labels, values = [], []
                for name, core, copper in parts:
                    prefix = ('谐振电感' if op.get('llc') else '输出电感') if name.startswith('L') else '变压器'
                    labels.extend([prefix+' 磁芯', prefix+' 铜损'])
                    values.extend([core, copper])
                _loss_bars(ax_loss, labels, values, '磁件损耗',
                           ['#1558b0','#8e44ad']*len(parts))
            _draw_canvas(self.canvas_mag)

            self._set_magnetic_report(p, res)
            self._update_winding(op, p, res)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.mag_check.set(f'磁件显示失败。{e}')
            self.status_var.set('磁件显示失败。')

    # ============================================================ ④ loop tab
    def _build_loop_tab(self):
        f = self.tab_loop
        self.loop_view_row = ttk.Frame(f)
        self.loop_view_row.pack(fill='x', pady=(4, 3))
        self.loop_view = tk.StringVar(value='主反馈 Bode')
        self.loop_step_button = ttk.Radiobutton(
            self.loop_view_row, text='负载阶跃', style='LoopView.Toolbutton',
            variable=self.loop_view, value='反馈路负载阶跃', command=self._redraw_loop_view)
        self.loop_step_button.pack(side='left', padx=(4, 2))
        self.loop_bode_button = ttk.Radiobutton(
            self.loop_view_row, text='频率响应（Bode）', style='LoopView.Toolbutton',
            variable=self.loop_view, value='主反馈 Bode', command=self._redraw_loop_view)
        self.loop_bode_button.pack(side='left', padx=2)
        self.loop_multi_button = ttk.Radiobutton(
            self.loop_view_row, text='各路响应', style='LoopView.Toolbutton',
            variable=self.loop_view, value='各路响应', command=self._redraw_loop_view)
        from compensation_ui import open_picker
        self.comp_picker_button = ttk.Button(
            self.loop_view_row, text='标准阻容选配', style='Accent.TButton', width=0,
            command=lambda: open_picker(self))
        self.comp_picker_button.pack(side='right', padx=4)
        self.loop_view_row.bind('<Configure>', self._layout_loop_views)
        Tooltip(self.comp_picker_button, '标准阻容选配 · 比较双端环路与负载阶跃，复核补偿元件容差。')

        self.loop_bode_controls = ttk.Frame(f)
        self.loop_bode_controls.pack(fill='x')
        controls = self.loop_bode_controls
        self.loop_conclusion = tk.StringVar(value='待计算 · 环路裕度')
        self._result_label(controls, textvariable=self.loop_conclusion,
                           style='ResultConclusion.TLabel').pack(fill='x', pady=(2, 4))
        top = ttk.Frame(controls, style='Guide.TFrame', padding='8 4')
        top.pack(fill='x', pady=(2, 4))
        self.guide_loop = self._result_label(top, text=STEP_GUIDE[3],
                                    style='Guide.TLabel')
        self.guide_loop.pack(fill='x')

        # Reminder about the output-cap ESR zero (not modelled).
        self.esr_note_label = self._result_label(controls, textvariable=self.loop_esr_note,
                                        anchor='w',
                                        style='Muted.TLabel')
        self.esr_note_label.pack(fill='x', pady=(0, 3))

        tune = ttk.LabelFrame(controls, text='Venable K 因子自动整定',
                              padding=4)
        self.loop_tune_frame = tune
        tune.pack(fill='x', pady=2)
        ttk.Label(tune, text='目标穿越频率 / Hz').pack(side='left')
        self.params['fc_target'] = tk.DoubleVar(value=10.)
        self.params['fc_target_unit'] = tk.StringVar(value='k')
        self.unit_opts['fc_target'] = ['', 'k', 'M']
        ttk.Entry(tune, textvariable=self.params['fc_target'], width=7).pack(side='left')
        ttk.Combobox(tune, textvariable=self.params['fc_target_unit'],
                     values=['', 'k', 'M'], width=3, state='readonly').pack(side='left')
        ttk.Label(tune, text='整定目标 PM / °').pack(side='left', padx=(12, 2))
        self.params['pm_target'] = tk.DoubleVar(value=60.0)
        ttk.Entry(tune, textvariable=self.params['pm_target'], width=5).pack(side='left')
        self.tune_type_label = ttk.Label(tune, text='类型')
        self.tune_type_label.pack(side='left', padx=(12, 2))
        self.tune_type = self.params['controller_type']
        self.cot_tune_type = tk.StringVar(value='PI')
        self.tune_type_combo = ttk.Combobox(tune, textvariable=self.tune_type,
                                           values=CONTROLLER_CHOICES, width=7, state='readonly')
        self.tune_type_combo.pack(side='left')
        ttk.Button(tune, text='自动整定', style='Accent.TButton',
                   command=self.run_auto_tune).pack(side='left', padx=10)
        self.tune_result = tk.StringVar(value='')
        ttk.Label(controls, textvariable=self.tune_result, wraplength=1000,
                  justify='left', style='Result.TLabel').pack(fill='x',pady=(0,2))
        ttk.Label(controls,textvariable=self.controller_note,style='Muted.TLabel',
                  wraplength=1000).pack(fill='x',pady=(0,3))

        self.loop_load_row = ttk.Frame(controls)
        ttk.Label(self.loop_load_row, text='负载扰动注入').pack(side='left', padx=(4, 2))
        self.loop_load_output = tk.StringVar(value='OUT1')
        self.loop_load_combo = ttk.Combobox(self.loop_load_row, textvariable=self.loop_load_output,
            values=['OUT1'], state='readonly', width=7)
        self.loop_load_combo.pack(side='left')
        self.loop_load_combo.bind('<<ComboboxSelected>>', lambda _e: self._redraw_loop_view())
        self.loop_response_note = tk.StringVar()
        response_note = ttk.Label(self.loop_load_row, textvariable=self.loop_response_note,
                  style='Muted.TLabel', wraplength=220, justify='left')
        response_note.pack(side='left', padx=8, fill='x', expand=True)
        response_note.bind('<Configure>', lambda e: response_note.configure(wraplength=max(100,e.width-10)))
        self.loop_step_caption = tk.StringVar()
        self.loop_step_note = self._result_label(f, textvariable=self.loop_step_caption,
            style='ResultConclusion.TLabel', anchor='w')
        self._loop_step_tooltip = Tooltip(self.loop_step_note, '')
        self.canvas_loop_step = None

        self.fig_loop, self.ax_loop = _subplots(2, 2, figsize=(11.5, 6.6))
        self.canvas_loop = self._create_result_canvas(self.fig_loop, master=f)
        self.canvas_loop.get_tk_widget().pack(fill='both', expand=True)

    def run_auto_tune(self):
        """Venable K-factor design from target crossover / phase margin.

        Explicit II/III selections are independent of VM/PCM. Auto keeps
        the legacy default (VM -> III, PCM -> II)."""
        try:
            p = self.get_params()
            p.update(self._rcd_parameters())
            if p['topology']=='LLC' or self._cot_active():
                self._queue_pi(p)
                return
            if p.get('feedback_mode')=='PSR-MP6005':
                self._psr_auto_tune(p)
                return
            current = self._last if self._snapshot_valid else None
            if p.get('coupling_config',{}).get('enabled') and (current is None or current['p'] != p):
                self.tune_result.set('请先等待当前参数的后台工作点计算完成，再整定。')
                return
            coupled = bool(current and current['op'].get('coupled_solution') is not None)
            if coupled:
                if p != current['p']:
                    self.tune_result.set('请先等待当前参数的工作点计算完成，再整定。')
                    return
                signature = parameter_signature(p)
                if signature != self._loop_signature:
                    self._loop_tune_pending = signature
                    self._queue_coupled_loop(p, current['op'])
                    self.tune_result.set('正在后台建立当前耦合环路，完成后整定；编辑参数会取消。')
                    return
                if self._loop_error:
                    raise ValueError(self._loop_error)
                Gvc, _Gc, _Go = self._loop_models
            else:
                Gvc, _Gc, _Go = self.calculate_transfer_functions(p,
                    current['op'] if current and current['p'] == p else None)
            fc = self.params['fc_target'].get() * self.units[self.params['fc_target_unit'].get()]
            pm = self.params['pm_target'].get()
            clamp_note = ''
            metadata = getattr(Gvc, '_loop_metadata', {})
            if metadata.get('experimental'):
                if metadata['inner_spectral_radius'] >= 1:
                    raise ValueError('周期内环谱半径 ≥1，请先修正斜坡补偿或工况，未写入外环参数')
            if p['topology'] == 'ACF-FORWARD':
                limit = compute_operating_point(p)['fc_recommended_max']
                if fc > limit:
                    fc = limit
                    self.set_param('fc_target', fc)
                    clamp_note = f'  | 有源钳位谐振限制: fc 已降至 {fc:.0f} Hz'
            f_lim = (compute_operating_point(p)['f_sw']
                     if p['topology'] == 'QR-FLYBACK' else p['f_sw'])
            if fc > f_lim / 6.0:
                fc = f_lim / 6.0
            kind = resolve_controller_type(p['controller_type'],p['control_mode'])
            r = kfactor_tune(Gvc, fc, pm, kind)
            if not r['feasible']:
                self.tune_result.set(f"{CONTROLLER_NAMES[kind]}无法达到此目标：所需相位提升 "
                                     f"{r['boost_required']:.2f}°；请调整 fc/PM 或选择其它类型。参数未写回。")
                return
            if metadata.get('experimental'):
                from loop_tuning import analyze_loop
                tuned = dict(p, controller_type=kind)
                tuned.update({key:r[key] for key in ('KP','fz1','fz2','fp1','fp2') if r.get(key) is not None})
                candidate = make_compensator(tuned).get_transfer_function()
                verified = analyze_loop(tuned, (Gvc, candidate, Gvc*candidate))
                if (not verified['closed_loop_stable'] or verified['fc'] is None or
                        verified['min_pm'] is None or verified['min_pm'] < pm-1):
                    raise ValueError('候选补偿未通过闭环极点/全部穿越校验，参数未写入；请降低 fc 或调整类型')
                self.set_param('fc_target', fc)
            for key in ('KP','fz1','fz2','fp1','fp2'):
                if r.get(key) is not None:
                    self.set_param(key,r[key])
            if kind=='type2' and self.comp_dir.get()=='fwd':
                self.comp_type2.set(False)
            warn = ''
            try:
                tuned = dict(p,controller_type=kind)
                tuned.update({key:r[key] for key in ('KP','fz1','fz2','fp1','fp2') if r.get(key) is not None})
                Gc_b = make_compensator(tuned)
                wv = np.logspace(np.log10(2 * np.pi * min(10., fc/100)),
                                 np.log10(2 * np.pi * (metadata.get('frequency_limit') or max(f_lim*10, 1e6))), 6000)
                mv, _pv, wv = ct.bode(Gvc * Gc_b.get_transfer_function(),
                                      omega=wv, dB=False, Hz=False, plot=False)
                mv = np.asarray(mv).ravel()
                wv = np.asarray(wv).ravel()
                mdb = 20 * np.log10(mv)
                crosses = []
                for i in range(len(mdb) - 1):
                    if mdb[i] >= 0 >= mdb[i + 1]:
                        crosses.append(float(np.interp(
                            0, mdb[i:i + 2][::-1], wv[i:i + 2][::-1]))
                            / (2 * np.pi))
                if crosses:
                    fc_near = min(crosses, key=lambda f: abs(np.log10(f / fc)))
                    if abs(np.log10(fc_near / fc)) > 0.15:
                        g1 = abs(Gvc(1j * 2 * np.pi * fc * 1.2))
                        g2 = abs(Gvc(1j * 2 * np.pi * fc / 1.2))
                        slope = (20 * np.log10(g1 / g2)
                                 / np.log10(1.2 ** 2))
                        warn = (f'  [0-dB 穿越点在 {fc_near:.0f} Hz, 非目标 '
                                f'{fc:.0f} Hz; fc 处对象斜率 {slope:+.0f} '
                                f'dB/dec — 请把 fc 移到对象下降斜面上]')
            except Exception:
                pass
            self.tune_result.set(
                f"type {r['comp_type']}: boost={r['boost']:.1f}°, K={r['K']:.2f}, "
                + f"KP={r['KP']:.4g}, fz={r['fz1']:.3g} Hz, fp={r['fp1']:.3g} Hz"
                + warn + clamp_note)
            self.schedule_update()
        except Exception as e:
            self.tune_result.set(f'auto-tune error: {e}')

    def _cancel_pi(self, *, close=False):
        worker = getattr(self, '_pi_worker', None)
        if worker is None:
            return
        if self._pi_poll is not None:
            self.root.after_cancel(self._pi_poll)
            self._pi_poll = None
            if not close:
                self.tune_result.set('后台 PI 整定已取消，保留原参数。')
        if close:
            worker.close()
            self._pi_worker = None
        else:
            worker.invalidate()

    def _queue_pi(self, p):
        from design_engine.pi_tuning import tune_pi
        if getattr(self, '_pi_worker', None) is None:
            self._pi_worker = LatestCalculationWorker(cache_size=0)
            self._pi_poll = None
        self._cancel_pi()
        self._pi_revision = getattr(self, '_design_load_revision', 0)
        self._pi_worker.submit('pi', p, tune_pi)
        self.tune_result.set('正在后台整定 PI，编辑参数会取消本次整定。')
        self._pi_poll = self.root.after(40, self._finish_pi)

    def _finish_pi(self):
        self._pi_poll = None
        worker = self._pi_worker
        if self._closing or worker is None:
            return
        try:
            job = worker.results.get_nowait()
        except queue.Empty:
            self._pi_poll = self.root.after(40, self._finish_pi)
            return
        try:
            current = self.get_params()
            current.update(self._rcd_parameters())
            if (not worker.is_current(job.generation)
                    or self._pi_revision != getattr(self, '_design_load_revision', 0)
                    or parameter_signature(job.parameters) != parameter_signature(current)):
                self.tune_result.set('输入已变更，未写入旧整定结果。')
                return
            if job.error is not None:
                raise job.error
            value = job.value
            for key, number in value['updates'].items():
                self.set_param(key, number)
            label = f"{value['kind']} PI  fc={value['fc']:.0f} Hz / PM={value['pm']:.1f}°"
            if value['kind'] == 'COT':
                label += (f"   Kp={value['updates']['cot_kp_hz']:.4g} Hz"
                          f"   Ki={value['updates']['cot_ki_hz_per_s']:.4g} Hz/s")
            else:
                label += '。两端沿用同一组 PI。'
            self.tune_result.set(label)
            self.schedule_update()
        except Exception as exc:
            self.tune_result.set(f'PI 整定失败。{exc}')

    def _layout_loop_views(self, event=None):
        width = event.width if event is not None else self.loop_view_row.winfo_width()
        space = width / self._font_k
        if space < 195:
            labels = ('阶跃', 'Bode', '各路', '选配')
        elif space < 335:
            labels = ('阶跃', 'Bode', '各路', '阻容选配')
        else:
            labels = ('负载阶跃', '频率响应（Bode）', '各路响应', '标准阻容选配')
        for button, text in zip((self.loop_step_button, self.loop_bode_button,
                                 self.loop_multi_button, self.comp_picker_button), labels):
            if button.cget('text') != text:
                button.configure(text=text)
        if getattr(self, '_step_captions', None):
            caption = self._step_captions[int(space < 305)]
            if self.loop_step_caption.get() != caption:
                self.loop_step_caption.set(caption)

    def _redraw_loop_view(self):
        if self._snapshot_valid and self._last:
            self._update_loop(self._last['p'])
        elif self.loop_view.get() == '反馈路负载阶跃':
            self._draw_loop_load_step(dict(available=False, reason='请先完成当前工况的设计计算。'))
        else:
            self._show_loop_canvas(self.canvas_loop)

    def _show_loop_canvas(self, canvas):
        if canvas is self.canvas_loop_step:
            self.loop_bode_controls.pack_forget()
            if not self.loop_step_note.winfo_manager():
                self.loop_step_note.pack(fill='x', padx=4, after=self.loop_view_row)
        else:
            self.loop_step_note.pack_forget()
            if not self.loop_bode_controls.winfo_manager():
                self.loop_bode_controls.pack(fill='x', after=self.loop_view_row)
        for existing in (self.canvas_loop, self.canvas_loop_step):
            if existing is not None and existing is not canvas:
                existing.get_tk_widget().pack_forget()
        widget = canvas.get_tk_widget()
        if not widget.winfo_manager():
            widget.pack(fill='both', expand=True)

    def _draw_loop_load_step(self, data):
        from loop_charts import draw_feedback_load_step

        if self.canvas_loop_step is None:
            self.fig_loop_step, self.ax_loop_step = _subplots(1, 2, figsize=(11.5, 4.4))
            self.canvas_loop_step = self._create_result_canvas(self.fig_loop_step, master=self.loop_view_row.master)
        if data.get('available'):
            rise, fall = data['rise'], data['fall']
            port = f"OUT{data['feedback_output']}"
            drop, peak = _result_si(rise['droop_V'], 'V'), _result_si(fall['overshoot_V'], 'V')
            self._step_captions = (f"{port} · 升载压降 {drop} · 降载过冲 {peak}",
                                   f"{port}  ↓{drop}  ↑{peak}")
            self._layout_loop_views()
        else:
            self._step_captions = None
            self.loop_step_caption.set(f"待复核 · {data.get('reason', '本工况没有有效的负载阶跃结果。')}")
        self.loop_esr_note.set((
            '平均小信号估算 · 只扰动并显示所选反馈路。'
            '恢复容差为额定点端口电压的 0.1% 与本次峰值偏移的 2% 取较大值。'
            + data.get('notes', '')) if data.get('available') else data['reason'])
        full_caption = self._step_captions[0] if self._step_captions else ''
        self._loop_step_tooltip.text = '\n'.join(filter(None, (full_caption, data.get('warning'), self.loop_esr_note.get())))
        draw_feedback_load_step(self.ax_loop_step, data)
        self.fig_loop_step.tight_layout()
        self._show_loop_canvas(self.canvas_loop_step)
        _draw_canvas(self.canvas_loop_step)

    def _queue_coupled_loop(self, p, op):
        signature = parameter_signature(p)
        generation = getattr(self, '_loop_request_generation', None)
        if self._loop_pending_signature == signature and generation is not None and self._calculation_worker.is_current(generation):
            return
        engine_p = self._last.get('calculation_params', p) if self._last and self._last['p'] == p else p
        def calculate(snapshot, _cancelled):
            from plants import build_loop_models
            from loop_tuning import analyze_loop
            models, plant = build_loop_models(engine_p, op)
            return dict(models=models, plant=plant, loop=analyze_loop(engine_p, models, op))
        self._loop_pending_signature = signature
        if str(self.cross_button.cget('state')) == 'disabled':
            self._mark_cross_regulation_stale()
        self._loop_request_generation = self._calculation_worker.submit('coupled_loop', p, calculate, cache=True)
        for var in self.margin_info.values():
            var.set('环路: 后台计算中')
        self.loop_esr_note.set('正在按当前绕组与采样条件建立低频环路。')
        self._ensure_calculation_poll()

    def _finish_coupled_loop(self, job):
        if not self._snapshot_valid or not self._last or job.parameters != self._last['p']:
            return
        signature = parameter_signature(job.parameters)
        self._loop_pending_signature = None
        self._loop_signature = signature
        self._loop_error = str(job.error) if job.error is not None else None
        self._loop_result = job.value['loop'] if job.error is None else None
        self._loop_models = job.value['models'] if job.error is None else None
        if job.error is None:
            self._last_plant = job.value['plant']
        if self._loop_tune_pending == signature:
            self._loop_tune_pending = None
            if job.error is None:
                self.run_auto_tune()
                return
            self.tune_result.set('auto-tune error: '+str(job.error))
        self._update_loop(job.parameters, draw=False)
        self._rendered_tabs.discard(self.nb.index(self.tab_loop))
        self._rendered_tabs.discard(self.nb.index(self.tab_review))
        self._refresh_visible_tab()

    def _update_loop(self, p, draw=True, *, refresh_review=True):
        from loop_tuning import analyze_loop
        from design_checks import check_catalog
        try:
            current = self._last
            op = current['op'] if current and current['p'] == p else compute_design(p)['op']
            signature=parameter_signature(p)
            if current and current['p'] == p and (op.get('coupled_solution') is not None or
                    (p.get('feedback_mode')=='PSR-MP6005' and op.get('regulation_region')=='PWM')):
                if signature != self._loop_signature:
                    self._queue_coupled_loop(p, op)
                    if draw:
                        if self.loop_view.get() == '反馈路负载阶跃':
                            self._draw_loop_load_step(dict(available=False, reason='正在后台建立多路低频环路…'))
                            return
                        self._show_loop_canvas(self.canvas_loop)
                        self.loop_response_note.set('')
                        for axis in self.ax_loop.flat:
                            axis.clear(); axis.text(.5, .5, '正在后台建立多路低频环路…',
                                ha='center', va='center', transform=axis.transAxes, fontsize=10)
                        _draw_canvas(self.canvas_loop)
                    return
                if self._loop_error:
                    raise ValueError(self._loop_error)
            loop=getattr(self,'_loop_result',None)
            if signature!=self._loop_signature or loop is None:
                models = self.calculate_transfer_functions(p, op)
                self._loop_models = models
                loop = analyze_loop(current.get('calculation_params', p) if current and current['p'] == p else p, models, op)
                self._loop_result = loop
                self._loop_signature=signature
            self._control_ready=True
            if current and current['p'] == p:
                current['loop'] = loop
                current['res']['loop'] = loop
                current['checks'] = check_catalog(current.get('calculation_params', p), current['res'], loop)
                if refresh_review and self.nb.select() == str(self.tab_review):
                    self._refresh_acceptance()
            fc, pm, gm = loop['fc'], loop['pm'], loop['gm_db']
            self.margin_info['pm'].set(f'相位裕度 {pm:.1f}°' if pm is not None else '相位裕度未定义')
            self.margin_info['gm'].set(f'增益裕度 {gm:.1f} dB' if gm is not None else
                '增益裕度未检出' if loop.get('gm_scan_limited') or loop.get('gm_band_limited') else '增益裕度无有限值')
            self.margin_info['fc'].set(f'穿越频率 {_result_si(fc, "Hz")}' if fc is not None else '穿越频率未检出')
            minimum = loop['min_pm']
            if minimum is None or not np.isfinite(minimum):
                verdict = '待复核 · 相位裕度未定义'
            elif phase_margin_review_reason(loop):
                verdict = f'最小相位裕度估算 {minimum:.6g}° · 初选参考，采样待复核'
            else:
                state = '满足' if phase_margin_passes(minimum) else '未达标'
                verdict = f'最小相位裕度 {minimum:.6g}° · {state}（验收 > {MIN_PHASE_MARGIN_DEG:g}°）'
            if loop.get('closed_loop_stable') is False:
                verdict = '模型闭环不稳定 · '+verdict
            if op['topology']=='QR-FLYBACK':
                verdict='QR 低频等效 · '+verdict
            self.loop_conclusion.set(' · '.join((verdict, self.margin_info['fc'].get(), self.margin_info['gm'].get())))
            note = '理想电容模型未包含 ESR 零点；低频平均模型结果须经仿真和 FRA 复核。'
            if op.get('outputs'):
                note += f" 当前为 OUT{op['feedback_output']}，采用刚性匝比能量等效，不验证各路独立负载动态。"
            if loop.get('model'):
                model = loop['model']
                feedback_output = model.get('feedback_output', op.get('feedback_output', 1))
                note = f"反馈路：OUT{feedback_output}。"+model['assumptions']
                if model.get('frequency_limit'):
                    note += f" 有效频带 ≤{model['frequency_limit']:.0f} Hz，建议 fc ≤{model['recommended_fc_max']:.0f} Hz。"
                if not loop['closed_loop_stable']:
                    note += ' ⚠ 近似闭环含非稳定极点，不能仅凭 PM 判稳。'
            if p.get('feedback_mode')=='PSR-MP6005' or uses_dcm_peak_energy(p,op):
                note = self._last_plant.model_note
            if p['topology'] == 'ACF-FORWARD':
                note = f"正激采用低频 Buck 派生模型，不含钳位完整动态。建议 fc ≤ {fmt_eng(op['fc_recommended_max'], 'Hz')}。"
            if op['mode'] != 'CCM' and p.get('feedback_mode')!='PSR-MP6005' and not self._cot_active() and not op.get('llc') and not op.get('coupled_solution') and not uses_dcm_peak_energy(p,op):
                note += ' 当前采用低频单极点 DCM 近似。'
            if fc is None:
                note += ' 扫描范围内无下降穿越，不能用扫描末端作为 fc。'
            if len(loop['all_crosses']) > 1:
                note += f" 检出 {len(loop['all_crosses'])} 个穿越；显示靠近目标的一项，检查取全部穿越的最小 PM。"
            self.loop_esr_note.set(note)
            multi = loop.get('multi_output')
            if multi:
                if not self.loop_multi_button.winfo_manager():
                    self.loop_multi_button.pack(side='left', padx=2)
            else:
                self.loop_multi_button.pack_forget()
                if self.loop_view.get() == '各路响应':
                    self.loop_view.set('主反馈 Bode')
            if multi and self.loop_view.get() == '各路响应':
                if not self.loop_load_row.winfo_manager():
                    self.loop_load_row.pack(fill='x', pady=(0, 3))
                values = [f'OUT{r["id"]}' for r in multi['outputs']]
                self.loop_load_combo.configure(values=values, state='readonly' if multi['load'] is not None else 'disabled')
                if self.loop_load_output.get() not in values:
                    self.loop_load_output.set(values[0])
                self.loop_response_note.set('负载增大为正；只作局部小信号' if multi['load'] is not None else '理想匝比参考响应；无负载矩阵')
            else:
                self.loop_load_row.pack_forget()
                self.loop_response_note.set('')
            if not draw:
                return
            if self.loop_view.get() == '反馈路负载阶跃':
                self._draw_loop_load_step(loop['load_step'])
                return
            self._show_loop_canvas(self.canvas_loop)
            if multi and self.loop_view.get() == '各路响应':
                from loop_charts import draw_multi_output_response
                draw_multi_output_response(self.ax_loop, loop, int(self.loop_load_output.get()[3:]))
                self.fig_loop.tight_layout()
                _draw_canvas(self.canvas_loop)
                return
            f = loop['f']
            gains, phases = loop['gains'], loop['phases']
            ax = self.ax_loop
            for a in ax.flat:
                a.clear(); a.set_axis_on()
            labels = ('发脉冲频率 → 反馈电容端', 'COT PI') if self._cot_active() else ('Gvc 对象', 'Gc 补偿器')
            for i, label in enumerate(labels):
                ax[0, 0].semilogx(f, 20*np.log10(np.maximum(np.abs(gains[i]), 1e-300)), label=label)
                ax[0, 1].semilogx(f, phases[i], label=label)
            ax[0, 0].set(title='对象与补偿器幅频', ylabel='dB')
            ax[0, 1].set(title='对象与补偿器相频', ylabel='deg')
            ax[1, 0].semilogx(f, 20*np.log10(np.maximum(np.abs(gains[2]), 1e-300)), label='开环 T')
            ax[1, 1].semilogx(f, phases[2], label='开环相位')
            ax[1, 0].axhline(0, color='#b54a4a', ls='--', lw=.8)
            ax[1, 1].axhline(-180, color='#b54a4a', ls='--', lw=.8)
            ax[1, 0].set(title='开环幅频', ylabel='dB', xlabel='Hz')
            ax[1, 1].set(title='开环相频', ylabel='deg', xlabel='Hz')
            for c in loop['all_crosses']:
                for a in ax[1]:
                    a.axvline(c['fc'], color='#4C8A79', ls='--', lw=.8)
            target = p.get('fc_target', 0)
            if target > 0:
                ax[1, 0].axvline(target, color='#8677B2', ls=':', label='目标 fc')
            for a in ax.flat:
                a.legend(fontsize=8); a.grid(True, alpha=.3)
            self.fig_loop.tight_layout()
            _draw_canvas(self.canvas_loop)
        except Exception as e:
            self.loop_conclusion.set('环路计算失败。')
            self.status_var.set(f'环路计算失败。{e}')
            self._loop_result = None
            # A failed current numerical model is a completed error, not a
            # reason to resubmit the same job on every tab refresh.
            self._loop_signature = parameter_signature(p) if self._loop_error else None
            for var in self.margin_info.values(): var.set('环路: 未计算')
            self.loop_esr_note.set(str(e))
            if draw:
                if self.loop_view.get() == '反馈路负载阶跃':
                    self._draw_loop_load_step(dict(available=False, reason=str(e)))
                else:
                    self._show_loop_canvas(self.canvas_loop)
                    for axis in self.ax_loop.flat:
                        axis.clear(); axis.text(.5,.5,str(e),ha='center',va='center',wrap=True,transform=axis.transAxes,fontsize=9)
                    _draw_canvas(self.canvas_loop)
            if self._last:
                self._last['loop'] = None
                self._last['res']['loop'] = None
                self._last['checks'] = check_catalog(self._last.get('calculation_params', p), self._last['res'], loop_error=str(e))
                if refresh_review and self.nb.select() == str(self.tab_review):
                    self._refresh_acceptance()

    @staticmethod
    def _find_crossover(mag, omega, fc_target=None):
        """All 0-dB crossings; prefer the one closest to fc_target (the
        designed crossover), otherwise the highest one (dominant pole)."""
        mag_db = 20 * np.log10(mag)
        cross = []
        for i in range(len(mag_db) - 1):
            if mag_db[i] >= 0 >= mag_db[i + 1]:
                w = float(np.interp(0, mag_db[i:i + 2][::-1], omega[i:i + 2][::-1]))
                cross.append(w)
        if not cross:
            return None
        if fc_target and fc_target > 0:
            return min(cross, key=lambda w: abs(w - 2 * np.pi * fc_target))
        return cross[-1]

    # ============================================================ cap-ripple 6
    def _build_cap_tab(self):
        from capacitor_ui import CapacitorResultsTable

        f = self._build_results_scroll(self.tab_cap, 'cap')
        self.cap_summary = tk.StringVar(value='待计算')
        self._result_label(f, textvariable=self.cap_summary,
                           style='ResultConclusion.TLabel').pack(fill='x', pady=(2, 4))
        guide = ttk.Frame(f, style='Guide.TFrame', padding='8 4')
        guide.pack(fill='x', pady=(2, 4))
        self._result_label(guide,
                  text='下表列出每颗电容的纹波电流与损耗。并联支路按各频点的复阻抗分流。',
                  style='Guide.TLabel').pack(fill='x')
        self.cap_results_table = CapacitorResultsTable(f)
        self.cap_results_table.pack(fill='x', padx=6, pady=(3, 6))
        self.fig_cap, (self.ax_cap_tot, self.ax_cap_band) = _subplots(
            2, 1, figsize=(11.5, 7.0))
        self.canvas_cap = self._create_result_canvas(self.fig_cap, master=f)
        self.canvas_cap.get_tk_widget().pack(fill='both', expand=True)
        self._bind_result_overview('cap', self.canvas_cap)
        self._build_output_result_host(f, 'cap')

    def _update_cap(self, op, p, res):
        try:
            ra = res['capacitors']
            multiple = bool(res.get('outputs'))
            self.cap_results_table.refresh(res)
            lead = '共享输入' if multiple else '输入'
            parts = [f"{lead}电容组 {_result_si(ra['total_in'], 'A')} RMS / {_result_si(res['P_cap_in'], 'W')}"]
            if multiple:
                parts.extend(f"OUT{row['id']}{'（反馈路）' if row['id']==op['feedback_output'] else ''} "
                             f"{_result_si(row['capacitors']['total_out'], 'A')} RMS / {_result_si(row['P_cap'], 'W')}"
                             for row in res['outputs'])
            else:
                parts.append(f"输出电容组 {_result_si(ra['total_out'], 'A')} RMS / {_result_si(ra['output']['loss_W'], 'W')}")
            self.cap_summary.set(' · '.join(parts))
            self._draw_cap(ra, shared_only=multiple)
            self._update_output_result_cards('cap', op, res)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.cap_summary.set(f'电容纹波显示失败。{e}')
            self.status_var.set('电容纹波显示失败。')

    def _draw_cap(self, ra, shared_only=False):
        # Separate panels retain every harmonic value without squeezing four
        # number annotations/legend entries into each narrow frequency band.
        self.fig_cap.clear()
        self.fig_cap.set_layout_engine('constrained')
        compact = self._prepare_result_overview('cap')
        labels, vals, caps = [], [], []
        banks = (('输入', ra['input']),) if shared_only else (('输入', ra['input']), ('输出', ra['output']))
        for prefix, rail in banks:
            for i, c in enumerate(rail['caps']):
                name = f'{prefix} C{i+1}'
                labels.append(f"{name} · {fmt_eng(c['C'],'F')}")
                vals.append(c['total'])
                caps.append((name, c, rail['labels']))
        columns = 1 if compact else 2
        band_rows = (len(caps)+columns-1)//columns
        height = round(max(700, max(280,28*len(caps))+240*band_rows)*max(1,self._font_k*13/20))
        self._result_overview_heights['cap']=height
        self.fig_cap.set_size_inches(self.fig_cap.get_figwidth(), height/self.fig_cap.dpi, forward=False)
        self.canvas_cap.get_tk_widget().configure(height=height)
        gs = self.fig_cap.add_gridspec(1+band_rows, columns,
                                      height_ratios=[max(1.1,len(caps)/9)]+[1]*band_rows)
        ax_t = self.fig_cap.add_subplot(gs[0, :])
        palette = ['#d62728', '#1f77b4', '#2ca02c', '#9467bd','#e08214','#008b8b']
        colors=[palette[i%len(palette)] for i in range(len(caps))]
        bars = ax_t.barh(np.arange(len(vals)), vals, color=colors[:len(vals)], height=.6)
        ax_t.set_yticks(np.arange(len(vals)), labels, fontsize=9)
        ax_t.invert_yaxis()
        ax_t.set_xlim(0, max(max(vals, default=0)*1.25, .01))
        ax_t.bar_label(bars, fmt='%.3f', fontsize=9, padding=4)
        title = f"共享输入电容纹波电流 · 银行 {ra['total_in']:.3f} A rms（只计一次）" if shared_only else f"电容总纹波电流 · 输入 {ra['total_in']:.3f} A / 输出 {ra['total_out']:.3f} A"
        ax_t.set(title=title,
                 xlabel='RMS / A')
        ax_t.title.set_fontsize(10)
        ax_t.xaxis.label.set_size(9)
        ax_t.tick_params(axis='x', labelsize=8)
        ax_t.grid(False)
        ax_t.grid(True, axis='x', alpha=.55)
        self.ax_cap_tot = ax_t
        self.ax_cap_band = []
        for k, (name, c, bands) in enumerate(caps):
            ax = self.fig_cap.add_subplot(gs[1+k//columns, k%columns])
            x = np.arange(len(bands))
            ax.bar(x, c['bands'], color=colors[k], width=.75)
            # Sparse horizontal ticks rather than 22 rotated band labels.
            # Leave at least four bars between labels, including both edges.
            # The first subharmonic label otherwise collides with "1f".
            ticks = np.unique(np.r_[np.arange(0, max(len(bands)-4, 1), 4), len(bands)-1])
            ax.set_xticks(ticks, [bands[i] for i in ticks], fontsize=8)
            ax.set_title(f'{name} · 各频带 RMS', fontsize=10, pad=8)
            ax.set_ylabel('A', fontsize=9)
            ax.tick_params(axis='y', labelsize=8)
            ax.margins(y=.18)
            ax.grid(False)
            ax.grid(True, axis='y', alpha=.55)
            self.ax_cap_band.append(ax)
        self._scale_result_text('cap')
        _draw_canvas(self.canvas_cap)

    # ============================================================ RCD (RC) clamp
    def _build_rcd_tab(self):
        from scrollable_results import ScrollableResults

        scroll = ScrollableResults(self.tab_rcd)
        scroll.pack(fill='both', expand=True)
        f = scroll.content
        self.rcd_result = tk.StringVar(value='待计算')
        headline = self._result_label(f, textvariable=self.rcd_result, style='ResultConclusion.TLabel')
        headline.pack(fill='x', pady=(2, 4))
        self.fig_rcd, self.ax_rcd = _subplots(1, 2, figsize=(11.2, 5.4))
        self.canvas_rcd = self._create_result_canvas(self.fig_rcd, master=f)
        self.canvas_rcd.get_tk_widget().pack(fill='x', pady=(0, 4))
        _expand_paired_plots(scroll, self.canvas_rcd, self.ax_rcd, headline)

        self.guide_rcd = self._result_label(f,
            text='波形显示原边漏感尖峰和钳位电容电压。参数见左侧「功率级与钳位」。', style='Muted.TLabel')
        self.guide_rcd.pack(fill='x', padx=8, pady=3)
        self.rcd_detail = tk.StringVar()
        self._result_label(f, textvariable=self.rcd_detail, style='Muted.TLabel').pack(fill='x', padx=8, pady=3)

    def _update_rcd(self, op, p):
        """Standalone RCD (RC) clamp tab.  Inputs from the tab (K/Kc/dC); the
        rest comes from the current design operating point."""
        try:
            ax = self.ax_rcd
            for a in ax:
                a.clear()
            topo = op['topology']
            if topo == 'ACF-FORWARD':
                self._update_active_clamp(op, p)
                return
            if topo not in ('FLYBACK', 'QR-FLYBACK'):
                self.rcd_result.set('当前拓扑无 RCD 钳位结果。')
                self.rcd_detail.set('')
                _draw_canvas(self.canvas_rcd)
                return
            from flyback_clamp import rcd_components
            rcd = rcd_components(op,p)
            guide = ('按耦合矩阵计算换流。耦合系数见左侧「磁件与温升」。' if op.get('coupled_model') else
                     '按漏感包络估算钳位电压与损耗。')
            self.guide_rcd.configure(text=guide + '左侧「功率级与钳位」可调参数。电容电压按 RC 小纹波模型重建，Q1 电压沿用功率级波形。')
            ratio = (f"（占钳位电压的 {rcd['dV_clamp']/rcd['V_clamp']:.1%}）"
                     if rcd['V_clamp'] > 0 else '')
            leakage = '由矩阵求解' if rcd['L_leak'] is None else f"{rcd['L_leak']*1e6:.4g} µH"
            self.rcd_result.set(
                f"钳位电压 {rcd['V_clamp']:.1f} V · 电阻损耗 {rcd['P_res']:.3f} W · "
                f"电阻 {rcd['R_snub'] / 1e3:.2f} kΩ · 电容 {rcd['C_snub'] * 1e9:.1f} nF")
            self.rcd_detail.set(
                f"反射电压 {rcd['V_reflect']:.1f} V · 漏感 {leakage} · "
                f"钳位电容纹波估算 {rcd['dV_clamp']:.3g} V{ratio}\n"
                + ' '.join(rcd['notes']))
            self._plot_rcd_waveform(ax, op, rcd)
            _draw_canvas(self.canvas_rcd)
        except Exception as e:
            import traceback; traceback.print_exc()
            try:
                self.rcd_result.set(f'钳位计算失败。{e}')
                self.rcd_detail.set('')
            except Exception:
                pass

    def _update_active_clamp(self, op, p):
        from active_clamp import forward_waveforms
        t = np.linspace(0, 3*op['Ts'], 3000, endpoint=False)
        wf = forward_waveforms(op, t)
        ax_v, ax_i = self.ax_rcd
        ax_v.plot(t*1e6, wf['v_sw'], label='主开关 Vds', color=ACCENT)
        ax_v.plot(t*1e6, wf['v_clamp'], label='钳位电容电压', color=WARN, ls='--')
        ax_v.axhline(op['V_clamp'], lw=.8, color=MUTED, ls=':')
        ax_v.set(title='低侧有源钳位电压 (小纹波近似)', xlabel='时间 / µs', ylabel='V')
        ax_v.legend(fontsize=9)
        ax_i.plot(t*1e6, wf['i_mag'], label='励磁电流', color='#8e44ad')
        ax_i.plot(t*1e6, wf['i_aux'], label='辅助 MOSFET 电流', color=OK, ls='--')
        ax_i.axhline(0, color=MUTED, lw=.8)
        ax_i.set(title='双极性励磁电流与钳位复位', xlabel='时间 / µs', ylabel='A')
        ax_i.legend(fontsize=9)
        self.rcd_result.set(
            f"钳位电压 {op['V_clamp']:.2f} V · MOS 漏源电压峰值估算 {op['V_sw_max']:.2f} V · "
            f"占空比 {op['D']:.1%} / 上限 {op['forward_d_max']:.1%}")
        self.rcd_detail.set(
            f"复位电压 {op['V_reset']:.2f} V · 钳位电压隆起约 {op['V_clamp_hump']:.2f} V · "
            f"励磁电流峰值 ±{op['I_mag_pk']:.3f} A · 钳位电流有效值 {op['I_clamp_rms']:.3f} A\n"
            f"钳位电容 ≥ {fmt_eng(op['C_clamp_min'], 'F')}（隆起 ≤ 5%）· "
            f"谐振频率 {fmt_eng(op['f_clamp'], 'Hz')} · 建议穿越频率 ≤ {fmt_eng(op['fc_recommended_max'], 'Hz')}\n"
            + ' '.join(op['warnings']))
        _draw_canvas(self.canvas_rcd)

    def _plot_rcd_waveform(self, ax, op, rcd):
        from flyback_clamp import rcd_capacitor_voltage
        wf = make_waveforms(op,n_cycles=3,n_pts=4096)
        t,Vd = wf['t'],wf['v_sw']
        V_plateau = op['clamp']['V_plateau']
        V_spike = op['clamp']['V_peak']
        Vc = rcd_capacitor_voltage(t, op, rcd)
        ax[0].plot(t * 1e6, Vc, lw=1.2, color='#1558b0')
        ax[0].axhline(rcd['V_clamp'], color='r', ls='--', lw=0.8,
                      label=f"平均 {rcd['V_clamp']:.1f} V")
        ax[0].fill_between(t * 1e6, rcd['V_clamp'] - rcd['dV_clamp'] / 2,
                           rcd['V_clamp'] + rcd['dV_clamp'] / 2,
                           alpha=0.15, color='#1558b0',
                           label=f"纹波估算 {rcd['dV_clamp']:.2f} V")
        ax[0].set_title('钳位电容电压')
        ax[0].set_xlabel('时间 / µs'); ax[0].set_ylabel('电压 / V')
        ax[0].legend(fontsize=9); ax[0].grid(True)
        ax[1].plot(t * 1e6, Vd, lw=1.2, color='#c0392b')
        ax[1].axhline(V_spike, color='g', ls='--', lw=0.8,
                      label=f'峰值 {V_spike:.1f} V')
        ax[1].axhline(V_plateau, color='b', ls=':', lw=0.8,
                      label=f'平台 {V_plateau:.1f} V')
        ax[1].set_title('Q1 漏源电压')
        ax[1].set_xlabel('时间 / µs'); ax[1].set_ylabel('电压 / V')
        ax[1].legend(fontsize=9); ax[1].grid(True)

    # ==================================================== ⑧ compensation RC
    COMP_TOPOS = [
        ('opamp3', '普通运放补偿网络（跟随环路页类型）'),
        ('gm3', '跨导运放补偿网络（跟随环路页类型）'),
        ('tl431nf', 'TL431+光耦 — 无快车道 (LED 接独立偏置)'),
        ('tl431f', 'TL431+光耦 — 快车道 (LED 接 Vout)'),
    ]
    # per-topology user inputs: key -> (label, default, unit options)
    COMP_INPUTS = {
        'opamp3': [('R1', '上分压电阻 R1 (Vo→FB, Ω)', 10e3, ['', 'k']),
                   ('Vref', '基准电压 V_REF, V (运放+端)', 2.5, ['', 'm'])],
        'gm3': [('R2', '下分压电阻 R2 (Ω)', 10e3, ['', 'k']),
                ('R1u', '上分压电阻 R1 (仅二型需填, Ω)', 0.0, ['', 'k']),
                ('gm', '跨导 gm (S, 典型 2m)', 2e-3, ['m', ''])],
        'tl431nf': [('R1', '上分压电阻 R1 (Ω)', 40e3, ['', 'k']),
                    ('R_LED', 'LED 电阻 R_LED (Ω)', 1e3, ['', 'k']),
                    ('CTR', '光耦 CTR (电流传输比)', 1.0, []),
                    ('Rpullup', '光耦上拉 R_pullup (Ω)', 20e3, ['', 'k']),
                    ('Copto', '光耦结电容 C_opto (F)', 2e-9, ['n', 'p'])],
        'tl431f': [('R1', '上分压电阻 R1 (Ω)', 40e3, ['', 'k']),
                   ('CTR', '光耦 CTR', 1.0, []),
                   ('Rpullup', '光耦上拉 R_pullup (Ω)', 20e3, ['', 'k']),
                   ('Copto', '光耦结电容 C_opto (F)', 2e-9, ['n', 'p'])],
    }
    # reverse mode: the FULL part set of each topology (figure naming);
    # Legacy simplified branches use zero capacitors and GHz placeholders.
    COMP_REV_INPUTS = {
        'opamp3': [('R1', 'R1 上分压 (Ω)', 10e3, ['', 'k']),
                   ('Vref', '分压参考电压 (V)', 2.5, ['', 'm']),
                   ('R2', 'R2 反馈串联 (Ω)', 10e3, ['', 'k']),
                   ('R3', 'R3 输入支路 (Ω)', 10e3, ['', 'k']),
                   ('C1', 'C1 反馈串联 (F)', 10e-9, ['n', 'p', 'u']),
                   ('C2', 'C2 反馈并联 (F, 0=简化支路)', 10e-9, ['n', 'p', 'u']),
                   ('C3', 'C3 输入支路 (F, 0=二型)', 10e-9, ['n', 'p', 'u'])],
        'gm3': [('gm', 'gm 跨导 (S)', 2e-3, ['m', '']),
                ('R1', 'R1 上分压 (Ω)', 100e3, ['', 'k']),
                ('R2', 'R2 下分压 (Ω)', 10e3, ['', 'k']),
                ('R3', 'R3 Zt串联 (Ω)', 10e3, ['', 'k']),
                ('C1', 'C1 并联R1 (F, 0=二型)', 2.2e-9, ['n', 'p', 'u']),
                ('C2', 'C2 Zt串联 (F)', 10e-9, ['n', 'p', 'u']),
                ('C3', 'C3 Zt并联 (F, 0=简化支路)', 10e-9, ['n', 'p', 'u'])],
        'tl431nf': [('CTR', 'CTR 光耦传输比', 1.0, []),
                    ('R_LED', 'R_LED (Ω)', 1e3, ['', 'k']),
                    ('Rpullup', 'R_pullup (Ω)', 20e3, ['', 'k']),
                    ('Copto', 'C_opto (F)', 2e-9, ['n', 'p']),
                    ('R1', 'R1 上分压 (Ω)', 40e3, ['', 'k']),
                    ('R2', 'R2 (FB→阴极串联) (Ω)', 40e3, ['', 'k']),
                    ('R3', 'R3 (Vout→FB串联) (Ω)', 4e3, ['', 'k']),
                    ('C1', 'C1 (FB→阴极串联) (F)', 3.8e-9, ['n', 'p', 'u']),
                    ('C2', 'C2 并联光耦 (F)', 3.3e-9, ['n', 'p', 'u']),
                    ('C3', 'C3 (Vout→FB串联) (F)', 0.4e-9, ['n', 'p', 'u'])],
        'tl431f': [('CTR', 'CTR 光耦传输比', 1.0, []),
                   ('R_LED', 'R_LED (Vout→LED) (Ω)', 200.0, ['', 'k']),
                   ('Rpullup', 'R_pullup (Ω)', 20e3, ['', 'k']),
                   ('Copto', 'C_opto (F)', 2e-9, ['n', 'p']),
                   ('R1', 'R1 上分压 (Ω)', 40e3, ['', 'k']),
                   ('C1', 'C1 (FB→阴极) (F)', 4e-9, ['n', 'p', 'u']),
                   ('R_pz', 'R_pz (并联 R_LED 的快车道支路) (Ω)', 15.0, ['', 'k']),
                   ('C_pz', 'C_pz (与 R_pz 串联) (F)', 790e-9, ['n', 'p', 'u']),
                   ('C2', 'C2 并联光耦 (F)', 1e-9, ['n', 'p', 'u'])],
    }

    def _build_comp_tab(self):
        from scrollable_results import ScrollableResults
        from topology_canvas import TopologyCanvas

        network = ttk.Frame(self.tab_comp, padding=(6, 4))
        network.pack(fill='x')
        ttk.Label(network, text='补偿网络').pack(side='left', padx=(0, 8))
        self.comp_type = tk.StringVar(value='opamp3')
        self._opto = None
        self._comp_selector = ttk.Combobox(network, textvariable=self.comp_type, width=38,
            values=[label for _k, label in self.COMP_TOPOS], state='readonly')
        self._comp_selector.pack(side='left', fill='x', expand=True)
        from optocoupler_ui import open_model
        self._opto_button = ttk.Button(network, text='光耦模型', command=lambda: open_model(self))
        self._opto_button.pack(side='right', padx=4)

        panes = ttk.Panedwindow(self.tab_comp, orient='vertical')
        panes.pack(fill='both', expand=True, padx=5, pady=(0, 4))
        self._comp_scroll = ScrollableResults(panes)
        self._comp_scroll.canvas.configure(height=335)
        panes.add(self._comp_scroll, weight=1)
        self.fig_comp, self.ax_comp = _subplots()
        self._comp_diagram_view = TopologyCanvas(
            panes, fit_label='适合窗口', preferred_height=205, expand_label='放大查看')
        panes.add(self._comp_diagram_view, weight=1)
        f = self._comp_scroll.content
        self.comp_result = tk.StringVar(value='待计算')
        res = self._comp_result_frame = ttk.LabelFrame(f, text='计算结果与回代校验', padding=6)
        res.pack(fill='x', pady=2)
        self._comp_result_label = self._result_label(res, textvariable=self.comp_result,
                                                      style='ResultConclusion.TLabel')
        self._comp_result_label.pack(fill='x')

        sel = self._comp_direction_frame = ttk.LabelFrame(f, text='计算方向', padding=4)
        sel.pack(fill='x', pady=2)
        actions = self._comp_actions = ttk.Frame(sel)
        actions.pack(fill='x', pady=3)
        self.comp_type2 = tk.BooleanVar(value=False)
        self.chk_comp_t2 = ttk.Checkbutton(sel, text='旧版简化（不含高频极点）', variable=self.comp_type2)
        self.chk_comp_t2.pack(anchor='w', padx=4)
        # design direction: forward = constants -> parts, reverse = parts ->
        # Constants written back to the loop page.
        self.comp_dir = tk.StringVar(value='fwd')
        self._comp_directions = tuple(
            ttk.Radiobutton(actions, text=label, variable=self.comp_dir, value=value,
                            command=self._on_comp_dir_change)
            for value, label in (('fwd', '由环路参数计算阻容'), ('rev', '由阻容反推环路参数')))
        self.btn_comp_fwd = ttk.Button(actions, text='计算阻容',
                                       style='Accent.TButton',
                                       command=self._run_comp_calc)
        self.btn_comp_rev = ttk.Button(actions, text='反推并写入环路页',
                                       style='Accent.TButton',
                                       command=self._run_comp_reverse)
        actions.bind('<Configure>', self._layout_comp_actions)
        self.comp_type.trace_add('write', self._on_comp_type_change)

        self.comp_inframe = ttk.LabelFrame(f, text='已知阻容与参考参数', padding=4)
        self.comp_inframe.pack(fill='x', pady=2)
        self.comp_inframe.bind('<Configure>', self._layout_comp_inputs)
        self.comp_vars = {}

        guidance = ttk.LabelFrame(f, text='计算依据', padding=6)
        guidance.pack(fill='x', pady=2)
        self._comp_notes = self._result_label(guidance, style='Muted.TLabel')
        self.guide_comp = self._result_label(guidance,
            text='正向计算由环路页的 KP、零点和极点换算阻容。'
                 '二型补偿保留高频极点，使用一个有限零点。'
                 '参考 TND381-D（TL431）与 Venable K-factor。',
            style='Guide.TLabel')
        self.guide_comp.pack(fill='x', pady=(2, 0))

        self._on_comp_dir_change()
        self.comp_type2.trace_add('write', self._schedule_feedback_redraw)
        self._comp_llc_mode = False
        self._comp_classic_guide = self.guide_comp.cget('text')

    def _on_comp_type_change(self, *_):
        # Bulk loads rebuild once, after restoring both direction and network.
        if not self._building:
            self._rebuild_comp_inputs()

    def _sync_compensation_editor(self, llc):
        if llc and self._comp_key() not in ('tl431f', 'tl431nf'):
            from example_catalog import tl431_network_key
            try:
                voltage = self.get_param('V_out')
            except (tk.TclError, ValueError):
                voltage = DEFAULT_PARAMS['V_out']
            self.comp_type.set(dict(self.COMP_TOPOS)[tl431_network_key(voltage)])
        if llc == self._comp_llc_mode:
            return
        self._comp_llc_mode = llc
        options = [label for key, label in self.COMP_TOPOS if not llc or key.startswith('tl431')]
        self._comp_selector.configure(values=options)
        if llc:
            from feedback_topology import LLC_FEEDBACK_NOTE
            self.guide_comp.configure(text=LLC_FEEDBACK_NOTE)
            self._comp_direction_frame.pack_forget()
            self.comp_inframe.pack_forget()
        else:
            self.guide_comp.configure(text=self._comp_classic_guide)
            self._comp_direction_frame.pack(fill='x', pady=2, after=self._comp_result_frame)
            self.comp_inframe.pack(fill='x', pady=2, after=self._comp_direction_frame)

    def _schedule_feedback_redraw(self, *_args):
        if self._building or self._closing:
            return
        self._invalidate_tolerance_result()
        self._rendered_tabs.difference_update(self.nb.index(page) for page in (self.tab_topology, self.tab_comp))
        if self._feedback_redraw_job is not None:
            self.root.after_cancel(self._feedback_redraw_job)
        if (self.nb.select() in (str(self.tab_topology), str(self.tab_comp))
                or self.topology_view.large_view_open or self._comp_diagram_view.large_view_open):
            self._feedback_redraw_job = self.root.after(100, self._refresh_feedback_view)
        else:
            self._feedback_redraw_job = None

    def _refresh_feedback_view(self):
        self._feedback_redraw_job = None
        self._refresh_visible_tab()

    def _on_comp_dir_change(self):
        """Direction switch: rebuild inputs and swap the action button."""
        rev = self.comp_dir.get() == 'rev'
        self.comp_inframe.configure(
            text=('补偿器阻容值（省略支路填 0）' if rev else '已知阻容与参考参数'))
        if rev:
            self.btn_comp_fwd.grid_remove()
            self.chk_comp_t2.state(['disabled'])
            self.comp_result.set('填写下方阻容参数，再点“反推并写入环路页”。')
            self._set_comp_notes(())
        else:
            self.btn_comp_rev.grid_remove()
            self.chk_comp_t2.state(['!disabled'])
        self._layout_comp_actions()
        self._rebuild_comp_inputs()

    def _layout_comp_actions(self, event=None):
        width = event.width if event is not None else self._comp_actions.winfo_width()
        button = self.btn_comp_rev if self.comp_dir.get() == 'rev' else self.btn_comp_fwd
        forward, reverse = self._comp_directions
        direction_width = sum(widget.winfo_reqwidth() + 8 for widget in self._comp_directions)
        if direction_width > width:
            rows = ((forward,), (reverse,), (button,))
        elif direction_width + button.winfo_reqwidth() + 8 > width:
            rows = ((forward, reverse), (button,))
        else:
            rows = ((forward, reverse, button),)
        for row, widgets in enumerate(rows):
            for column, widget in enumerate(widgets):
                widget.grid(row=row, column=column, columnspan=3 if len(widgets) == 1 else 1,
                            sticky='w', padx=4, pady=2)

    def _rebuild_comp_inputs(self):
        for w in self.comp_inframe.winfo_children():
            w.destroy()
        self.comp_vars = {}
        key = self._comp_key()
        is_opto = key.startswith('tl431') and self._topo_key() != 'LLC'
        self._opto_button.configure(state='normal' if is_opto else 'disabled',
            text='光耦 · 曲线' if is_opto and getattr(self, '_opto', None) is not None else '光耦模型')
        specs = (self.COMP_REV_INPUTS[key] if self.comp_dir.get() == 'rev'
                 else self.COMP_INPUTS[key])
        for pkey, label, default, units in specs:
            if pkey == 'CTR' and getattr(self, '_opto', None) is not None:
                label = '参考 CTR（1 = 100%）'
            entry_group = ttk.Frame(self.comp_inframe)
            ttk.Label(entry_group, text=label).grid(row=0, column=0, columnspan=2, sticky='w')
            v = tk.DoubleVar(value=default)
            ttk.Entry(entry_group, textvariable=v, width=10).grid(row=1, column=0, sticky='w')
            self.comp_vars[pkey] = v
            if units:
                u = tk.StringVar(value=('k' if default >= 1e3 and 'k' in units
                                        else ('n' if default >= 1e-9 and 'n' in units
                                              else ('m' if default < 1e-3 and 'm' in units else units[0]))))
                ttk.Combobox(entry_group, textvariable=u, width=3,
                             values=units, state='readonly').grid(row=1, column=1, padx=4, sticky='w')
                self.comp_vars[pkey + '_unit'] = u
                v.set(default/self.units[u.get()])
            else:
                self.comp_vars[pkey + '_unit'] = tk.StringVar(value='')
        for variable in self.comp_vars.values():
            variable.trace_add('write', self._schedule_feedback_redraw)
        self._comp_input_columns = None
        self._layout_comp_inputs()
        self._schedule_feedback_redraw()

    def _layout_comp_inputs(self, event=None):
        fields = self.comp_inframe.winfo_children()
        if not fields:
            return
        width = event.width if event is not None else self.comp_inframe.winfo_width()
        column_width = max(180, *(field.winfo_reqwidth() + 14 for field in fields))
        columns = max(1, min(3, (width - 12) // column_width))
        if columns != self._comp_input_columns:
            self._comp_input_columns = columns
            for index, field in enumerate(fields):
                row, column = divmod(index, columns)
                field.grid(row=row, column=column, sticky='nw', padx=7, pady=(1, 4))

    def _comp_key(self):
        from compensation_report import network_key
        try:return network_key(self.comp_type.get())
        except ValueError:return 'opamp3'

    def _comp_in(self, pkey):
        """User comp input as SI."""
        v = float(self.comp_vars[pkey].get())
        u = self.comp_vars.get(pkey + '_unit')
        mult = self.units.get(u.get() if u else '', 1.0)
        return v * mult

    def _set_comp_notes(self, notes):
        self._comp_notes.configure(text='\n'.join(notes))
        if notes:
            self._comp_notes.pack(fill='x', pady=(0, 4), before=self.guide_comp)
        else:
            self._comp_notes.pack_forget()

    def _run_comp_calc(self, p=None, op=None):
        """Use the same active-order RC calculation as Web and reports."""
        if p is None:
            p = self.get_params()
        if p.get('feedback_mode') == 'PSR-MP6005':
            self.comp_result.set('MP6005 原边反馈使用实际 COMP 网络。参数见左侧「反馈与补偿」。')
            self._set_comp_notes(())
            return
        try:
            from compensation_report import PARTS, compensation_snapshot, snapshot_lines
            state = self._comp_state()
            state['dir'] = 'fwd'
            if op is None:
                if self._snapshot_valid and self._last and self._last['p'] == p:
                    op = self._last['op']
                else:
                    from voltage_nodes import output_drop
                    op = dict(V_out=p['V_out'], V_feedback=p['V_out']+output_drop(p))
            data = compensation_snapshot(p, op, state)
            lines = snapshot_lines(data)
            fields = [name for name in PARTS if name in data['parts']]
            calculated, reference = [], []
            for name, line in zip(fields, lines[1:1 + len(fields)]):
                if name in data['inputs'] or name in ('Vref', 'Vout', 'C2_tot', 'R_LED_max') or '不装（' in line:
                    reference.append(line)
                else:
                    calculated.append(line)
            notes = data['notes']
            summary = lines[:1] + (['  ·  '.join(calculated)] if calculated else [])
            summary += lines[1 + len(fields):len(lines) - len(notes)]
            if data.get('command_scale',1.)!=1.:
                summary.append(f"实际 COMP 网络 KP = {data['realized']['KP']/data['command_scale']:.5g}，"
                               f"比较器指令增益 = {data['command_scale']:.4g}。")
            self.comp_result.set('\n'.join(summary))
            self._set_comp_notes((['  ·  '.join(reference)] if reference else []) + notes)
        except Exception as exc:
            self.comp_result.set(f'补偿计算失败。{exc}')
            self._set_comp_notes(())

    def _run_comp_reverse(self):
        """Reverse mode: enter the compensator RC values (figure naming) ->
        derive KP / fz / fp -> write them back into the loop controller
        entries so the loop Bode plot, margins and auto-tune fields follow."""
        self._set_comp_notes(())
        if self.get_params().get('feedback_mode')=='PSR-MP6005':
            self.comp_result.set('MP6005 请在①页输入 Rcomp/Ccomp/Cpole；不把 SSR 电路参数写入 PSR。')
            return
        try:
            key = self._comp_key()
            vin = self._comp_in
            if key.startswith('tl431') and self._opto is not None:
                from compensation_report import compensation_snapshot
                from optocoupler import summary
                from voltage_nodes import output_drop
                p = self.get_params()
                op = dict(V_out=p['V_out'], V_feedback=p['V_out']+output_drop(p))
                if self._snapshot_valid and self._last and self._last['p'] == p:
                    op = self._last['op']
                data = compensation_snapshot(p, op, self._comp_state())
                self._set_comp_notes([summary(data['opto'])])
                if not data['buildable']:
                    raise ValueError('、'.join(data['opto']['issues']) or '补偿阻容无效')
                ev = data['realized']
            elif key == 'opamp3':
                ev = compd.opamp_type3_eval(
                    vin('R1'), vin('R2'), vin('R3'),
                    vin('C1'), vin('C2'), vin('C3'))
            elif key == 'gm3':
                ev = compd.gm_type3_eval(
                    vin('gm'), vin('R1'), vin('R2'), vin('R3'),
                    vin('C1'), vin('C2'), vin('C3'))
            elif key == 'tl431nf':
                ev = compd.tl431_nf_eval(
                    vin('CTR'), vin('Rpullup'), vin('Copto'), vin('R_LED'),
                    vin('R1'), vin('R2'), vin('R3'),
                    vin('C1'), vin('C2'), vin('C3'))
            else:  # tl431f
                ev = compd.tl431_f_eval(
                    vin('CTR'), vin('Rpullup'), vin('Copto'), vin('R_LED'),
                    vin('R1'), vin('C1'), vin('R_pz'), vin('C_pz'), vin('C2'))
            from compensation_report import opamp_command_scale
            ev['KP'] *= opamp_command_scale(self.get_params(),key)
            if not ev['KP'] or not (ev['wz1'] > 0):
                raise ValueError('阻容值无效: KP/fz1 无法计算')
            updates = compd.controller_updates(ev)
            if updates['controller_type'] == 'type2':
                self.params['controller_type'].set('type2')
                for name in ('KP','fz1','fp1'):
                    self.set_param(name, updates[name])
                self.schedule_update()
                self.comp_result.set(f"标准二型已写入环路页：KP={updates['KP']:.6g}，"
                    f"fz1={fmt_eng(updates['fz1'],'Hz')}，fp1={fmt_eng(updates['fp1'],'Hz')}；"
                    '第二零极点未启用，无需远端抵消。')
                return
            # write back to the loop controller entries. A missing corner
            # (type-II network) maps to a very high frequency; the matching
            # zero/pole pair then cancels inside the 3P3Z form.
            FAR = 1e9
            corners = {'KP': ev['KP'],
                       'fz1': ev['wz1'] / (2 * np.pi),
                       'fz2': (ev['wz2'] / (2 * np.pi)
                               if np.isfinite(ev['wz2']) else FAR),
                       'fp1': (ev['wp1'] / (2 * np.pi)
                               if np.isfinite(ev['wp1']) else FAR),
                       'fp2': (ev['wp2'] / (2 * np.pi)
                               if np.isfinite(ev['wp2']) else FAR)}
            for k, v in corners.items():
                self.set_param(k, v)
            self.schedule_update()          # redraw ④ margins / Bode
            # controller type hint: a cancelled pair behaves as type 2
            cancelled = (not np.isfinite(ev['wz2'])
                         and not np.isfinite(ev['wp2']))
            hint = ('二型网络: fz2/fp2 已同置 1e9 Hz 相互抵消 (等效 type 2)'
                    if cancelled else '三型网络: 四个零极点已全部写入')
            self.comp_result.set(
                f"反推结果 → 已写入环路页:  KP = {ev['KP']:.4g}   "
                f"fz1 = {fmt_eng(corners['fz1'], 'Hz')}   "
                f"fz2 = {fmt_eng(corners['fz2'], 'Hz')}   "
                f"fp1 = {fmt_eng(corners['fp1'], 'Hz')}   "
                f"fp2 = {fmt_eng(corners['fp2'], 'Hz')}   |   {hint}   |   "
                "环路 Bode 图与裕度已更新，可在环路页查看。")
        except Exception as e:
            self.comp_result.set(f'补偿参数反推失败。{e}')

    def _update_comp(self, op, p):
        """Show the same circuit on both pages for the current input endpoint."""
        if p['topology'] == 'LLC':
            model = (self._last['res'].get('loop') or {}).get('model') or {}
            ki = model.get('llc_ki', p.get('llc_ki', 0.))
            kp = model.get('llc_kp', p.get('llc_kp', 0.))
            gains = f'Kp={kp:.5g}，Ki={ki:.5g}。' if ki > 0. else '环路页给出自动 PI 增益。'
            self.comp_result.set('LLC 外环 · '+gains+'实物补偿阻容取决于光耦接口及控制器增益。')
            self._set_comp_notes(())
        elif self.comp_dir.get() != 'rev':
            self._run_comp_calc(p, op)
        self._draw_comp_schematic(p, op)

    # ------------------------------------------ compensation reference view
    def _draw_comp_schematic(self, p=None, op=None):
        """Render the current compensation network with native symbols."""
        from textwrap import wrap

        from feedback_topology import compensation_view, draw_compensation_view
        from topology_diagram import _Schematic
        from voltage_nodes import output_drop

        if p is None:
            p = self._last['p'] if self._snapshot_valid and self._last else self.get_params(check_curve_sources=False)
        if op is None:
            op = (self._last['op'] if self._snapshot_valid and self._last else
                  dict(V_out=p['V_out'], V_feedback=p['V_out']+output_drop(p)))
        ax = self.ax_comp
        ax.clear()
        ax.set_axis_off()
        key, data, note = compensation_view(p, op, self._comp_state())
        (x0, x1, y0, y1), _ = draw_compensation_view(_Schematic(ax), p, key, data)
        ax.set_xlim(x0, x1)
        if note and p['topology'] != 'LLC':
            lines = wrap(note, 36)
            ax.text(x0+.2, y0-.3, '\n'.join(lines), fontsize=8, color=BAD, va='top')
            y0 -= .35+.58*len(lines)
        ax.set_ylim(y0, y1)
        self._comp_diagram_view.set_scene(ax, {})

    # ============================================================ efficiency
    def _build_eff_tab(self):
        from scrollable_results import ScrollableResults

        scroll = ScrollableResults(self.tab_eff)
        scroll.pack(fill='both', expand=True)
        f = scroll.content
        self.loss_summary = tk.StringVar(value='待计算')
        headline = self._result_label(f, textvariable=self.loss_summary, style='ResultConclusion.TLabel')
        headline.pack(fill='x', pady=(2, 4))
        self.fig_loss, (self.ax_lbreak, self.ax_eta) = _subplots(
            1, 2, figsize=(11.5, 5.4))
        self.canvas_loss = self._create_result_canvas(self.fig_loss, master=f)
        self.canvas_loss.get_tk_widget().pack(fill='x', pady=(2, 4))
        _expand_paired_plots(scroll, self.canvas_loss, (self.ax_lbreak, self.ax_eta), headline)
        self.loss_details = tk.StringVar()
        self._result_label(f, textvariable=self.loss_details, style='Muted.TLabel').pack(fill='x', padx=8, pady=2)
        self._result_label(f, text=ETA_NOTE, style='Muted.TLabel').pack(fill='x', padx=8, pady=2)

    def _update_eff(self, op, p, res):
        try:
            ax1, ax2 = self.ax_lbreak, self.ax_eta
            ax1.clear()
            names = ['半导体', '磁件', '输入电容 ESR', '输出电容 ESR', '采样电阻', 'RCD 钳位',
                     '输入防反', '输出防反']
            vals = [res['P_semi'],
                    res['P_mag'] if np.isfinite(res['P_mag']) else 0,
                    res['P_cap_in'], res['P_cap'], res['P_sense'], res.get('P_rcd', 0.0),
                    res.get('P_din', 0.0), res.get('P_dout', 0.0)]
            if op['topology'] == 'ACF-FORWARD':
                names[5], vals[5] = '钳位电容 ESR', res.get('P_clamp', 0)
            if res.get('psr'):
                names.append('MP6005 静态/分压'); vals.append(res['P_controller'])
            if op.get('qr_bias'):
                names.append('QR VCC 偏置与启动'); vals.append(res['P_controller'])
            if res.get('P_parasitic',0):
                names.append('布线 / RC 吸收电阻'); vals.append(res['P_parasitic'])
            _loss_bars(ax1, names, vals, f'损耗分解 · 合计 {res["P_total"]:.3f} W',
                       ['#c0392b','#8e44ad','#3498db','#2980b9','#27ae60','#e67e22','#16a085','#d35400'])

            signature = parameter_signature(p)
            if signature != self._eff_curve_signature and not self._export_after_calculation:
                self._eff_curve_signature = signature
                self._eff_curve_result = None
                if str(self.cross_button.cget('state')) == 'disabled':
                    self._mark_cross_regulation_stale()
                self._calculation_worker.submit('efficiency', p,
                                               calculate_efficiency_curve, cache=True)
                self._ensure_calculation_poll()
            self._render_efficiency_curve()

            major = max(range(len(vals)), key=vals.__getitem__)
            self.loss_summary.set(f"计算效率 {res['eta']:.2%} · 总损耗 {res['P_total']:.3f} W · "
                                  f"最大损耗项 {names[major]} {vals[major]:.3f} W")
            self.loss_details.set(f"预设效率 {op['eta_guess']:.2%} · 差值 {res['eta_delta']*100:+.2f} 个百分点 · "
                                  f"按预设效率估算输入功率 {op['P_in_est']:.3f} W · 按损耗计算输入功率 {res['P_in']:.3f} W")
            _draw_canvas(self.canvas_loss)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.loss_summary.set(f'效率显示失败。{e}')
            self.status_var.set('效率显示失败。')

    def _render_efficiency_curve(self):
        ax = self.ax_eta
        ax.clear()
        curve = self._eff_curve_result
        if curve and 'error' not in curve:
            fracs, etas = curve['fracs'], curve['etas']
            ax.plot(fracs * 100, etas * 100, 'o-', lw=1.2)
            finite = etas[np.isfinite(etas)]
            lo_ylim = (finite.min() - .05) if finite.size else .5
            ax.set_ylim(max(.05, lo_ylim) * 100, 100)
            if curve['failures']:
                ax.text(.02, .03, f"{len(curve['failures'])} 个负载点无有效解，已留空",
                        transform=ax.transAxes, fontsize=8, color=BAD,
                        bbox=dict(facecolor='white', alpha=.85, edgecolor='none'))
        else:
            text = ('负载曲线计算失败：' + curve['error']) if curve else '负载曲线正在后台逐点计算…\n可切换页面或继续编辑'
            if not curve and self._export_after_calculation:
                text = '正在准备报告负载曲线…\n本页曲线可在报告完成后重新进入计算'
            ax.text(.5, .5, text, ha='center', va='center', wrap=True,
                    transform=ax.transAxes, fontsize=9)
            if self._last and self._snapshot_valid:
                ax.plot([100], [self._last['res']['eta'] * 100], 'o', color=ACCENT)
        ax.set_title('效率与负载', fontsize=10, pad=9)
        ax.set_xlabel('负载 / %', fontsize=9)
        ax.set_ylabel('效率 / %', fontsize=9)
        ax.tick_params(labelsize=8)
        ax.grid(True)

    def cancel_calculation(self):
        self._cancel_pi()
        self._calculation_worker.invalidate()
        if self._design_ready_job is not None:
            self.root.after_cancel(self._design_ready_job)
            self._design_ready_job = None
        if self.update_timer is not None:
            self.root.after_cancel(self.update_timer)
            self.update_timer = None
        self._eff_curve_signature = None
        self._eff_curve_result = None
        self._export_after_calculation = False
        self.status_var.set('计算已取消；尚未完成的新参数没有可用结果。' if not self._snapshot_valid
                            else '后台负载曲线已取消。')
        if not self._snapshot_valid:
            self._precision_panel.pending('计算已取消 · 请重新计算')
            self._update_readings('计算已取消')
        if self._snapshot_valid:
            self._rendered_tabs.discard(self.nb.index(self.tab_eff))
            self.ax_eta.clear()
            self.ax_eta.text(.5, .5, '负载曲线已取消；重新进入本页可重新计算',
                             ha='center', va='center', transform=self.ax_eta.transAxes,
                             fontsize=9)
            _draw_canvas(self.canvas_loss)
