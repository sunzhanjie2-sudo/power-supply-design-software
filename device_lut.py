"""Portable, content-addressed device characteristics. SI values, temperatures in °C.

A table owns the axes, its source and part identity. The operating conditions
and the choice of whether to use it belong to the circuit position instead.
"""
import csv
from dataclasses import dataclass
from hashlib import sha256
import io
import itertools
import json
import math
from pathlib import Path
import re

import numpy as np

SCHEMA = 'power-design.device-grid.v1'
MAX_POINTS = 100000


@dataclass(frozen=True)
class Property:
    name: str
    axes: tuple
    column: str
    factor: float
    unit: str
    family: str

    @property
    def header(self):
        return self.axes + (self.column,)


PROPS = {
    'rds': Property('导通电阻', ('Tj_C','Vgs_V','Id_A'), 'Rds_on_mOhm', .001, 'mΩ', 'mos'),
    'vf': Property('正向压降', ('Tj_C','If_A'), 'Vf_V', 1., 'V', 'diode'),
    'coss': Property('输出电容', ('Tj_C','Vgs_V','Vds_V'), 'Coss_pF', 1e-12, 'pF', 'mos'),
    'crss': Property('反向传输电容', ('Tj_C','Vgs_V','Vds_V'), 'Crss_pF', 1e-12, 'pF', 'mos'),
    'ciss': Property('输入电容', ('Tj_C','Vgs_V','Vds_V'), 'Ciss_pF', 1e-12, 'pF', 'mos'),
    'eon': Property('开通能量（含 Eoss）', ('Tj_C','Vgs_V','Rg_ohm','Vds_V','Id_A'), 'Eon_uJ', 1e-6, 'µJ', 'mos'),
    'eoff': Property('关断能量', ('Tj_C','Vgs_V','Rg_ohm','Vds_V','Id_A'), 'Eoff_uJ', 1e-6, 'µJ', 'mos'),
    'qrr': Property('反向恢复电荷', ('Tj_C','Vr_V','di_dt_A_us','If_A'), 'Qrr_nC', 1e-9, 'nC', 'diode'),
    'esr': Property('等效串联电阻', ('T_C','Vdc_V','f_Hz'), 'ESR_mOhm', .001, 'mΩ', 'capacitor'),
    'cap': Property('有效容量', ('T_C','Vdc_V','f_Hz'), 'C_uF', 1e-6, 'µF', 'capacitor'),
    'ind': Property('偏置电感量', ('T_C','Idc_A','f_Hz'), 'L_uH', 1e-6, 'µH', 'inductor'),
}
LABELS = {'Tj_C':'结温 / °C','T_C':'器件温度 / °C','Vgs_V':'栅源电压 / V',
          'Id_A':'漏极电流 / A','If_A':'正向电流 / A','Vds_V':'漏源电压 / V',
          'Vr_V':'反向电压 / V','di_dt_A_us':'换流斜率绝对值 / (A/µs)',
          'Rg_ohm':'总栅阻 / Ω','Vdc_V':'直流偏压 / V','f_Hz':'频率 / Hz',
          'Idc_A':'直流偏置 / A','Vce_V':'集射电压 / V'}
SOURCES = ('规格书', '实测', '原厂 SPICE', '仿真', '合成示例')


def number(value):
    if isinstance(value, bool) or not isinstance(value, (float, int, str)):
        raise ValueError('需要有效数字')
    try:
        n = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError('需要有效数字') from exc
    if not math.isfinite(n):
        raise ValueError('不接受 NaN 或无穷值')
    return n


def _text(s, field, limit=160):
    if not isinstance(s, str) or not s.strip() or len(s)>limit or any(ord(c)<32 for c in s):
        raise ValueError(field+'需要填写有效的单行文本')
    return s.strip()


def _identity(data):
    if not isinstance(data, dict) or data.get('kind') not in PROPS:
        raise ValueError('未知的器件特性')
    if data.get('source') not in SOURCES:
        raise ValueError('请选择数据来源')
    return dict(schema=SCHEMA, kind=data['kind'], manufacturer=_text(data.get('manufacturer'),'厂商'),
                model=_text(data.get('model'),'型号'), version=_text(data.get('version'),'版本'),
                source=data['source'], evidence=_text(data.get('evidence'),'来源记录',1024))


def digest(table):
    return sha256(json.dumps(table,sort_keys=True,ensure_ascii=False,allow_nan=False,
                             separators=(',',':')).encode()).hexdigest()


