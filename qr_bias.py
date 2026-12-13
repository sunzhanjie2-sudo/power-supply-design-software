"""L6565-style primary bias supply from the second transformer winding."""
import math


def uses_auxiliary(parameters):
    return (parameters.get('topology') == 'QR-FLYBACK'
            and (parameters.get('spice_config') or {}).get('qr_vcc_mode') == 1)


def internal_port(parameters, index):
    return index == 2 and uses_auxiliary(parameters)


def auxiliary_export(meta):
    """Identify the actual bias network in an exported QR circuit."""
    supply = (meta.get('qr') or {}).get('vcc_supply') or {}
    return supply.get('mode') == 'auxiliary' or (meta.get('settings') or {}).get('qr_vcc_mode') == 1


def rectifier_probes(index, probe=None, *, auxiliary=False):
    """Return (K, A) voltage traces. A series VCC resistor separates K and cap2."""
    probe = probe or {}
    cathode = probe.get('positive') or f'cap{index}'
    if index == 2 and auxiliary:
        cathode = 'vcc_rect'
    anode = probe.get('negative') or f'rect{index}'
    return f'v({cathode})', f'v({anode})'


def steady_current(vcc, vin_bus, frequency, gate_charge, settings):
    """Positive rectifier demand, with startup feed and clamp accounted for."""
    startup = max(0., (vin_bus - vcc - .7) / settings['qr_vcc_start_r'])
    clamp = max(0., (vcc - settings['qr_vcc_clamp_v']) / settings['qr_vcc_clamp_r'])
    gate = max(0., frequency * gate_charge)
    return dict(rectifier_A=settings['qr_vcc_run_ma']*1e-3 + gate + clamp - startup,
                startup_A=startup, quiescent_A=settings['qr_vcc_run_ma']*1e-3,
                gate_A=gate, clamp_A=clamp)


def charge_time(parameters, settings, rail, *, voltage=None):
    """RC time with the chip's startup current and VIN already established."""
    from capacitor_banks import bank
    from voltage_nodes import input_drop

    vin = float(voltage if voltage is not None else parameters.get('V_in_min', parameters['V_in']))
    bus = vin - input_drop(parameters)
    resistance = settings['qr_vcc_start_r']
    asymptote = bus - .7 - resistance * settings['qr_vcc_start_ua']*1e-6
    threshold = settings['qr_uvlo_on_v']
    if asymptote <= threshold:
        raise ValueError('低线启动电阻供流不足，OUT2 的 VCC 无法达到启动阈值')
    capacitance = sum(cap['C'] for cap in bank(rail))
    return -resistance*capacitance*math.log1p(-threshold/asymptote)


def with_startup_window(parameters, settings, *, voltage=None):
    """Allocate time for cold charge and settling before the existing windows."""
    if parameters.get('topology') != 'QR-FLYBACK' or not settings.get('qr_vcc_mode'):
        return settings
    from isolated_outputs import output_specs
    from capacitor_banks import bank
    rails = output_specs(dict(parameters, spice_config=settings))
    if len(rails) < 2:
        raise ValueError('OUT2 辅助绕组供 VCC 时，需要至少两路输出')
    rail = rails[1]
    charge_ms = 1000*charge_time(parameters, settings, rail,voltage=voltage)
    capacitance = sum(cap['C'] for cap in bank(rail))
    settle_ms = max(3*settings['soft_start_ms'], 220.*capacitance/22e-6)
    step_ms = max(settings['step_ms'], math.ceil(charge_ms+settle_ms))
    extension = step_ms-settings['step_ms']
    out = dict(settings, step_ms=step_ms, stop_ms=settings['stop_ms']+extension)
    if extension and out['short_test']:
        out['short_start_ms'] += extension
    return out


def parameters(settings):
    return dict(AUXVCC=1., VCC_RSTART=settings['qr_vcc_start_r'],
                VCC_RAUX=settings['qr_vcc_aux_r'],
                VCC_I_START=settings['qr_vcc_start_ua']*1e-6,
                VCC_I_RUN=settings['qr_vcc_run_ma']*1e-3,
                VCC_ZENER=settings['qr_vcc_clamp_v'],
                VCC_RZ=settings['qr_vcc_clamp_r'], VCC_GD_DROP=settings['qr_vcc_drive_drop'])


def startup_cards():
    return ('R_VCC_START vin_bus vcc_start {VCC_RSTART}',
            'D_VCC_START vcc_start vcc QR_VCC_START_D',
            'R_VCC_AUX vcc_rect vcc_feed {VCC_RAUX}',
            '.model QR_VCC_START_D D(Ron=1 Roff=1e12 Vfwd=.7 epsilon=5m)')


