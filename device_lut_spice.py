"""DC characterization through the local, explicitly configured LTspice runner."""
from pathlib import Path
from tempfile import TemporaryDirectory
from itertools import product
import math
import re

from device_lut import build, number
from vendor_spice_models import prepare_models


def _axis(values, name, minimum):
    data=[number(x) for x in values]
    if not 1<=len(data)<=64 or min(data)<=minimum or len(set(data))!=len(data):
        raise ValueError(name+' 请填写 1 至 64 个有效且不重复的值')
    return sorted(data)


def _deck(wrapper, temp, channel, points):
    # Sweep an index rather than force evenly spaced current steps. Every
    # measured point is a DC solve at the requested current, not a time sample.
    sign=-1 if channel=='pmos' else 1
    def expression(column):
        if len(points)==1:
            return f'{sign*points[0][column]:.16g}'
        xy=','.join(f'{k},{sign*r[column]:.16g}' for k,r in enumerate(points))
        return 'table(V(idx),'+xy+')'
    pins='d 0' if channel=='diode' else 'd g 0'
    lines=['* Device characteristics - forced current, DC',
           '.include VendorSwitchDevices.lib', 'Vrow idx 0 0',
           'Bforce 0 probe I='+expression(1), 'Vcheck probe d 0',
           f'Xsample {pins} {wrapper}', f'.temp {temp:.16g}',
           '.options reltol=1e-6 abstol=1e-12 vntol=1e-10 numdgt=12',
           f'.dc Vrow 0 {max(1,len(points)-1)} 1']
    if channel!='diode':
        lines.append('Bgate g 0 V='+expression(0))
    for i in range(len(points)):
        lines.extend((f'.meas dc v{i} find V(d) at={i}',f'.meas dc i{i} find I(Vcheck) at={i}'))
        if channel!='diode':
            lines.append(f'.meas dc g{i} find V(g) at={i}')
    return '\n'.join(lines+['.end',''])


def extract(model, channel, temperatures, currents, gates=(), *, executable=None,
            cancelled=lambda:False, progress=lambda text:None):
    """Only simulate a validated library, never instructions from a saved project."""
    from spice_runtime import _run, read_log, find_ltspice
    from calculation_scheduler import CalculationCancelled
    if channel not in ('nmos','pmos','diode'):
        raise ValueError('请确认 MOS 沟道类型或二极管')
    mos=channel!='diode'
    temp=_axis(temperatures,'温度',-273.15)
    amps=_axis(currents,'正向电流',0.)
    gate=_axis(gates,'栅源电压幅值',0.) if mos else [0.]
    # Starting at microamps can leave a channel floating during .op. Seed
    # from the largest requested current; keep every original measurement.
    points=list(product(reversed(gate),reversed(amps)))
    if len(points)*len(temp)>4096:
        raise ValueError('每次直流扫描最多 4096 个工况')
    ref='Q1' if mos else 'D1'
    entries,libraries=prepare_models({ref:model},0,bank=True)
    info=entries[ref]
    executable=executable or find_ltspice()
    if not executable:
        raise ValueError('请先在仿真配置中心指定 LTspice')
    sign=-1 if channel=='pmos' else 1
    rows=[]
    for t in temp:
        for first in range(0,len(points),48):
            if cancelled():
                raise CalculationCancelled()
            chunk=points[first:first+48]
            progress(f'{t:g} °C · 已完成 {len(rows)} / {len(points)*len(temp)} 点')
            with TemporaryDirectory(prefix='pd_char_') as work:
                folder=Path(work)
                for name,data in libraries.items():
                    (folder/name).write_bytes(data)
                (folder/'Flyback.cir').write_text(_deck(info['wrapper'],t,channel,chunk),encoding='ascii')
                try:
                    _run(executable,folder,60,cancelled)
                except TimeoutError as exc:
                    raise TimeoutError(f'{t:g} °C 的直流扫描超过 60 秒。请缩小工况范围或检查原厂模型。') from exc
                except RuntimeError as exc:
                    if cancelled():
                        raise CalculationCancelled() from exc
                    if (folder/'Flyback.log').is_file():
                        raise ValueError('直流扫描未完成。'+read_log(folder/'Flyback.log')[1][-450:]) from exc
                    raise
                measures,log,errors,warnings=read_log(folder/'Flyback.log')
                # A failed *initial* Newton guess may be recovered explicitly
                # by Gmin/source stepping. Never accept unresolved failures.
                recovered=False
                for line in reversed(log.splitlines()):
                    if 'succeeded in finding the operating point' in line.lower():
                        recovered=True
                    if recovered and re.match(r'^(Direct Newton iteration|Gmin stepping|Source stepping) failed',line):
                        continue
                    if re.search('failed|no convergence|ignoring|unknown parameter|fatal error',line,re.I):
                        errors.append(line)
                if errors or warnings:
                    raise ValueError('需核对原厂模型和扫描工况。'+'\n'.join(errors+warnings)[:500])
                match=re.search(r'(?mi)^temp\s*=\s*([-+.\deE]+)',log)
                if not match or not math.isclose(float(match[1]),t,abs_tol=1e-6):
                    raise ValueError('未能核对 LTspice 的温度设置')
                for j,(g,i) in enumerate(chunk):
                    voltage=sign*measures.get('v'+str(j),math.nan)
                    actual=sign*measures.get('i'+str(j),math.nan)
                    if (not math.isfinite(voltage) or voltage<=0 or not math.isclose(actual,i,rel_tol=1e-5)
                            or (mos and not math.isclose(sign*measures.get('g'+str(j),math.nan),g,rel_tol=1e-5))):
                        raise ValueError(f'{t:g} °C、{i:g} A 直流测量缺失或极性异常，请核对引脚和模型')
                    if mos and voltage>=g:
                        raise ValueError(f'{t:g} °C、{g:g} V、{i:g} A 下 |Vds| ≥ |Vgs|，请核对导通区')
                    rows.append([t,g,i,1e3*voltage/i] if mos else [t,i,voltage])
    if cancelled():
        raise CalculationCancelled()
    return build('rds' if mos else 'vf',rows,manufacturer=info['manufacturer'],model=info['part_number'],
                 version='DC1-'+info['library_sha256'][:10],source='原厂 SPICE',
                 evidence=f"LTspice DC · {info['subcircuit']} · {channel} · {','.join(info['pins'])} · "
                          f".temp 设置 · SHA256 {info['library_sha256']} · {info['source_url']}")
