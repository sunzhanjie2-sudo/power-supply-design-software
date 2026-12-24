"""Per-designator model provenance. Evidence levels do not change acceptance."""
import hashlib
from functools import lru_cache
import math
import re

LEVELS = {1: '基础估算', 2: '参数可追溯', 3: '多工况拟合', 4: '原厂或辨识', 5: '独立实测验证'}
KINDS = {'curve': '规格书曲线', 'fit': '多温度、多工况拟合',
         'vendor': '原厂 SPICE 模型', 'identified': '实测辨识模型'}
FIELDS = (('source', '来源文件、版本或数据集编号'), ('scope', '适用温度、频率与工况范围'),
          ('record', '拟合 / 辨识记录或模型核对记录'), ('validation', '独立实测记录编号'),
          ('metric', '独立验证指标与工况'), ('error_pct', '最大绝对相对误差 / %'),
          ('limit_pct', '预先规定的误差上限 / %'))
GUIDE = ('L1 合成数据或参数来源待核。L2 与资料库相符的参数或可追溯的启用曲线。'
         'L3 有多温度、多工况的拟合记录。L4 有原厂仿真模型核对记录或实测辨识记录。'
         'L5 在 L4 基础上，以独立实测工况验证且误差达标。')
NOTICE = '分级按当前配置和登记证据评定，仅覆盖所列模型与工况，不能替代器件降额与整机验收。'


def normalize_evidence(raw):
    keys = {k for k,_ in FIELDS} | {'kind','binding'}
    if not isinstance(raw, dict) or set(raw)-keys or raw.get('kind') not in tuple(KINDS):
        raise ValueError('器件模型证据类型或字段无效')
    record = {'kind': raw['kind']}
    for key,label in FIELDS:
        value = raw.get(key)
        if value in (None, ''):
            continue
        if key.endswith('_pct'):
            if (isinstance(value, bool) or not isinstance(value, (int,float)) or
                    not math.isfinite(value) or value < 0 or (key == 'limit_pct' and value == 0)):
                raise ValueError(label+' 应为有限非负数，误差上限须大于零')
            record[key] = float(value)
        else:
            if not isinstance(value,str) or len(value)>500:
                raise ValueError(label+' 应为 500 字以内的文字')
            if value.strip():
                record[key] = value.strip()
    binding = raw.get('binding', '')
    if not isinstance(binding,str) or (binding and not re.fullmatch('[a-f0-9]{64}',binding)):
        raise ValueError('模型证据与工程的绑定标识无效')
    if binding:
        record['binding'] = binding
    return record


def _binding(ref, fingerprint):
    return hashlib.sha256((ref + ':' + fingerprint).encode('utf8')).hexdigest()


def bind(p, ref, evidence):
    """Explicit attestation by the engineer. Never bind during load or refresh."""
    from engineering_acceptance import input_fingerprint
    return normalize_evidence(dict(evidence, binding=_binding(ref,input_fingerprint(p,electrical_only=True))))


def check_vendor_file(p, ref):
    """Explicit desktop action only. Loading a project or a report never reads its paths."""
    from vendor_spice_models import prepare_models
    position = 'D_O1' if ref == 'D1' else ref
    models = (p.get('parasitic_config') or {}).get('vendor_models') or {}
    entry = models.get(position)
    if p.get('topology') != 'QR-FLYBACK' or not entry:
        raise ValueError(f'请先在「仿真配置中心 → 电路仿真 → 开关应力模型」为 {position} 绑定原厂文件。')
    items = (p.get('component_management') or {}).get('items') or {}
    model = ((items.get(ref) or {}).get('model') or '').strip()
    if not model or model.casefold() != (entry.get('part_number') or '').strip().casefold():
        raise ValueError(f'{ref} 的 BOM 料号与原厂文件登记的料号不一致。')
    if not entry.get('sha256'):
        raise ValueError('缺少绑定时的 SHA-256。请在开关应力模型中重新选择原厂文件。')
    # Check only the selected device. The complete export also checks cross-library collisions.
    checked,_ = prepare_models({position:entry},len(p.get('outputs') or [None]),component_items=items)
    row = checked[position]
    return dict(kind='vendor', source=row['source_url'],
                record=f"{ref} · {model} · {row['subcircuit']}（{'/'.join(row['pins'])}）"
                       f" · SHA-256 {row['library_sha256']}")


