"""Offline manufacturer library. A BOM match alone never grants a grade.

Sources and approved digests travel with the application. File bytes, locally
confirmed mappings and per-design simulation records stay on this computer.
"""
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import zipfile

from app_resources import ROOT, resource_path
from vendor_spice_models import _inspect, normalize_models

BENCH = 'vendor-power-stage-v2'
LIMIT = 8 * 1024 * 1024
_FIELDS = ('manufacturer','source_url','pins','subcircuit','sha256')


def directory():
    home = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else ROOT
    local = home / 'user_data' / 'vendor_models'
    # A portable copy can carry its own data. In a developer checkout both
    # frozen packages share a library outside the replaceable version folder.
    if (not local.is_dir() and home.name in ('PowerDesignDesktop','PowerDesignWeb')
            and len(home.parents)>3 and home.parents[1].name=='Windows-x64'
            and home.parents[2].name=='releases' and (home.parents[3]/'vendor_library.py').is_file()):
        return home.parents[3] / 'user_data' / 'vendor_models'
    return local


@lru_cache(maxsize=1)
def _standard():
    data = json.loads(resource_path('resources/components/vendor_spice_catalog.json').read_bytes())
    if data.get('schema') != 1:
        raise ValueError('原厂模型目录格式不兼容')
    return data['parts']


def _hash(data):
    return sha256(data).hexdigest()


