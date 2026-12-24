"""Non-saturated phototransistor model for the two shunt-feedback networks.

The collector is pulled up through Rpullup, the emitter is grounded, and the
controller input draws negligible current. R_bias, if fitted, shunts the LED.
All currents and resistances at the calculation boundary are in A and ohms.
"""
from __future__ import annotations

import csv
from functools import lru_cache
import math

# Vishay 83430 Rev. 2.8, figures 12 and 5. Rounded typical samples,
# normalized at 5 mA, 25 deg C, 5 V. VF at 100 C interpolated from 75/110 C.
_IF = (.0001, .00015, .00022, .00033, .00047, .00068, .001, .0015, .0022,
       .0033, .005, .0068, .01, .015, .02)
_VO617A = (
    (-55, (.144,.202,.266,.343,.415,.492,.572,.652,.721,.787,.845,.881,.913,.945,.960),
          (1.140,1.153,1.164,1.176,1.186,1.197,1.208,1.221,1.233,1.248,1.265,1.279,1.301,1.329,1.353)),
    (0, (.130,.182,.244,.325,.409,.508,.619,.739,.850,.959,1.055,1.111,1.165,1.193,1.188),
        (1.032,1.049,1.065,1.081,1.095,1.110,1.125,1.141,1.156,1.173,1.192,1.208,1.230,1.258,1.281)),
    (25, (.100,.140,.190,.258,.332,.422,.530,.652,.771,.891,1.,1.066,1.127,1.157,1.144),
         (.981,.999,1.017,1.035,1.051,1.067,1.084,1.102,1.119,1.138,1.158,1.175,1.198,1.226,1.250)),
    (75, (.061,.084,.113,.155,.203,.265,.345,.445,.549,.664,.776,.849,.916,.955,.951),
         (.876,.897,.918,.939,.958,.977,.998,1.020,1.040,1.062,1.086,1.104,1.129,1.160,1.185)),
    (100, (.054,.070,.092,.125,.162,.212,.278,.363,.454,.559,.665,.735,.804,.846,.847),
          (.828,.851,.873,.896,.916,.936,.958,.982,1.003,1.027,1.053,1.072,1.099,1.130,1.156)),
)
_DEFAULT_TABLE = tuple((t, _IF, ratio, vf) for t, ratio, vf in _VO617A)
DEFAULTS = dict(model='VO617A', temp_C=25., cold_C=0., hot_C=75., pullup_V=10.,
                vce_V=5., bias_V=12., r_bias_ohm=1000., ika_min_A=.001, vka_min_V=2.5,
                vka_max_V=36., ika_max_A=.1, if_max_A=.02)


def _number(x, key):
    if type(x) not in (int, float) or not math.isfinite(x):
        raise ValueError(f'光耦 {key} 需要有限数值')
    return float(x)


def read_curve(stream):
    """Read a relative CTR table. The resulting SI rows travel with the project."""
    table = csv.DictReader(stream, strict=True)
    base=['temp_C', 'if_mA', 'ctr_ratio', 'vf_V']
    multi=table.fieldnames==['temp_C','vce_V',*base[1:]]
    if table.fieldnames != base and not multi:
        raise ValueError('CSV 首行应为 temp_C,if_mA,ctr_ratio,vf_V，可在温度后加入 vce_V 列')
    rows = []
    for row in table:
        if None in row or None in row.values() or len(rows) >= 2048:
            raise ValueError('曲线每行列数须与表头一致，最多 2048 行')
        rows.append([float(row['temp_C']), float(row['if_mA'])/1000.,
                     float(row['ctr_ratio']), float(row['vf_V'])])
        if multi:
            rows[-1].insert(1,float(row['vce_V']))
    _voltage_slice(rows,None)
    return rows


