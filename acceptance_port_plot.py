"""Display the saved port and window that supplied an acceptance reading."""
import numpy as np


def device_series(criterion, kind, case, p):
    if kind=='device-startup':
        from spice_white_box import startup_voltage_wave
        multi=bool(p.get('outputs') or p.get('feedback_mode')=='PSR-MP6005')
        device=startup_voltage_wave(case,criterion,multi)
        if not device:
            return None
        wave=device['voltage']
        y=np.asarray(wave['values'])
        return dict(time=wave['time_s'],values=y if device['kind']=='diode' else np.abs(y),
                    label=wave['label'],unit=wave['unit'],marker=wave.get('peak_s'))
    if kind=='qr-bias':
        bias=case.get('qr_bias_supply') or {}
        wave=bias.get('waveform') or {}
        clamp=criterion=='qr_vcc_clamp'
        if not wave.get('time'):
            return None
        event=bias.get('clamp_peak' if clamp else 'vcc_min_running') or {}
        marker=bias.get('takeover_s') if criterion=='qr_vcc_takeover' else event.get('time_s')
        return dict(time=wave['time'],values=wave['clamp' if clamp else 'vcc'],
                    label='VCC 钳位电流' if clamp else 'OUT2 控制器 VCC',
                    unit='A' if clamp else 'V',marker=marker)
    return None


def series(source, kind, rail, case, p):
    if kind == 'corners':
        cross = ((case.get('result') or {}).get('cross_regulation') or {}) if source == '计算' else case.get('cross') or {}
        points = []
        for row in cross.get('cases' if source == '计算' else 'records', ()):
            volts = row.get('voltages' if source == '计算' else 'simulation') or ()
            if (row.get('status') == 'ok' or row.get('settled')) and len(volts) >= rail:
                points.append((row['id'], volts[rail-1]))
        return [('错载直流工作点', *zip(*points))] if points else []
    if source == '计算':
        res = case.get('result') or case.get('res') or {}
        op, wf = res.get('op') or {}, res.get('wf') or {}
        sign = -1 if p.get('topology') == 'BUCK-BOOST' else 1
        if kind == 'steady':
            rails, waves = op.get('output_ops') or [op], wf.get('outputs') or [wf]
            if rail <= min(len(waves), len(rails)) and 'vout_ripple' in waves[rail-1] and rails[rail-1].get('V_out') is not None:
                wave = waves[rail-1]
                return [('稳态', wave.get('t', wf.get('t')), sign*(rails[rail-1]['V_out']+np.asarray(wave['vout_ripple'])))]
            return []
        trace = ((res.get('acceptance_ports') or {}).get('traces') or {}).get(kind)
        if trace is None:
            step = (res.get('loop') or {}).get('load_step') or {}
            if not step.get('available') or rail != step.get('feedback_output'):
                return []
            trace = dict(time_s=step['time_s'], rise_V=step['rise_voltage_V'], fall_V=step['fall_voltage_V'])
        return [(label, trace['time_s'], sign*np.asarray(trace[key])) for label,key in
                (('10% → 90%', 'rise_V'), ('90% → 10%', 'fall_V'))]
    if kind == 'steady':
        ports = (case.get('black_box') or {}).get('ports') or ()
        port = next((r for r in ports if r['rail'] == rail), {})
        wave = port.get('steady_waveform') or (case.get('measured') or {}).get('steady') or {}
    elif case.get('dynamic'):
        wave = case['dynamic'].get('dynamic_waveform') or {}
    else:
        wave = (case.get('load_transient') or {}).get('waveform') or {}
    volts = (wave.get('ports') or {}).get(str(rail))
    if volts is None:
        volts = wave.get(f'v(out{rail})', wave.get('v(out)') if rail == 1 else None)
    return [('LTspice', wave.get('time'), volts)] if volts is not None else []


def show(parent, row, case_id, calculation, simulation, p):
    import tkinter as tk
    from tkinter import ttk

    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure
    cell = row['cases'][case_id]
    port = row['id'].partition('_')[0]
    rail = int(port[3:]) if port.startswith('out') and port[3:].isdigit() else None
    window = tk.Toplevel(parent)
    window.title(f"{row['name']} · {case_id} · {cell['V_in']:g} V")
    window.geometry('820x520')
    tabs = ttk.Notebook(window)
    tabs.pack(fill='both', expand=True)
    for key, label, case in (('calculation', '计算', calculation), ('simulation', '仿真', simulation)):
        kind = cell['wave_sources'].get(key)
        if not kind:
            continue
        frame = ttk.Frame(tabs, padding=8)
        tabs.add(frame, text=label)
        reading = cell[key]
        marker=None
        ylabel=f'OUT{rail} 端口电压 / V'
        detail=device_series(row['id'],kind,case,p)
        if detail:
            curves=[(detail['label'],detail['time'],detail['values'])]
            marker=detail['marker']
            ylabel=f"{detail['label']} / {detail['unit']}"
        else:
            curves=series(label,kind,rail,case,p) if rail is not None else []
        heading=cell['conditions'].get(key,'')+f"  ·  {reading:.5g} {row['unit']}" if reading is not None else '待补波形'
        ttk.Label(frame,text=heading).pack(anchor='w')
        traces = [(name,x,y) for name,x,y in curves
                  if x is not None and y is not None and len(x) and len(x) == len(y)]
        if not traces:
            ttk.Label(frame, text='这份结果只保存了统计量。重新计算或导入含波形的本工况记录后可查看。').pack(anchor='w', pady=8)
            continue
        fig = Figure(figsize=(7, 4), layout='constrained')
        ax = fig.subplots()
        for name, x, y in traces:
            if kind == 'corners':
                ax.scatter(x, y, label=name)
                ax.tick_params(axis='x', labelrotation=45)
            else:
                ax.plot(np.asarray(x)*1000, y, label=name)
        if label == '计算' and kind not in ('steady','corners') and row['id'].endswith(('_low','_high')):
            wf = ((case.get('result') or {}).get('wf') or {})
            per_port = wf.get('outputs') or [wf]
            ripple = np.asarray(per_port[rail-1].get('vout_ripple', ())) if rail <= len(per_port) else np.array([])
            if ripple.size:
                ripple = -ripple if p.get('topology') == 'BUCK-BOOST' else ripple
                for i, (_, x, y) in enumerate(traces):
                    ax.fill_between(np.asarray(x)*1000, y+ripple.min(), y+ripple.max(), alpha=.12,
                                    label='叠加稳态纹波包络' if i == 0 else None)
        if (kind in ('device-startup','qr-bias') or row['id'].endswith(('_low','_high'))) and cell['limit'] is not None and row['unit']:
            ax.axhline(cell['limit'], color='#b42318', linestyle='--', label='限值')
        if marker is not None:
            ax.axvline(marker*1000,color='#b45f06',linestyle=':',label=f'{marker*1000:.4f} ms')
            if kind=='device-startup' and reading is not None:
                ax.scatter([marker*1000],[reading],color='#b45f06',zorder=5)
        ax.set(xlabel='负载角点' if kind == 'corners' else '时间 / ms', ylabel=ylabel)
        ax.grid(alpha=.25)
        ax.legend()
        canvas = FigureCanvasTkAgg(fig, frame)
        canvas.get_tk_widget().pack(fill='both', expand=True)
        canvas.draw_idle()
        frame.chart = canvas
    return window
