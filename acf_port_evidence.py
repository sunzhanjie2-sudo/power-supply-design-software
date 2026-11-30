"""Rated ACF terminal measurements from the same independent startup solve."""
import numpy as np

from capacitor_banks import bank,output_ref
from isolated_outputs import output_specs
from spice_analysis import statistics,steady_quality


def compare_steady_ports(case,calculated,native,end_s,frequency):
    p = case['p']
    rails = output_specs(p)
    start, end = end_s-200./frequency,end_s-10./frequency
    data = dict(available=False,start_s=start,end_s=end,clock_cycles=190,
                method='独立耦合正激的额定 C/ESR 端电压和防反导通支路',devices=[])
    if not hasattr(calculated,'steady_time'):
        return dict(data,reason='独立正激计算未覆盖完整额定稳态测量窗')
    quality = steady_quality(calculated,frequency,end_s,len(rails))
    data['quality'] = quality
    if not quality['passed']:
        return dict(data,reason='独立正激计算的额定端口均值仍有漂移')
    t = calculated.steady_time
    first,last = np.searchsorted(native.time,(start,end))
    selected = slice(max(0,first-1),last+1)
    nt = native.time[selected]
    if not (t[0]<=start<end<=t[-1] and len(nt)>=2 and nt[0]<=start<end<=nt[-1]):
        return dict(data,reason='额定端电压及防反电流缺少共同时间窗')

    fixed_samples = np.linspace(start,end,190*64+1)
    sgnd = np.asarray(native.trace('v(sgnd)')[selected],dtype=float)
    devices = []

    def evaluate(ref, name, unit, design, measured, *, stat='abs_peak', aliases=(), trend=None):
        design,measured = np.asarray(design,float),np.asarray(measured,float)
        if not (design.shape==t.shape and measured.shape==nt.shape and
                np.isfinite(design).all() and np.isfinite(measured).all()):
            raise ValueError(ref+' 的独立计算或物理探针数据不完整')
        calc = statistics(t,design,start,end)
        sim = statistics(nt,measured,start,end)
        if stat == 'abs_peak':
            value = lambda row:max(abs(row['minimum']),abs(row['maximum']))
        else:
            value = lambda row:row[stat]
        row = dict(ref=ref,metric=name,unit=unit,design=value(calc),simulation=value(sim),
                   replaces=list(aliases))
        if trend:
            from spice_accuracy import _cycle_correlation
            row.update(trend_metric=ref+' '+trend,correlation=_cycle_correlation(
                np.interp(fixed_samples,t,design),np.interp(fixed_samples,nt,measured)))
        devices.append(row)

    try:
        vbus = native.trace('v(vin_bus)')[selected]
        evaluate('输入电容组','稳态端电压绝对峰值','V',calculated.steady_buses[0],vbus,
                 aliases=(f'C_IN{k} 端电压绝对峰值' for k in range(1,len(bank(p,'input'))+1)))
        if p.get('d_in_enable'):
            source = native.trace('v(input)')[selected]
            evaluate('D_IN','稳态反向电压峰值','V',
                     np.maximum(calculated.steady_buses[0]-p['V_in'],0.),np.maximum(vbus-source,0.),
                     aliases=('D_IN 反向电压峰值',))
        for i,rail in enumerate(rails,1):
            vc = native.trace(f'v(cap{i})')[selected]-sgnd
            cap = calculated.steady_buses[i]
            evaluate(f'OUT{i} 电容组','稳态端电压绝对峰值','V',cap,vc,
                     aliases=(output_ref(i,k,len(rails)>1)+' 端电压绝对峰值'
                              for k in range(1,len(bank(rail))+1)))
            if not rail.get('d_out_enable'):
                continue
            out = native.trace(f'v(out{i})')[selected]-sgnd
            calculated_out = calculated.trace(f'v(out{i})')[-len(t):]
            ref = f'D_OUT{i}'
            current = np.maximum(calculated_out,0.)*rail['P_out']/rail['V_out']**2
            probe = np.maximum(native.trace(f'i(xd_out{i}:dmain)')[selected],0.)
            evaluate(ref,'稳态正向电流 RMS','A',current,probe,stat='rms',
                     aliases=(ref+' 导通电流 RMS',),trend='稳态正向导通电流同时间轴')
            evaluate(ref,'稳态正向电流峰值','A',current,probe,stat='maximum',
                     aliases=(ref+' If 峰值',))
            evaluate(ref,'稳态反向电压峰值','V',np.maximum(calculated_out-cap,0.),np.maximum(out-vc,0.),
                     aliases=(ref+' 反向电压峰值',))
    except (KeyError,ValueError,ArithmeticError) as exc:
        return dict(data,reason='无可用的额定端口对照：'+str(exc))
    return dict(data,available=True,reason='',devices=devices)