def observe(raw, end_s, controller, supply):
    """Extract bias events from the raw record and keep bounded plotting data."""
    import numpy as np

    names = dict(vcc='v(vcc)', gate='v(gate)', sense='v(sense)',
                 running=supply['uvlo_state'], auxiliary=supply['rectifier_current'],
                 startup=supply['startup_current'], clamp=supply['clamp_current'])
    if not all(name in raw.names for name in names.values()):
        return dict(available=False,reason='缺少 VCC、门极或辅助整流的原始探针')
    right = int(np.searchsorted(raw.time,end_s,side='right'))
    if right < 2:
        return dict(available=False,reason='VCC 仿真观察窗口没有足够采样')
    time=raw.time[:right]
    traces={key:raw.trace(name)[:right] for key,name in names.items()}
    vcc=traces['vcc']
    uv=traces['running']>.5
    gate=(traces['gate']-traces['sense']) > controller['VG']/2
    starts=np.flatnonzero(uv & ~np.r_[False,uv[:-1]])
    stops=np.flatnonzero(~uv & np.r_[False,uv[:-1]])
    pulses=np.flatnonzero(gate & ~np.r_[False,gate[:-1]])
    first=int(pulses[0]) if pulses.size else None
    take=None
    if first is not None:
        # Require three consecutive 1 ms windows dominated by winding charge.
        # A single startup charging pulse does not prove sustained takeover.
        edges=np.searchsorted(time,np.arange(time[first], time[-1], .001))
        consecutive=0
        for a,b in zip(edges[:-1],edges[1:]):
            if b-a<2:
                continue
            t=time[a:b]
            qa=np.trapezoid(traces['auxiliary'][a:b],t)
            qs=np.trapezoid(traces['startup'][a:b],t)
            condition=bool(uv[a:b].all() and qa>max(qs,1e-9) and vcc[b-1]>=vcc[a]-.05)
            consecutive=consecutive+1 if condition else 0
            if consecutive==3:
                take=float(time[b-1])
                break
    tail=int(np.searchsorted(time,time[-1]-.005))
    tail_duration=float(time[-1]-time[tail])
    def mean(values):
        return float(np.trapezoid(values[tail:],time[tail:])/tail_duration) if tail_duration>0 else None
    def extreme(values, index):
        return dict(value=float(values[index]), time_s=float(time[index]))
    marks=[float(time[i]) for i in [*starts[:12],*stops[:12],*(pulses[:1])]]
    if take is not None:
        marks.append(take)
    wave=raw.plot_samples({key:(value,None) for key,value in names.items() if key not in ('gate','sense')},
                          float(time[0]),float(time[-1]),bins=320,markers=marks)
    start=int(starts[0]) if starts.size else None
    active_min=extreme(vcc,start+int(np.argmin(vcc[start:]))) if start is not None else None
    return dict(available=True,start_s=float(time[0]),end_s=float(time[-1]),
                complete=bool(raw.time[-1]>=end_s-1e-8),
                uvlo_rise_s=[float(time[i]) for i in starts[:24]],
                uvlo_fall_s=[float(time[i]) for i in stops[:24]],
                uvlo_on_V=float(controller['UVON']),uvlo_off_V=float(controller['UVOFF']),
                first_gate_s=float(time[first]) if first is not None else None, takeover_s=take,
                vcc_min_running=active_min,vcc_peak=extreme(vcc,int(np.argmax(vcc))),
                clamp_peak=extreme(traces['clamp'],int(np.argmax(traces['clamp']))),
                steady_vcc_V=mean(vcc), steady_rectifier_A=mean(traces['auxiliary']),
                steady_startup_A=mean(traces['startup']), steady_clamp_A=mean(traces['clamp']),
                maintained=bool(take is not None and not stops.size and uv[-1]),waveform=wave)


def observation_rows(bias):
    """Measurements with units shared by both comparison report formats."""
    rise=bias.get('uvlo_rise_s') or []
    return (
        ('VCC 首次启动阈值', 'ms', rise[0]*1000 if rise else None),
        ('首个门极脉冲', 'ms', bias['first_gate_s']*1000 if bias.get('first_gate_s') is not None else None),
        ('辅助绕组接管确认', 'ms', bias['takeover_s']*1000 if bias.get('takeover_s') is not None else None),
        ('进入运行后最低 VCC', 'V', (bias.get('vcc_min_running') or {}).get('value')),
        ('全窗最高 VCC', 'V', (bias.get('vcc_peak') or {}).get('value')),
        ('末段 5 ms VCC 平均', 'V', bias.get('steady_vcc_V')),
        ('末段 5 ms 辅助整流平均电流', 'mA', 1000*bias['steady_rectifier_A'] if bias.get('steady_rectifier_A') is not None else None),
        ('VCC 钳位峰值电流', 'mA', 1000*(bias.get('clamp_peak') or {}).get('value',0.) if bias.get('clamp_peak') else None),
        ('启动窗内欠压次数', '次', len(bias.get('uvlo_fall_s') or []) if bias.get('available') else None),
    )


def draw_observation(fig, bias):
    import numpy as np

    wave=bias['waveform']
    axes=fig.subplots(2,1,sharex=True)
    t=np.asarray(wave['time'])*1000
    axes[0].plot(t,wave['vcc'],label='VCC')
    for threshold,title in (('uvlo_on_V','启动阈值'),('uvlo_off_V','关断阈值')):
        axes[0].axhline(bias[threshold],ls='--',label=title)
    if bias.get('takeover_s') is not None:
        axes[0].axvline(bias['takeover_s']*1000,ls=':',color='#b45f06',label='辅助绕组接管')
    axes[0].set_ylabel('VCC / V')
    axes[1].plot(t,np.asarray(wave['auxiliary'])*1000,label='辅助整流')
    axes[1].plot(t,np.asarray(wave['startup'])*1000,label='启动支路')
    axes[1].set_ylabel('供电电流 / mA')
    axes[1].set_xlabel('时间 / ms')
    for ax in axes:
        ax.grid(alpha=.25)
        ax.legend(loc='best')