def _is_digest(key):
    return isinstance(key, str) and bool(re.fullmatch('[0-9a-f]{64}', key))


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        tmp = Path(fp.name)
        fp.write(data)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _write(path, obj):
    _save(path, (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode('utf8'))


def _read(path):
    try:
        if path.stat().st_size < LIMIT:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def catalog():
    """Overrides can only select known parts and local, content-addressed bytes."""
    parts = _standard().copy()
    overrides = _read(directory()/'confirmed.json')
    for name, row in overrides.items():
        if name not in parts or not isinstance(row, dict) or not _is_digest(row.get('sha256')):
            continue
        part = parts[name]
        try:
            pins = row['pins']
            if not isinstance(pins, list) or not all(isinstance(x, str) for x in pins):
                continue
            if sorted(pins)!=sorted(part['pins']) or not re.fullmatch(r'[\w.+-]+',row['subcircuit'],re.ASCII):
                continue
        except (KeyError,TypeError):
            continue
        parts[name] = dict(part, sha256=row['sha256'], pins=pins, subcircuit=row['subcircuit'],
                           note='本机手动核对的厂家文件与引脚。', local=True)
    return parts


def model_path(part):
    key = part.get('sha256')
    if not _is_digest(key):
        raise ValueError('待补原厂文件')
    return directory()/(key+'.lib')


@lru_cache(maxsize=48)
def _verified(path, digest, sub, n, stamp):
    data = path.read_bytes()
    return _hash(data)==digest and _inspect(data).get(sub, (None,))[0]==n


def available(part):
    if not part or not _is_digest(part.get('sha256')):
        return False
    try:
        path = model_path(part)
        s = path.stat()
        return s.st_size <= LIMIT and not path.is_symlink() and _verified(
            path,part['sha256'],part['subcircuit'],len(part['pins']),
            (s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_ino))
    except (OSError, ValueError):
        return False


def candidates(name, path, *, pin_count=None):
    """Read a single card or an archive in memory. Never extract user paths."""
    pin_count = len(_standard()[name]['pins']) if pin_count is None else pin_count
    path = Path(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError('文件过大，请单独选择模型库。')
    def inspect(filename, data):
        try:
            definitions = _inspect(data)
        except ValueError:
            return
        for sub, (count, kind) in definitions.items():
            if count == pin_count:
                yield filename, sub, kind, data
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            total = 0
            for f in z.infolist():
                if not f.filename.lower().endswith(('.lib','.mod','.txt','.prm','.cir','.sub','.sp')):
                    continue
                total += f.file_size
                if total > 64*1024*1024:
                    raise ValueError('请先解压并单独选择需要的模型库。')
                if f.file_size <= LIMIT:
                    yield from inspect(f.filename, z.read(f))
    elif path.stat().st_size<=LIMIT:
        yield from inspect(path.name, path.read_bytes())


def install(name, data, sub, pins, *, confirmed=False):
    """Only an explicit user confirmation can introduce a new library digest."""
    part = _standard()[name]
    approved = (part.get('sha256')==_hash(data) and part.get('subcircuit')==sub and part['pins']==pins)
    if not approved and not confirmed:
        raise ValueError('文件或声明不同，须人工核对原厂来源、型号、极性和端序。')
    if not data or len(data)>LIMIT:
        raise ValueError('单个模型文件须小于 8 MiB')
    for other, known in _standard().items():
        if (other!=name and known.get('sha256')==_hash(data)
                and known.get('subcircuit')==sub):
            raise ValueError('该模型已核定为 '+other+'，请勿绑定到其他料号。')
    part = dict(part, sha256=_hash(data), pins=pins, subcircuit=sub)
    ref = 'D1' if part['kind']=='diode' else 'Q1'
    normalize_models({ref: entry(name,part)},bank=True)
    declaration = _inspect(data).get(sub)
    if not declaration or declaration[0]!=len(pins) or (
            declaration[1]=='vendor_diode_card' and pins!=['A','K']):
        raise ValueError('模型声明或端子顺序不符。')
    _save(model_path(part), data)
    path = directory()/'confirmed.json'
    records = _read(path)
    if approved:
        records.pop(name,None)
    else:
        records[name] = dict(sha256=part['sha256'],pins=pins,subcircuit=sub)
    if records or path.exists():
        _write(path, records)
    _verified.cache_clear()


def entry(name,part):
    return dict({k:part[k] for k in _FIELDS}, part_number=name, path=str(model_path(part)))


def _match(row, item, parts):
    key = str(item.get('model') or '').strip().upper()
    name = next((x for x in parts if x.upper()==key), None)
    if not name:
        return None
    part = parts[name]
    company = str(item.get('manufacturer') or '').strip().casefold()
    allowed = {part['manufacturer'].casefold()}
    if part['manufacturer'].startswith('Vishay '):
        allowed.add('vishay')
    if part['manufacturer']=='Infineon Technologies':
        allowed.add('infineon')
    if company not in allowed:
        return None
    if row['kind'] != ('diode' if part['kind']=='diode' else 'mos'):
        return None
    return name


def positions(p, rows=None):
    if rows is None:
        from component_management import component_registry
        rows = component_registry(p)
    parts = catalog()
    items = (p.get('component_management') or {}).get('items') or {}
    explicit = (p.get('parasitic_config') or {}).get('vendor_models') or {}
    result = {}
    for row in rows:
        if row['kind'] not in ('mos','diode'):
            continue
        ref = row['ref']
        item = items.get(ref) or {}
        name = _match(row,item,parts)
        selected = parts.get(name)
        status = '待核对厂商与型号'
        if selected:
            status = '已入库' if available(selected) else (
                '文件缺失或已变' if selected.get('sha256') else '待补原厂文件')
        if ref in explicit or (ref=='D1' and 'D_O1' in explicit):
            status = '工程已单独绑定'
        result[ref] = dict(model=name or item.get('model',''), status=status,
                           part=selected, ready=status=='已入库')
    return result


def selected_models(matches):
    return {ref:entry(m['model'], m['part']) for ref,m in matches.items() if m['ready']}


def configuration(p):
    from engineering_acceptance import input_fingerprint
    return input_fingerprint(p,electrical_only=True)


def signature(models):
    # Scope includes every device used together, independent of local filenames.
    mapping = {ref:{k:v for k,v in item.items() if k!='path'} for ref,item in models.items()}
    return _hash(json.dumps(mapping,sort_keys=True,ensure_ascii=False).encode())


def proof_path(fp, models):
    if not _is_digest(fp):
        raise ValueError('无效的工程摘要')
    return directory()/'proofs'/(fp+'-'+signature(models)+'.json')


def record_digest(record):
    data = {k:v for k,v in record.items() if k!='record_sha256'}
    return _hash(json.dumps(data,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())


def _valid_metrics(metrics, mos):
    if not all(math.isfinite(metrics[k]) for k in ('swing_V','peak_A','max_V')):
        return False
    if metrics['swing_V']<=1e-4 or metrics['peak_A']<=1e-7:
        return False
    if mos:
        return math.isfinite(metrics['gate_V']) and metrics['gate_V']>=1
    return math.isfinite(metrics['forward_A']) and 1e-7<metrics['forward_A']<=metrics['peak_A']


def proof(p, rows=None, *, matches=None):
    if not (p.get('component_management') or {}).get('items') or (
            p.get('parasitic_config') or {}).get('vendor_models'):
        return {}
    models = selected_models(matches if matches is not None else positions(p,rows))
    if not models:
        return {}
    try:
        fp = configuration(p)
    except (TypeError,ValueError,KeyError):
        return {}
    saved = _read(proof_path(fp,models))
    if (saved.get('schema')!=BENCH or saved.get('fingerprint')!=fp
        or saved.get('binding')!=signature(models) or saved.get('temperature_C')!=27
        or saved.get('record_sha256')!=record_digest(saved)):
        return {}
    try:
        cases = saved['cases']
        voltages = sorted(set(float(p.get(k,p.get('V_in'))) for k in ('V_in_min','V_in_max')))
        if not isinstance(cases, list) or [x['voltage'] for x in cases]!=voltages or min(voltages)<=0:
            return {}
        from cot_settings import active
        from vendor_validation import stage_mapping
        mapping = stage_mapping(p,models,llc=p['topology']=='LLC',cot=active(p))
        for x in cases:
            if (not _is_digest(x['deck']) or not _is_digest(x['raw']) or not _is_digest(x['log'])
                or not x['solver'].startswith('LTspice ') or x['completed'] is not True
                or not x['scope'] or not 0<x['step_s']<=x['end_s']<=10
                or any(set(x[k])!=set(models) for k in ('probes','models','devices'))):
                return {}
            for ref,metrics in x['devices'].items():
                actual = x['models'][ref]
                if (any(actual[k]!=models[ref][k] for k in ('manufacturer','part_number','source_url','pins','subcircuit'))
                        or actual['library_sha256']!=models[ref]['sha256']
                        or actual['nominal_simulation_temperature_C']!=27):
                    return {}
                expected = {tag for tag,r in mapping.items() if r==ref}
                if not metrics or set(metrics)!=expected or set(x['probes'][ref])!=expected:
                    return {}
                for tag,m in metrics.items():
                    if (x['probes'][ref][tag]['probe']!='i(xv_'+tag.lower()+':vprobe)'
                            or not 0<=m['peak_at_s']<=x['end_s']*1.0001
                            or not math.isfinite(m['later_max_V']) or m['later_max_V']>m['max_V']
                            or not _valid_metrics(m,ref.startswith('Q'))):
                        return {}
    except (AttributeError,KeyError,TypeError,ValueError,IndexError,OverflowError):
        return {}
    return saved


def voltage_reviews(p, saved):
    """Screen transient peaks against the project's conservative voltage line.

    No pulse width classification or stress sign-off in this short experiment.
    """
    if not saved:
        return {}
    from component_management import normalize_management, rule_for
    config = normalize_management(p.get('component_management'))
    reviews = {}
    for ref in saved['cases'][0]['devices']:
        rating = config['items'].get(ref,{}).get('voltage_V')
        if not rating:
            reviews[ref] = '待补额定电压'
            continue
        factor = rule_for(config, 'mos_voltage' if ref.startswith('Q') else 'diode_voltage')['factor']
        limit = factor * rating
        peak, vin, instant = max((m['max_V'],c['voltage'],m['peak_at_s']) for c in saved['cases']
                                 for m in c['devices'][ref].values())
        if peak > limit:
            reviews[ref] = (f'{vin:g} V 输入，{instant*1e6:.4g} µs 时峰值 {peak:.5g} V，高于降额参考 {limit:g} V'
                            f'（额定 {rating:g} V）。请复核换流与初始条件。')
    return reviews


def qualified_grades(p, rows):
    """Stored scope is limited to the separate manufacturer-model circuit."""
    if not (directory()/'proofs').is_dir():
        return {}
    matches = positions(p, rows)
    saved = proof(p,matches=matches)
    if not saved:
        return {}
    vin = ' / '.join(f"{c['voltage']:g} V" for c in saved['cases'])
    reviews = voltage_reviews(p,saved)
    result = {}
    for ref,m in matches.items():
        if not m['ready']:
            continue
        part = m['part']
        scope = f"仅原厂模型短时验证 · {vin} · 27 °C"
        result[ref] = dict(level=4,label='L4 · 原厂短时验证',source=part['source_url'],
            bank_record=f"原厂库 · {ref} · {saved['record_sha256']}", review=reviews.get(ref,''),
            scope=scope, basis='原厂 SPICE · '+part['subcircuit']+' · '+' / '.join(part['pins']),
            reason=reviews.get(ref,'')+f"LTspice 已接入并复核 · 文件 {part['sha256'][:12]} · "
                   f"工况 {saved['fingerprint'][:12]}。不含常规计算与独立实测。",evidence={})
    return result
