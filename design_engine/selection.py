"""Bounded, auditable capacitor and gate-resistor selection on real projects."""
from __future__ import annotations

import json
from itertools import product
import math
from pathlib import Path

from .contracts import content_hash
from .service import _parameters, prepare_endpoint_bundle
from .snapshot_copy import snapshot_copy
from .variants import MAX_VARIANTS, _options, _patch, _solve

SCHEMA = 'power-design.selection.v1'
OBJECTIVES = ('ripple_V', 'transient_V', 'loss_W', 'min_pm_deg')
GATE = ('Rs_on', 'Rs_off')


def _parts():
    raw = (Path(__file__).resolve().parents[1]/'resources/components/example_passive_parts.json').read_bytes()
    return {k:v for k,v in json.loads(raw)['parts'].items()
            if v.get('kind') == 'capacitor' and v.get('voltage_V') and v.get('ripple_A')
            and all(f in v.get('calculation', {}) for f in ('C','ESR','ESL'))}


def _slots(p):
    from capacitor_banks import bank, output_ref
    from capacitor_impedance import CURVE_FIELD, THERMAL_FIELD
    from component_management import component_registry
    active = {c['ref'] for c in component_registry(p) if c['kind']=='capacitor'}
    slots = {}
    def add(ref, index, side, pos, cap):
        if ref in active:
            slots[ref] = dict(rail=index, side=side, index=pos, current=cap,
                              locked=bool(cap.get(CURVE_FIELD) or cap.get(THERMAL_FIELD) is not None))
    for j, cap in enumerate(bank(p,'input')):
        add('C_IN'+str(j+1), None, 'input', j, cap)
    multi = bool(p.get('outputs') or p.get('feedback_mode')=='PSR-MP6005')
    for i, rail in enumerate(p.get('outputs') or [p]):
        for j, cap in enumerate(bank(rail)):
            add(output_ref(i+1,j+1,multi), i if p.get('outputs') else None, 'output', j, cap)
    return slots


def _dimensions(plan, slots, catalog, options):
    if not isinstance(plan, dict) or set(plan)-{'capacitors','parameters','objective'}:
        raise ValueError('计划仅接受 capacitors、parameters 和 objective')
    if plan.get('objective', 'ripple_V') not in OBJECTIVES:
        raise ValueError('请从清单选择排序指标')
    axes = []
    count = 1
    for key in ('capacitors','parameters'):
        group = plan.get(key, {})
        if not isinstance(group, dict):
            raise ValueError(f'{key} 需要按位号或参数列出备选值')
        for name, choices in group.items():
            if not isinstance(choices, list) or not choices:
                raise ValueError(f'{name} 的候选列表为空或格式错误')
            count *= len(choices)
            if count > MAX_VARIANTS:
                raise ValueError(f'最多 {MAX_VARIANTS} 种组合，请缩小候选集合')
            if key=='capacitors':
                if name not in slots or slots[name]['locked']:
                    raise ValueError(f'{name} 不可替换，请检查位号、阻抗曲线或专用热阻')
                if not all(isinstance(v,str) and v in catalog for v in choices):
                    raise ValueError(f'{name} 存在未知料号')
            elif (name not in GATE or name not in options or
                  not all(type(v) in (float,int) and math.isfinite(v) and v>0 for v in choices)):
                raise ValueError(f'{name} 仅支持当前工程可调的正栅极电阻值，单位 Ω')
            if len(set(choices)) != len(choices):
                raise ValueError(f'{name} 含重复选项')
            axes.append([(key, name, choice) for choice in choices])
    if not axes:
        raise ValueError('请指定至少一组电容或栅极电阻候选')
    for values in product(*axes):
        edits = dict(capacitors={},parameters={})
        for key, name, choice in values:
            edits[key][name] = choice
        yield edits


