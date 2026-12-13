"""Small, read-only previews of the data already used by report writers."""
from math import isfinite


def _number(value, suffix, scale=1.):
    if value is None:
        return '—'
    return f'{value * scale:.4g} {suffix}' if isfinite(value) else '—'


def sample_trace(title, times, values, *, x_unit, y_unit, time_scale):
    """Display every bucket's extrema without copying full RAW traces to Tk."""
    if times is None or values is None or len(times) != len(values) or len(times) < 2 or not isfinite(times[0]):
        return None
    stride = max(1, (len(times) + 199) // 200)
    chosen = {0, len(times) - 1}
    for offset in range(0, len(values), stride):
        span = range(offset, min(offset + stride, len(values)))
        chosen.update((min(span, key=values.__getitem__), max(span, key=values.__getitem__)))
    start = float(times[0])
    data = tuple(((float(times[i]) - start) * time_scale, float(values[i])) for i in sorted(chosen)
                 if isfinite(times[i]) and isfinite(values[i]))
    if len(data) < 2 or data[-1][0] <= data[0][0]:
        return None
    return dict(title=title, points=data, x_unit=x_unit, y_unit=y_unit)


def design_readout(bundle):
    good = [case for case in bundle['cases'] if case.get('result') is not None and not case.get('error')]
    if not good:
        return (), None
    case = good[0]
    result = case['result']
    wave = result['wf']
    op = result.get('op') or {}
    loop = result.get('loop') or {}
    mag = result.get('mag') or {}
    devices = [mag.get('transformer'), mag.get('inductor'), *(mag.get('inductors') or [])]
    flux = [device['B_pk'] for device in devices if device and device.get('ok') and device.get('B_pk') is not None]
    values = (('输入工况', case['voltage'], 'V', 1.), ('开关频率', op.get('f_sw'), 'kHz', .001),
              ('开关占空比', op.get('D'), '%', 100.), ('开关管峰值电流', op.get('I_sw_pk'), 'A', 1.),
              ('开关管电压应力', op.get('V_sw_max'), 'V', 1.), ('峰值磁通密度', max(flux, default=None), 'mT', 1000.),
              ('输出纹波', wave.get('ripple_pp'), 'mVpp', 1000.), ('模型效率', result.get('eta'), '%', 100.),
              ('环路穿越频率', loop.get('fc'), 'kHz', .001), ('最小相位裕度', loop.get('min_pm'), '°', 1.))
    metrics = tuple((name, _number(value, unit, scale)) for name, value, unit, scale in values
                    if value is not None and isfinite(value))
    trace = sample_trace(f"计算 · {case['id']} · 开关管电流", wave.get('t'), wave.get('i_sw'),
                         x_unit='µs', y_unit='A', time_scale=1e6)
    return metrics, trace


def field_readout(record):
    path = record.get('report_path')
    if path:
        from pathlib import Path
        field = Path(path).with_name('model_field.png')
        if field.is_file():
            return dict(title='Elmer · 本次场解的磁通密度', image=str(field))
    return None


def spice_readout(evidence):
    cases = [case for case in evidence.get('cases', ()) if not case.get('fault_test')]
    for case in cases:
        label = case.get('label') or case.get('id') or case.get('case') or '输入端点'
        measured = case.get('measured') or {}
        for data, title, signal, unit, scale in (
            (case.get('startup_window'), 'OUT1 启动电压', 'v(out1)', 'V', 1e3),
            (case.get('startup'), 'OUT1 启动与负载响应', 'v(out1)', 'V', 1e3),
            (measured.get('startup_waveform'), '输出启动电压', 'v(out)', 'V', 1e3),
            (case.get('switching'), '开关周期电流', 'i(lp)', 'A', 1e6),
            (case.get('switching'), '各相电感电流合计', 'i(total)', 'A', 1e6),
        ):
            if not data:
                continue
            trace = sample_trace(f'LTspice · {label} · {title}', data.get('time'), data.get(signal),
                                 x_unit='ms' if scale == 1e3 else 'µs', y_unit=unit, time_scale=scale)
            if trace:
                return trace
    return None