def validate(table):
    identity = _identity(table)
    if table.get('schema')!=SCHEMA or set(table)!=set(identity)|{'axes','values'}:
        raise ValueError('器件表字段或版本不匹配')
    prop = PROPS[table['kind']]
    axes = table['axes']
    if not isinstance(axes, list) or len(axes)!=len(prop.axes):
        raise ValueError('工况维度不正确')
    shape, clean = [], []
    for key, a in zip(prop.axes, axes):
        if not isinstance(a,list) or not 1<=len(a)<=MAX_POINTS:
            raise ValueError(key+' 坐标为空或过长')
        x = [number(v) for v in a]
        if any(u>=v for u,v in zip(x,x[1:])):
            raise ValueError(key+' 坐标应严格递增')
        if key in ('T_C','Tj_C'):
            if x[0]<=-273.15:
                raise ValueError('温度必须高于绝对零度')
        elif x[0]<0 or (key in ('di_dt_A_us','f_Hz') and x[0]==0):
            raise ValueError(key+' 取值超出有效范围，电压与电流使用幅值')
        clean.append(x)
        shape.append(len(x))
    values = table['values']
    if not isinstance(values,list) or math.prod(shape)!=len(values) or len(values)>MAX_POINTS:
        raise ValueError('器件表的工况数与数值个数不符或超过 100000 点')
    y = [number(v) for v in values]
    if min(y)<0 or (min(y)==0 and table['kind'] in ('rds','coss','ciss','cap','ind')):
        raise ValueError(prop.column+' 取值超出有效范围')
    if table['kind']=='vf' and np.any(np.diff(np.reshape(y,shape),axis=-1)<0):
        raise ValueError('同温度下 Vf 随 If 回退，请核对曲线与电流单位')
    return dict(identity, axes=clean, values=y)


def build(kind, rows, *, manufacturer, model, version, source, evidence):
    """Long format in the declared file units. Never fill missing corners."""
    prop = PROPS[kind]
    dims = [set() for _ in prop.axes]
    grid = {}
    for line, row in enumerate(rows,2):
        if len(row)!=len(prop.header):
            raise ValueError(f'第 {line} 行应有 {len(prop.header)} 列')
        try:
            *point, value = map(number,row)
        except ValueError as exc:
            raise ValueError(f'第 {line} 行，{exc}') from exc
        key = tuple(point)
        if key in grid:
            raise ValueError(f'第 {line} 行工况重复 {key}')
        grid[key] = value*prop.factor
        if len(grid)>MAX_POINTS:
            raise ValueError('每张特性表最多 100000 个工况')
        for axis,x in zip(dims,point):
            axis.add(x)
    if not grid:
        raise ValueError('请提供至少一行工况数据')
    axes = [sorted(a) for a in dims]
    gap = math.prod(map(len,axes))-len(grid)
    if gap:
        missing = next(k for k in itertools.product(*axes) if k not in grid)
        raise ValueError(f'缺少 {gap} 个工况，首个缺失点为 '+', '.join(
            f'{k}={v:g}' for k,v in zip(prop.axes,missing)))
    return validate(dict(schema=SCHEMA,kind=kind,manufacturer=manufacturer,model=model,version=version,
                         source=source,evidence=evidence,axes=axes,
                         values=[grid[k] for k in itertools.product(*axes)]))


def _records(path):
    path=Path(path)
    if path.stat().st_size>16*1024**2:
        raise ValueError('请使用不超过 16 MiB 的文件')
    if path.suffix.lower()=='.xlsx':
        from openpyxl import load_workbook
        from zipfile import ZipFile
        with ZipFile(path) as z:
            if sum(x.file_size for x in z.infolist()) > 64*1024**2:
                raise ValueError('Excel 内容过大，请另存单表 CSV')
        wb = load_workbook(path,read_only=True,data_only=True,keep_links=False)
        try:
            sheet=wb.active
            if len(wb.worksheets)!=1 or (sheet.max_column or 0)>10 or (sheet.max_row or 0)>MAX_POINTS+1:
                raise ValueError('请将单张特性表另存为一个工作簿')
            yield from sheet.iter_rows(values_only=True)
        finally:
            wb.close()
    else:
        text=path.read_text(encoding='utf-8-sig')
        if not text.strip():
            raise ValueError('数据文件为空')
        first=text.strip().splitlines()[0]
        sep=max((',',';','\t','，'),key=first.count)
        yield from csv.reader(io.StringIO(text),delimiter=sep)


def read_rows(path, kind, fixed=None):
    """Read a grid or one XY trace labelled with its constant conditions."""
    prop=PROPS[kind]
    header=prop.header
    if fixed is not None:
        if set(fixed)!=set(prop.axes[:-1]):
            raise ValueError('请逐一标明该条曲线的固定工况')
        header=header[-2:]
    rows=(row for row in _records(path) if any(v is not None and str(v).strip() for v in row))
    names=tuple(str(s).strip() for s in next(rows,()))
    if len(names)!=len(header) or set(names)!=set(header):
        raise ValueError('请按列名和单位导入，首行应为 '+','.join(header))
    order=[names.index(n) for n in header]
    prefix=[] if fixed is None else [number(fixed[k]) for k in prop.axes[:-1]]
    for i,row in enumerate(rows,2):
        if len(row)!=len(names):
            raise ValueError(f'第 {i} 行列数与表头不符')
        yield prefix+[row[n] for n in order]


def read_table(path, kind, **identity):
    path=Path(path)
    identity.setdefault('evidence',path.name+' · SHA256 '+sha256(path.read_bytes()).hexdigest()
                        if path.stat().st_size<=16*1024**2 else path.name)
    return build(kind,read_rows(path,kind),**identity)