def _candidate(spec, base, options, slots, parts, edits):
    from capacitor_banks import bank, LEGACY_INPUT, LEGACY_OUTPUT
    from component_management import normalize_management
    changes = {k:v for k,v in edits['parameters'].items() if base[k] != v}
    project = _patch(spec, base, options, changes) if changes else snapshot_copy(spec)
    if not edits['capacitors']:
        return project
    bom = normalize_management(base.get('component_management'))
    project['component_management'] = bom
    selected = project.setdefault('__real_parts', {'version':1}).setdefault('selections', {})
    for ref, code in edits['capacitors'].items():
        part, slot = parts[code], slots[ref]
        rail, side = slot['rail'], slot['side']
        owner = project if rail is None else project['outputs'][rail]
        raw = base if rail is None else base['outputs'][rail]
        key = side+'_capacitors'
        if owner.get(key) is None:
            owner[key] = bank(raw, side)
        owner[key][slot['index']] = snapshot_copy(part['calculation'])
        # Keep the legacy pair in sync, including unit-bearing desktop inputs.
        fields = LEGACY_INPUT if side=='input' else LEGACY_OUTPUT
        for i, cap in enumerate(owner[key][:2]):
            for name, attribute in zip(fields[3*i:3*i+3], ('C','ESR','ESL')):
                owner[name] = cap[attribute]
        owner[fields[-1]] = len(owner[key])>1
        info = {k:part[k] for k in ('manufacturer','model','package','voltage_V','ripple_A',
                                    'capacitor_type','conditions') if k in part}
        urls = [s['url'] if isinstance(s,dict) else s for s in part.get('sources',[])]
        info['note'] = ' '.join([part.get('note',''), *urls]).strip()
        bom['items'][ref] = info
        selected[ref] = dict(catalog='passive', key=code)
    return project


def _review(project, objective, cancelled):
    from engineering_acceptance import report_snapshot
    from .compensation import _closed_loop_stable
    p = _parameters(project)
    bundle = prepare_endpoint_bundle(p, include_loop=True, include_efficiency=False,
                                     include_cross_regulation=True, cancelled=cancelled)
    report = report_snapshot(bundle['base_spec'], range_result=bundle)
    run = _solve(p, bundle=bundle)
    summary = report['summary']
    cross = bundle.get('cross_regulation') or {}
    pending = [dict(id=row['id'], name=row['name'], unit=row['unit'], endpoint=k,
                    value=v.get('calculation'), limit=v.get('limit'), state=v['status'],
                    reason=v.get('reason') or v.get('pending_reason') or row.get('note'))
               for row in report['rows'] for k,v in row['cases'].items()
               if v.get('status') not in ('pass','na')]
    failures = []
    if run['status']!='completed' or not bundle.get('fixed_hardware'):
        failures.append('双端计算未完成或硬件未固定')
    if summary['state']!='pass':
        failures.append(summary['label'])
    if cross.get('supported') and not cross.get('complete'):
        failures.append('交叉调整率未完整求解')
    feedback = int(p.get('feedback_output',1))-1 if p.get('outputs') else 0
    endpoints, scores = [], []
    for case, raw in zip(run['cases'], bundle['cases'], strict=True):
        outputs = case.get('outputs') or []
        port = outputs[feedback] if 0 <= feedback < len(outputs) else {}
        metrics = {k:case.get(k) for k in ('min_pm_deg','loss_W','fc_Hz','switch_voltage_V')}
        metrics.update({k:port.get(k) for k in ('transient_V','ripple_V')})
        stable = _closed_loop_stable(raw)
        endpoints.append(dict(endpoint=case['id'],vin_V=case['vin_V'], stable=stable, **metrics,
                              error=case['error'] or case['loop_error']))
        if not stable or case.get('pm_state')!='pass':
            failures.append(case['id']+' 环路稳定性或相位裕度未通过')
        if metrics[objective] is not None and math.isfinite(metrics[objective]):
            scores.append(metrics[objective])
    if len(scores)!=2:
        failures.append('双端排序指标不完整')
    worst = (min if objective=='min_pm_deg' else max)(scores) if len(scores)==2 else None
    return dict(eligible=not failures, reasons=failures, endpoints=endpoints, worst=worst,
                project_id=content_hash(project), acceptance=summary['state'], pending=pending,
                cross={k:cross[k] for k in ('supported','complete','successful_cases','total_cases','error') if k in cross})