def _curve_sources(p):
    from capacitor_banks import output_ref
    from capacitor_impedance import active_curve
    from device_curve_sources import targets, source_for, curve_for
    sources = {}
    def add(ref, label, curve):
        if curve:
            source = curve.get('source') or curve.get('import_file') or ''
            name = ' '.join(str(source.get(k) or '') for k in ('filename','sha256')).strip() if isinstance(source,dict) else source
            sources.setdefault(ref,[]).append((label, str(name or ''), str(curve.get('name',''))))
    for row in targets(p):
        if source_for(p,row['target']) == 'curve':
            add(row['ref'],row['role'],curve_for(p,row['target']))
    for key, binding in p.get('device_luts', {}).items():
        if binding['enabled']:
            from device_lut import PROPS
            ref, kind = key.split(':')
            data = binding['table']
            from device_lut_models import part_group
            for r in part_group(p,ref):
                label='单工况曲线' if binding.get('preset')=='curve' else '多维表'
                sources.setdefault(r, []).append((PROPS[kind].name+label,
                    data['source']+' · '+data['evidence'], data['model']))
    for i,cap in enumerate(p.get('input_capacitors') or [],1):
        add('C_IN'+str(i),'阻抗曲线',active_curve(cap))
    multi = bool(p.get('outputs') or p.get('feedback_mode')=='PSR-MP6005')
    for i,rail in enumerate(p.get('outputs') or [p],1):
        for j,cap in enumerate(rail.get('output_capacitors') or [],1):
            add(output_ref(i,j,multi),'阻抗曲线',active_curve(cap))
    return sources


def _synthetic(text):
    return any(word in text.casefold() for word in ('合成','非实测','示意','synthetic','not_for_design','demo_'))


@lru_cache(maxsize=1)
def _parts():
    from example_qr_margin import _catalog
    return {(part['manufacturer'],part['model']): part
            for kind in ('semiconductor','passive') for part in _catalog(kind).values()
            if part.get('model') and part.get('manufacturer')}


def _catalog_match(p, row, item, caps):
    """Trace only active values. A part number or a rating alone is insufficient."""
    part = _parts().get((item.get('manufacturer'),item.get('model')))
    if not part or not item.get('conditions'):
        return None
    ref = row['ref']
    values = p
    params = part.get('calculator_parameters') or {}
    source = part.get('source_url')
    if ref in caps:
        values = caps[ref]
        params = part.get('calculation') or {}
        source = next((x['url'] for x in part.get('sources',[]) if x.get('url')),None)
        basis = '固定 C、ESR 与资料库一致，ESL 单独复核'
    elif ref in ('Q1','Q2') and row['kind']=='mos':
        if p.get('parasitic_config',{}).get('vendor_models',{}).get(ref):
            return None
        params = {k:v for k,v in params.items() if k not in ('tr','tf')}
        if ref == 'Q1' and p.get('mos_manual_events'):
            from mos_manual import manual_platform, normalize_events
            if manual_platform(p):
                events = normalize_events(p['mos_manual_events'],p)
                for case in events.values():
                    for edge,event in case.items():
                        for key,value in (('Vgp_'+edge,event['Vgp']),('Qgs',event['Qgs'])):
                            if key in params and not math.isclose(value,params[key],rel_tol=1e-10):
                                return None
                params = {k:v for k,v in params.items() if k not in ('Vgp_on','Vgp_off','Qgs')}
        basis = '固定导通电阻、栅电荷及电容等参数'
    elif row['kind']=='diode':
        if ref=='D_IN':
            key = 'Vf_din'
        elif ref in ('D1','D_OUT') or re.fullmatch(r'D_(?:O|B)\d+',ref):
            key = 'Vf_dout' if ref.startswith(('D_B','D_OUT')) else 'Vf_diode'
            if ref not in ('D1','D_OUT'):
                index = int(ref[3:])-1
                rails = p.get('outputs') or []
                if not 0 <= index < len(rails):
                    return None
                values = rails[index]
        else:
            return None
        if key not in params:
            return None
        keys = (key,'Qrr') if key=='Vf_diode' and 'Qrr' in params else (key,)
        params = {k: params[k] for k in keys}
        basis = '固定正向压降' + ('与反向恢复电荷' if len(keys)>1 else '')
    else:
        return None
    if not params or not source or not all(
            isinstance(values.get(k),(int,float)) and math.isclose(values[k],v,rel_tol=1e-10)
            for k,v in params.items()):
        return None
    return basis,source