def rows(table):
    prop=PROPS[table['kind']]
    return ((*point,value/prop.factor) for point,value in zip(itertools.product(*table['axes']),table['values']))


def write_csv(path,table):
    table=validate(table)
    with Path(path).open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(PROPS[table['kind']].header)
        writer.writerows(rows(table))


def lookup(table, *coordinates, python=False):
    """Vectorized multilinear interpolation. Inputs broadcast, no extrapolation."""
    from power_kernel import device_lookup
    axes = [np.asarray(a,dtype=float) for a in table['axes']]
    labels=PROPS[table['kind']].axes
    if len(coordinates)!=len(labels):
        raise ValueError('缺少器件查表工况')
    coords = np.broadcast_arrays(*(np.asarray(a,dtype=float) for a in coordinates))
    shape = coords[0].shape
    pts = np.column_stack([a.reshape(-1) for a in coords])
    for k,(axis,key) in enumerate(zip(axes,labels)):
        x=pts[:,k]
        if not x.size or not np.all(np.isfinite(x)):
            raise ValueError('查表工况需要非空有限值')
        lo,hi = x.min(),x.max()
        tol = 32*np.finfo(float).eps*max(abs(axis[0]),abs(axis[-1]),1.)
        if lo<axis[0]-tol or hi>axis[-1]+tol:
            raise ValueError(f"{table['model']} · {key} 工况 {lo:.6g}～{hi:.6g} 超出表内范围 "
                             f"{axis[0]:.6g}～{axis[-1]:.6g}。请补充数据或切回原模型。")
        np.clip(x,axis[0],axis[-1],out=x)
    data=np.asarray(table['values'],dtype=float).reshape(tuple(map(len,axes)))
    result=None if python else device_lookup(axes,data,pts)
    if result is None:
        from scipy.interpolate import RegularGridInterpolator
        # Collapse fixed axes after checking their conditions. SciPy's 2-D
        # evaluator can otherwise return NaN for a 1 x 1 grid.
        varying=[k for k,axis in enumerate(axes) if len(axis)>1]
        if varying:
            interp=RegularGridInterpolator([axes[k] for k in varying],np.squeeze(data),
                                           method='linear',bounds_error=True)
            result=interp(pts[:,varying])
        else:
            result=np.full(len(pts),data.item())
    if not np.isfinite(result).all():
        raise ValueError('插值结果无效，请核对数据范围')
    return result.reshape(shape) if shape else float(result[0])


def store(table, directory=None):
    from vendor_library import directory as home, _write
    data=validate(table)
    folder=Path(directory) if directory else home()/'characteristics'
    path=folder/(digest(data)+'.json')
    _write(path,data)
    return path


def library(kind, model='', directory=None):
    from vendor_library import directory as home
    folder=Path(directory) if directory else home()/'characteristics'
    for path in sorted(folder.glob('*.json')):
        table=validate(json.loads(path.read_bytes()))
        if digest(table)!=path.stem:
            raise ValueError('模型库数据已变更，请重新导入 '+path.name)
        if table['kind']==kind and (not model or table['model'].casefold()==model.strip().casefold()):
            yield table


def bind(table, temperature_C, *, enabled=True, slope=None, preset=None):
    table=validate(table)
    if type(enabled) is not bool:
        raise ValueError('启用状态须为布尔值')
    temp=number(temperature_C)
    if temp<table['axes'][0][0] or temp>table['axes'][0][-1]:
        raise ValueError('设定温度超出表内范围')
    entry=dict(table=table,temperature_C=temp,enabled=enabled)
    if preset is not None:
        if preset not in ('curve','multi') or table['kind'] not in ('vf','rds'):
            raise ValueError('示例档位仅支持导通电阻和正向压降')
        temps=table['axes'][0]
        if len(temps)<2 or not temps[0]<=25.<=temps[-1] or len(table['axes'][-1])<2:
            raise ValueError('示例需要覆盖 25 °C 的多温度、多电流数据')
        entry['preset']=preset
    if table['kind']=='qrr':
        entry['slope']=number(slope)
        if entry['slope']<=0:
            raise ValueError('换流斜率幅值必须大于零')
    elif slope is not None:
        raise ValueError('当前特性不使用换流斜率')
    return entry


def validate_bank(bank):
    if not isinstance(bank,dict) or len(bank)>512:
        raise ValueError('器件多维特性应按位号和计算项保存')
    result={}
    for key,b in bank.items():
        if not isinstance(key,str) or key.count(':')!=1 or not isinstance(b,dict):
            raise ValueError('无效的多维特性绑定')
        ref,kind=key.split(':')
        if kind not in PROPS or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,30}',ref):
            raise ValueError('未知多维特性或位号 '+key)
        if set(b)-{'enabled','temperature_C','table','slope','preset'} or not {'enabled','temperature_C','table'}<=set(b):
            raise ValueError('请指定表格、启用状态和温度 '+key)
        item=bind(**b)
        if item['table']['kind']!=kind:
            raise ValueError('表格类型与绑定不一致 '+key)
        result[key]=item
    return result
