"""Same-clock verification of a QR rectifier waveform from independent states."""
import math

import numpy as np
from scipy.signal import find_peaks


FIELDS = (
    ('first_V', '开通命令后首峰', 'V'),
    ('first_ns', '开通命令至首峰', 'ns'),
    ('peak_V', '反压整周期最大值', 'V'),
    ('late_mean_V', '导通后段阻断中心', 'V'),
    ('excursion_V', '首峰超出阻断中心', 'V'),
    ('late_ringing_Vpp', '导通后段振铃峰峰值', 'V'),
)
SCOPE = ('阴极对阳极反压。两条波形以各自门极命令 50% 上升沿计时，保留实际时间。'
         '阻断中心及振铃使用较短导通时长的 75% 至 90% 共同窗。')
_MAX_SPACING_S = .38e-9
_MAX_CALCULATED_ON_SPACING_S = 1.e-9
_FIRST_WINDOW_S = .35e-6


def _cycle(time, voltage, on_s, period_s):
    time = np.asarray(time, dtype=float)
    voltage = np.asarray(voltage, dtype=float)
    if (time.ndim != 1 or time.shape != voltage.shape or time.size < 5 or
            not np.isfinite(time).all() or not np.isfinite(voltage).all() or
            not np.all(np.diff(time) > 0.) or not 0. < on_s < period_s or
            time[0] > 0. or time[-1] < period_s-1e-15):
        raise ValueError('缺少完整、递增的整周期反压原始样点。')
    return time, voltage


def _clip(time, voltage, start, end):
    a = np.searchsorted(time, start, side='right')
    b = np.searchsorted(time, end, side='left')
    ends = np.interp((start, end), time, voltage)
    return np.r_[start, time[a:b], end], np.r_[ends[0], voltage[a:b], ends[1]]


def _quantities(time, voltage, period, first_end, command, late):
    early, transient = _clip(time, voltage, max(0., command), first_end)
    span = np.ptp(transient)
    candidates, _ = find_peaks(transient, height=transient[0]+.5*(max(transient)-transient[0]),
                               prominence=max(.25,.05*span))
    if not candidates.size:
        raise ValueError('未找到从门极命令开始可辨认的主整流管首峰。')
    idx = candidates[0]
    tail, reverse = _clip(time, voltage, *late)
    center = np.trapezoid(reverse, tail)/(tail[-1]-tail[0])
    full = _clip(time, voltage, 0., period)[1]
    return dict(first_V=float(transient[idx]), first_ns=float((early[idx]-command)*1e9),
                peak_V=float(np.max(full)), late_mean_V=float(center),
                excursion_V=float(transient[idx]-center), late_ringing_Vpp=float(np.ptp(reverse)))


def _correlation(left, right):
    left = left - np.mean(left)
    right = right - np.mean(right)
    scale = np.linalg.norm(left) * np.linalg.norm(right)
    return float(np.clip((left @ right)/scale,-1.,1.)) if scale > 0. else None


def _plot_projection(time, values):
    if len(time) <= 8000:
        return dict(time_s=time.tolist(), reverse_V=values.tolist())
    bounds = np.searchsorted(time, np.linspace(time[0],time[-1],4000))
    indices = [0,len(time)-1]
    for a,b in zip(bounds[:-1],bounds[1:]):
        if a<b:
            indices.extend((a+np.argmin(values[a:b]),a+np.argmax(values[a:b])))
    indices = np.unique(indices)
    return dict(time_s=time[indices].tolist(), reverse_V=values[indices].tolist())


def pair_cycle(design, native, *, timing_resolution_s):
    """Pair raw samples. Timing resolution comes from the declared controller."""
    ton, period = native['on_s'], native['period_s']
    calc_on, calc_period = design['on_s'], design['period_s']
    if (not math.isfinite(timing_resolution_s) or timing_resolution_s <= 0. or
            abs(ton-calc_on)>timing_resolution_s or abs(period-calc_period)>timing_resolution_s):
        raise ValueError('独立计算与加密仿真的导通或周期时长未通过同一控制节拍核对。')
    simulation_time, simulation = _cycle(native['time_s'],native['reverse_V'],ton,period)
    calculated_time, calculated = _cycle(design['time_s'],design['reverse_V'],calc_on,calc_period)
    shared_on = min(ton,calc_on)
    if np.max(np.diff(simulation_time))>_MAX_SPACING_S:
        raise ValueError('整周期原生反压点间隔超过 0.38 ns。')
    if np.max(np.diff(_clip(calculated_time,calculated,0.,shared_on)[0]))>_MAX_CALCULATED_ON_SPACING_S:
        raise ValueError('独立反压导通段点间隔超过 1 ns。')
    late = (.75*shared_on,.90*shared_on)
    end = min(period,calc_period)
    command = float(native['command_offset_s'])
    calc_command = float(design['command_offset_s'])
    if (not np.isfinite([command,calc_command]).all() or max(command,calc_command)>0.
            or abs(command-calc_command)>timing_resolution_s):
        raise ValueError('门极驱动命令起点口径不一致。')
    first_end = min(shared_on,_FIRST_WINDOW_S)
    observed = _quantities(simulation_time,simulation,period,first_end,command,late)
    predicted = _quantities(calculated_time,calculated,calc_period,first_end,calc_command,late)
    results = []
    for label, stop in (('导通反压波形',shared_on),('整周期反压波形',end)):
        n = max(3,math.ceil(stop/_MAX_SPACING_S)+1)
        axis = np.linspace(0.,stop,n)
        x = np.interp(axis,calculated_time,calculated)
        y = np.interp(axis,simulation_time,simulation)
        results.append(dict(label=label,correlation=_correlation(x,y),window_s=stop))
    return dict(design=predicted, simulation=observed, trends=results, common_late_s=late,
                on_difference_s=calc_on-ton, period_difference_s=calc_period-period,
                waveform=dict(design=_plot_projection(calculated_time,calculated),
                              simulation=_plot_projection(simulation_time,simulation)))


def draw(fig, pair):
    axis = fig.subplots()
    for key,label in (('simulation','LTspice 加密'),('design','独立电路计算')):
        wave = pair['waveform'][key]
        axis.plot(np.asarray(wave['time_s'])*1e6,wave['reverse_V'],label=label,lw=1.)
    axis.axvspan(*(value*1e6 for value in pair['common_late_s']),color='tab:gray',alpha=.15,label='共同阻断观察窗')
    axis.set(xlabel='相对门极命令中点 / µs',ylabel='阴极对阳极电压 / V',title=pair['ref']+' 整周期反压')
    axis.grid(alpha=.25)
    axis.legend(fontsize=8)