def _grade(ref, item, curves, vendor, fingerprint, matched=None, verified=None):
    record = item.get('model_evidence') or {}
    kind, source, scope = (record.get(k,'') for k in ('kind','source','scope'))
    names = '、'.join(dict.fromkeys(label for label,_,_ in curves))
    model = item.get('model') or ''
    basic = names or '固定参数或等效模型'
    if ref=='T1' and not curves:
        basic = '绕组与磁芯参数'
    if vendor:
        basic += '，另绑 SPICE'
    def result(level, reason):
        return dict(level=level, label=f'L{level} · '+LEVELS[level], basis=basic,
                    source=source or '、'.join(x for _,x,_ in curves if x) or ('见额定条件与资料' if item.get('conditions') else ''),
                    scope=scope, reason=reason, evidence=record.copy())
    if _synthetic(' '.join([model,item.get("manufacturer",""),source,*[name+' '+tag for _,name,tag in curves]])):
        return result(1,'教学合成数据，不作实测或规格书曲线。')
    if record and record.get('binding') != _binding(ref, fingerprint):
        return result(1,'证据未绑定或电气输入已变，需重新核对。')
    traced = curves and all(re.search(r'https?://\S+|\b[a-f0-9]{64}\b', name, re.I) for _,name,_ in curves)
    base = 2 if traced else 1
    if not record:
        if matched and not curves:
            basic,source = matched
            scope = '按 BOM 所列参考条件'
            return result(2,'已核对料号与参数。保留资料中的估读和等效假设。')
        return result(base, '有曲线来源，频温范围与外推需复核。' if traced else
                      ('已加载曲线，待登记来源和范围。' if curves else '待补模型来源与适用工况。'))
    if not (model and source and scope):
        return result(base,'待补型号、来源与适用范围。')
    if kind=='curve':
        return result(2,'仅评定已启用曲线，区间外另核。') if curves else result(1,'当前未启用该位号的曲线。')
    if not record.get('record'):
        return result(base,'待补拟合、辨识或模型核对记录。')
    if kind=='fit':
        return result(3,'按登记的多工况拟合记录评定，待独立验证。')
    if kind == 'vendor' and record['record'].startswith('原厂库 · '):
        # A manual measurement can extend only the exact checked local bench.
        # A copied project alone cannot confer L4/L5 on a different installation.
        if not verified or (record['record'], source, scope) != (
                verified['bank_record'], verified['source'], verified['scope']):
            return result(base, '原厂库短时记录缺失或已变化，请重新核对原厂模型与实测记录。')
        basic = verified['basis']
    elif kind=='vendor':
        if not (vendor and vendor.get('part_number','').strip().casefold()==model.strip().casefold()
                and vendor.get('source_url') and re.fullmatch('[a-fA-F0-9]{64}',vendor.get('sha256',''))):
            return result(base,'需绑定来源、料号相符且有 SHA-256 的原厂模型。')
        basic = '原厂 SPICE · 仅仿真通路'
    else:
        basic = '实测辨识 · 工程师登记'
    validation = record.get('validation','')
    if (not validation or validation.casefold() in (source.casefold(),record['record'].casefold())
            or not record.get('metric') or _synthetic(validation) or
            'error_pct' not in record or 'limit_pct' not in record):
        return result(4,'待补独立实测记录、验证指标与误差限值。')
    error, limit = record['error_pct'],record['limit_pct']
    if error > limit:
        return result(4,f'独立验证超限，{error:g}% > {limit:g}%。需复核模型。')
    return result(5,f"独立实测 {validation} · {record['metric']} · 误差 {error:g}% ≤ {limit:g}%。")


def grades(p, rows, items):
    from engineering_acceptance import input_fingerprint
    from capacitor_banks import output_ref
    from vendor_library import qualified_grades
    validated = qualified_grades(p,rows)
    curves = _curve_sources(p)
    multi = bool(p.get('outputs') or p.get('feedback_mode')=='PSR-MP6005')
    caps = {'C_IN'+str(i):c for i,c in enumerate(p.get('input_capacitors') or [],1)}
    for i,rail in enumerate(p.get('outputs') or [p],1):
        caps.update({output_ref(i,j,multi):c for j,c in enumerate(rail.get('output_capacitors') or [],1)})
    models = (p.get('parasitic_config') or {}).get('vendor_models') or {}
    fingerprint = input_fingerprint(p,electrical_only=True) if any(i.get('model_evidence') for i in items.values()) else None
    for row in rows:
        ref = row['ref']
        if row['kind'] in ('connector','block','load') or ref=='N_A':
            continue
        vendor = models.get('D_O1' if ref=='D1' else ref) if p.get('topology')=='QR-FLYBACK' else None
        item = items.get(ref,{})
        if (ref in validated and not item.get('model_evidence') and not vendor
                and not any(label.endswith(('多维表','单工况曲线')) for label,_,_ in curves.get(ref,()))):
            row['credibility'] = validated[ref]
            continue
        matched = _catalog_match(p,row,item,caps) if item.get('model') and not curves.get(ref) else None
        grade = _grade(ref,item,curves.get(ref,[]),vendor,fingerprint,matched,validated.get(ref))
        if ref in validated:
            checked = validated[ref]
            if checked.get('review'):
                grade['review'] = checked['review']
                grade['reason'] = checked['review']+'。'+grade['reason']
            if (grade['evidence'].get('kind') == 'vendor' and grade['level'] >= 4 and
                    grade['evidence'].get('record') == checked['bank_record']):
                grade['bank_record'] = checked['bank_record']
                if grade['level'] == 4:
                    grade['label'] = checked['label']
        row['credibility'] = grade