def select_components(spec, plan=None, *, cancelled=None, progress=None):
    """Discover parts or rank a full grid. Returns no writable engineering decision."""
    from calculation_scheduler import check_calculation_cancelled, CalculationCancelled
    from input_voltage_range import _cancellation_scope
    from . import MODEL_VERSION
    from power_kernel import BACKEND
    result = dict(schema=SCHEMA, model_version=MODEL_VERSION, backend=BACKEND, ok=False,
                  scope='dual-input-calculation-and-supported-cross-regulation',
                  excluded=['hardware_tolerance','simulation','measurement','mechanical_fit'])
    try:
        base = _parameters(spec)
        options, slots, parts = _options(base), _slots(base), _parts()
        result.update(input_id=content_hash(spec), catalog_id=content_hash(parts))
        if plan is None:
            return dict(result, ok=True, status='catalog', max_combinations=MAX_VARIANTS,
                        objectives=list(OBJECTIVES), slots=slots,
                        parameters={k:options[k] for k in GATE if k in options}, parts=parts)
        grid = list(_dimensions(plan, slots, parts, options))
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        return dict(result, status='invalid', message=str(exc))
    objective = plan.get('objective','ripple_V')
    rows = []
    with _cancellation_scope(cancelled):
        for i, edits in enumerate([None,*grid]):
            check_calculation_cancelled()
            row = dict(id=f'P{i:02d}' if i else 'base', edits=edits, change_count=0)
            try:
                if edits:
                    actual = spec.get('__real_parts', {}).get('selections', {})
                    row['change_count'] = sum(base[k] != v for k,v in edits['parameters'].items())
                    for ref, code in edits['capacitors'].items():
                        values = parts[code]['calculation']
                        if (actual.get(ref, {}).get('key') != code or
                                any(slots[ref]['current'].get(k) != v for k,v in values.items())):
                            row['change_count'] += 1
                project = spec if not i else _candidate(spec, base, options, slots, parts, edits)
                row.update(_review(project, objective, cancelled))
            except CalculationCancelled:
                raise
            except (ValueError, ArithmeticError, RuntimeError, TypeError, KeyError) as exc:
                row.update(eligible=False, reasons=[str(exc)], acceptance='error')
            rows.append(row)
            if progress:
                progress(i+1, len(grid)+1)
        check_calculation_cancelled()
    valid = [row for row in rows if row['eligible']]
    direction = -1 if objective == 'min_pm_deg' else 1
    valid.sort(key=lambda r:(direction*r['worst'], r['change_count']))
    best = valid[0] if valid else None
    status = 'review' if not best else 'keep' if best['id']=='base' else 'selected'
    return dict(result, status=status, ok=bool(best), objective=objective, results=rows,
                ranking=[row['id'] for row in valid], winner=best['id'] if best else None)


def selected_project(spec, result):
    """Only produce a checked copy. The original and catalog must still match."""
    if (result.get('schema')!=SCHEMA or result.get('status')!='selected'
            or not result.get('ok') or result.get('input_id')!=content_hash(spec)):
        raise ValueError('未选出替代方案或原工程已变更')
    parts = _parts()
    if result.get('catalog_id')!=content_hash(parts):
        raise ValueError('器件库已变更，请重新选型')
    row = next((r for r in result['results'] if r['id']==result['winner'] and r['eligible']), None)
    if not row:
        raise ValueError('未找到通过的候选')
    base = _parameters(spec)
    options, slots = _options(base), _slots(base)
    edits = row['edits']
    plan = {k:{ref:[v] for ref,v in items.items()} for k,items in edits.items()}
    verified = next(_dimensions(plan,slots,parts,options))
    project = _candidate(spec,base,options,slots,parts,verified)
    if content_hash(project)!=row['project_id']:
        raise ValueError('候选工程与复算结果不一致')
    _parameters(project)
    return project