def _voltage_slice(rows,vce):
    """Interpolate IC/IF and LED drop at the selected VCE, before the log-current fit."""
    if not isinstance(rows,list) or not rows or not isinstance(rows[0],(list,tuple)) or len(rows[0])!=5:
        return _table(rows)
    if not 3<=len(rows)<=2048:
        raise ValueError('多维光耦表需要 3 至 2048 行数据')
    groups={}
    for row in rows:
        if not isinstance(row,(list,tuple)) or len(row)!=5:
            raise ValueError('光耦多维表需逐行提供 VCE')
        t,v,i,ctr,vf=(_number(x,'曲线') for x in row)
        if v<=0:
            raise ValueError('光耦 VCE 必须为正')
        groups.setdefault(v,[]).append([t,i,ctr,vf])
    for data in groups.values():
        data.sort()
        _table(data)
    axis=sorted(groups)
    reference=[r[:2] for r in groups[axis[0]]]
    if any([r[:2] for r in data]!=reference for data in groups.values()):
        raise ValueError('各 VCE 组需覆盖相同的温度和电流点')
    if vce is None:
        return _table(groups[axis[0]])
    if not axis[0]<=vce<=axis[-1]:
        raise ValueError(f'VCE 超出表内范围 {axis[0]:g}～{axis[-1]:g} V')
    lo=max(x for x in axis if x<=vce)
    hi=min(x for x in axis if x>=vce)
    if lo==hi:
        return _table(groups[lo])
    w=(vce-lo)/(hi-lo)
    return _table([[a[0],a[1],a[2]+w*(b[2]-a[2]),a[3]+w*(b[3]-a[3])]
                   for a,b in zip(groups[lo],groups[hi])])


def _table(rows):
    if not isinstance(rows, list) or not 3 <= len(rows) <= 2048:
        raise ValueError('自定义光耦表需要 3 至 2048 行数据')
    groups = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            raise ValueError('每行需要温度、LED 电流、相对 CTR、正向压降')
        temp, current, ratio, vf = (_number(v, '曲线') for v in row)
        if min(current, ratio, vf) <= 0 or temp < -273.15:
            raise ValueError('LED 电流、相对 CTR 和正向压降须为正值，温度不得低于绝对零度')
        groups.setdefault(temp, []).append((current, ratio, vf))
    table = []
    for t, values in sorted(groups.items()):
        ordered = sorted(values)
        if len(ordered) < 3 or any(b[0] <= a[0] or b[0]*b[1] <= a[0]*a[1] or b[2] < a[2]
                                   for a, b in zip(ordered, ordered[1:])):
            raise ValueError(f'{t:g} ℃ 至少三个电流点，IF 和 IC 须严格递增，VF 不得下降')
        table.append((t, *zip(*ordered)))
    return tuple(table)


def settings(raw):
    if not isinstance(raw, dict) or raw.get('model') not in ('VO617A', 'table'):
        raise ValueError('光耦模型须为 VO617A 或 table')
    allowed = set(DEFAULTS) | ({'rows', 'source'} if raw['model'] == 'table' else set())
    if set(raw) - allowed:
        raise ValueError('未知光耦参数 ' + ', '.join(sorted(set(raw) - allowed)))
    cfg = dict(DEFAULTS, **raw)
    for key in DEFAULTS:
        if key != 'model':
            cfg[key] = _number(cfg[key], key)
    if not 0 < cfg['vce_V'] < cfg['pullup_V']:
        raise ValueError('上拉电压须高于正的集电极工作电压 VCE')
    if (cfg['r_bias_ohm'] < 0 or min(cfg['bias_V'], cfg['ika_min_A'], cfg['vka_min_V']) <= 0
            or cfg['vka_min_V'] >= cfg['vka_max_V'] or cfg['ika_min_A'] >= cfg['ika_max_A']
            or cfg['if_max_A'] <= 0):
        raise ValueError('请检查并联偏置电阻、偏置电源、TL431 阴极电流和电压上下限')
    if cfg['model'] == 'VO617A':
        if cfg['vce_V'] != 5.:
            raise ValueError('VO617A 内置曲线限定 VCE = 5 V，其他工作电压请导入对应曲线')
        table = _DEFAULT_TABLE
    else:
        if not isinstance(cfg.get('source'), str) or not cfg['source'].strip():
            raise ValueError('请标明光耦曲线来源')
        table = _voltage_slice(cfg.get('rows'),cfg['vce_V'])
    if not table[0][0] <= cfg['cold_C'] <= cfg['temp_C'] <= cfg['hot_C'] <= table[-1][0]:
        raise ValueError(f"温度须在 {table[0][0]:g} 至 {table[-1][0]:g} ℃ 内，按低温、标称、高温排列")
    return cfg, table


@lru_cache(maxsize=32)
def _curve(row):
    import numpy as np
    from scipy.interpolate import PchipInterpolator
    _, currents, ratios, vf = row
    log_i = np.log(currents)
    # Interpolate log(IC) in log(IF) to preserve positivity and monotonicity.
    return (PchipInterpolator(log_i, log_i + np.log(ratios)),
            PchipInterpolator(log_i, vf))


@lru_cache(maxsize=128)
def _bias(table, temp, demand):
    from scipy.optimize import brentq
    lo = max(row for row in table if row[0] <= temp)
    hi = min(row for row in table if row[0] >= temp)
    upper = (temp-lo[0])/(hi[0]-lo[0]) if lo != hi else 0.
    curves = [(1.-upper, *_curve(lo))]
    if upper:
        curves.append((upper, *_curve(hi)))
    left, right = max(lo[1][0], hi[1][0]), min(lo[1][-1], hi[1][-1])
    if left >= right:
        raise ValueError('相邻温度曲线缺少共同电流区间')

    def current(x):
        return sum(w*math.exp(float(lc(x))) for w, lc, _ in curves)

    a, b = math.log(left), math.log(right)
    low, high = current(a), current(b)
    if not low*(1-1e-12) <= demand <= high*(1+1e-12):
        raise ValueError(f'{temp:g} ℃ 所需集电极电流超出曲线范围，请核对偏置或补充数据')
    x = a if demand <= low else b if demand >= high else brentq(lambda u: current(u)-demand, a, b)
    led = math.exp(x)
    slope = sum(w*math.exp(float(lc(x)))*float(lc(x, 1)) for w, lc, _ in curves)/led
    if not math.isfinite(slope) or slope <= 0:
        raise ValueError('工作点处光耦增量 CTR 无效')
    return led, slope, sum(w*float(vf(x)) for w, _, vf in curves)


def operating_point(raw, ctr_ref, r_pullup):
    """Solve load-line IC = IF * CTR_DC. Return the incremental gain dIC/dIF."""
    cfg, table = settings(raw)
    ref, rp = _number(ctr_ref, '参考 CTR'), _number(r_pullup, '上拉电阻')
    if min(ref, rp) <= 0:
        raise ValueError('参考 CTR 和上拉电阻须为正数')
    ic = (cfg['pullup_V'] - cfg['vce_V']) / rp
    led, slope, vf = _bias(table, cfg['temp_C'], ic/ref)
    return dict(model=cfg['model'], source=cfg.get('source','Vishay VO617A · 83430 Rev. 2.8 · 图 5、12 典型曲线'),
                temp_C=cfg['temp_C'], if_A=led, ic_A=ic, vf_V=vf, ctr_ref=ref, ctr_dc=ic/led,
                ctr_ac=ref*slope, vce_V=cfg['vce_V'], pullup_V=cfg['pullup_V'])

def check_bias(raw, point, key, vout, r_led):
    """DC bias budget. The bypass resistor is across the LED, not R_LED."""
    cfg = dict(DEFAULTS, **raw)
    if key not in ('tl431f','tl431nf') or _number(r_led, 'R_LED') <= 0:
        raise ValueError('光耦仅适用于 TL431 网络，LED 串联电阻须为正数')
    supply = _number(vout, '反馈电压') if key == 'tl431f' else cfg['bias_V']
    shunt = point['vf_V']/cfg['r_bias_ohm'] if cfg['r_bias_ohm'] else 0.
    ika = point['if_A'] + shunt
    vka = supply - point['vf_V'] - ika*r_led
    issues = []
    if point['if_A'] > cfg['if_max_A']:
        issues.append('光耦 LED 电流超过设定上限')
    if ika > cfg['ika_max_A']:
        issues.append('TL431 阴极电流超过设定上限')
    if ika < cfg['ika_min_A']:
        issues.append('TL431 阴极电流低于设定下限')
    if vka < cfg['vka_min_V']:
        issues.append('TL431 阴极电压不足')
    if vka > cfg['vka_max_V']:
        issues.append('TL431 阴极电压超过设定上限')
    return dict(point, bias_supply_V=supply, r_bias_ohm=cfg['r_bias_ohm'], bypass_A=shunt,
                ika_A=ika, vka_V=vka, r_led_loss_W=ika**2*r_led,
                ika_margin_A=min(ika-cfg['ika_min_A'], cfg['ika_max_A']-ika),
                vka_margin_V=min(vka-cfg['vka_min_V'], cfg['vka_max_V']-vka), issues=issues)


def summary(bias):
    return (f"{bias['temp_C']:g} ℃  ·  IF {bias['if_A']*1e3:.3f} mA  ·  "
            f"直流 CTR {bias['ctr_dc']:.1%}  ·  增量 CTR {bias['ctr_ac']:.1%}  ·  "
            f"IKA {bias['ika_A']*1e3:.3f} mA  ·  VKA {bias['vka_V']:.2f} V")
