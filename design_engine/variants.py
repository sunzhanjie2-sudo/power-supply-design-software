"""Bounded comparisons for automation. No GUI, report export or simulation."""
from __future__ import annotations

import math
from . import MODEL_VERSION
from .contracts import content_hash, json_value
from .service import _parameters, _provenance, prepare_endpoint_bundle, SpecValidationError
from .snapshot_copy import snapshot_copy
from .retuning import compensation_fields

SCHEMA = 'power-design.variants.v1'
MAX_VARIANTS = 32


def _options(p):
    """Only physical SI paths that can be changed in an ordinary project."""
    from capacitor_banks import bank
    from capacitor_impedance import active_curve
    from tolerance_analysis import available_variables

    options, banks = {}, {}
    integrated = (p.get('llc_magnetic_config') or {}).get('mode') == 'integrated'
    for row in available_variables(p):
        path = row['path']
        # Do not offer internal tolerance multipliers or change a fixed
        # parameter that would be shadowed by a selected model.
        if path.endswith(('Vf_diode', 'Vf_dout')) or path.startswith('cot_config.'):
            continue
        if integrated and path in ('llc_lr', 'llc_lm'):
            continue
        parts = path.split('.')
        owner = p['outputs'][int(parts[1])] if parts[0] == 'outputs' else p
        if len(parts) >= 3 and parts[-3] in ('input_capacitors', 'output_capacitors'):
            side = parts[-3].split('_')[0]
            group = tuple(parts[:-2])
            if group not in banks:
                banks[group] = bank(owner, side)
            if active_curve(banks[group][int(parts[-2])]) is not None:
                continue
        elif (len(parts) != (3 if parts[0] == 'outputs' else 1)
              or parts[-1] not in owner or owner[parts[-1]] != row['nominal']):
            continue
        options[path] = row
    for key in compensation_fields(p):
        options[key] = dict(path=key, label='补偿器 '+key, unit='Hz' if key != 'KP' else '',
                            nominal=p[key], positive=True, upper=None, signed=False)
    return options


def _invalid(path, code, message):
    raise SpecValidationError([dict(field=path, code=code, message=message)])


def _patch(spec, base, options, changes):
    """Preserve auto sizing, GUI metadata and units on all untouched fields."""
    from capacitor_banks import bank
    if not isinstance(changes, dict) or not changes:
        _invalid('changes', 'type', 'changes 应为非空的参数路径与 SI 数值映射')
    result = snapshot_copy(spec)
    for path, value in changes.items():
        if not isinstance(path, str) or path not in options:
            _invalid(str(path), 'unsupported', '请使用当前工程参数清单中的可改路径')
        option = options[path]
        if (type(value) not in (int, float) or not math.isfinite(value)
                or value < 0 or (option['positive'] and value == 0)
                or (option['upper'] is not None and value > option['upper'])):
            _invalid(path, 'range', '请输入清单范围内的有限 SI 数值')
        parts = path.split('.')
        owner, source = result, base
        if parts[0] == 'outputs':
            index = int(parts[1])
            owner, source = result['outputs'][index], base['outputs'][index]
            parts = parts[2:]
        if len(parts) == 3:
            key, index, field = parts
            if owner.get(key) is None:
                owner[key] = bank(source, key.split('_')[0])
            owner[key][int(index)][field] = float(value)
        else:
            if path == 'K':
                owner.pop('rcd_K', None)
            owner[parts[0]] = float(value)
    return result


def variant_spec(spec, changes):
    """Build a separate editable project for a follow-up review or export."""
    base = _parameters(spec)
    edited = _patch(spec, base, _options(base), changes)
    _parameters(edited)
    return edited


def _endpoint(case):
    from loop_acceptance import phase_margin_for_acceptance, phase_margin_review_reason
    from qr_bias import internal_port

    row = dict(id=case['id'], vin_V=case['voltage'], error=case.get('error'),
               loop_error=case.get('loop_error'))
    res = case.get('result')
    if not res or row['error']:
        row['error'] = row['error'] or '未取得工作点'
        return row
    op = res['op']
    loop = res.get('loop') or {}
    if not loop and not row['loop_error']:
        row['loop_error'] = '未取得环路结果'
    checks = case['checks']
    ports = res['acceptance_ports']['values']
    outputs = []
    for i, rail in enumerate(op.get('output_ops') or [op], 1):
        output = dict(id=f'OUT{i}', internal=internal_port(case['p'], i),
                      voltage_V=rail['V_out'], power_W=rail['P_out'],
                      diode_reverse_V=rail.get('V_d_max'))
        for key in ('ripple', 'transient', 'voltage_low', 'voltage_high'):
            metric = ports[f'out{i}_{key}']
            output[key+'_V'] = metric['value'] if metric['complete'] else None
            if not metric['complete']:
                output.setdefault('incomplete', {})[key] = metric['reason']
        outputs.append(output)
    row.update(mode=op['mode'], frequency_Hz=op['f_sw'], loss_W=res['P_total'], efficiency=res['eta'],
               switch_voltage_V=op['V_sw_max'], switch_peak_A=op['I_sw_pk'], outputs=outputs,
               fc_Hz=loop.get('fc'), min_pm_deg=phase_margin_for_acceptance(loop) if loop.get('fc') else None,
               pm_state=next((c['state'] for c in checks if c['id']=='phase_margin'), 'undefined'),
               pm_note=phase_margin_review_reason(loop), closed_loop_stable=loop.get('closed_loop_stable'),
               review=[{k:c[k] for k in ('id','name','value','comparison','limit','unit','margin')}
                       for c in checks if c['state']=='review' and c.get('limit') is not None],
               review_notes=[c['id'] for c in checks if c['state']=='review' and c.get('limit') is None],
               undefined=[c['id'] for c in checks if c['state']=='undefined'],
               warnings=op.get('warnings', []))
    return row


def _bundle(p, reference=None):
    if reference is None:
        return prepare_endpoint_bundle(p, include_loop=True, include_cross_regulation=False,
                                       include_efficiency=False)
    from input_voltage_range import calculate_input_endpoints
    return calculate_input_endpoints(p, include_loop=True, include_cross_regulation=False,
                                     _retune_from=reference)


def _solve(p, *, bundle=None):
    if bundle is None:
        bundle = _bundle(p)
    diagnostics = []
    cases = json_value([_endpoint(c) for c in bundle['cases']], diagnostics)
    complete = not diagnostics and all(not c['error'] and not c['loop_error'] for c in cases)
    payload = dict(status='completed' if complete else 'incomplete', cases=cases,
                   numeric_diagnostics=diagnostics)
    if bundle.get('retuned'):
        payload['power_stage_from'] = 'base'
    if complete:
        # No one-sided "worst case" if a margin is unavailable at either end.
        worst = {}
        for field, choose in [('loss_W', max), ('efficiency', min), ('min_pm_deg', min),
                              ('switch_voltage_V', max), ('switch_peak_A', max)]:
            if all(c[field] is not None for c in cases):
                case = choose(cases, key=lambda c: c[field])
                worst[field] = dict(value=case[field], endpoint=case['id'])
            else:
                worst[field] = None
        payload['endpoint_extremes'] = worst
    return payload


def evaluate_variants(spec, variants, *, cancelled=None):
    """An empty list discovers editable SI paths. Otherwise include a baseline.

    A completed calculation can have open checks. The result is never a hardware
    sign-off. Each different design gets its own Vinmin hardware selection.
    """
    from calculation_scheduler import CalculationCancelled, check_calculation_cancelled
    from input_voltage_range import _cancellation_scope
    response = dict(schema=SCHEMA, model_version=MODEL_VERSION, ok=False, max_variants=MAX_VARIANTS)
    if not isinstance(variants, list) or len(variants) > MAX_VARIANTS:
        return dict(response, error='invalid_batch', message=f'请提供最多 {MAX_VARIANTS} 组独立改动')
    with _cancellation_scope(cancelled):
        try:
            base = _parameters(spec)
            options = _options(base)
        except SpecValidationError as exc:
            return dict(response, error='invalid_spec', issues=exc.issues)
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            return dict(response, error='invalid_spec', message=str(exc))
        response.update(topology=base['topology'], control_mode=base['control_mode'])
        if not variants:
            return dict(response, ok=True, parameters=json_value(list(options.values())))
        from power_kernel import BACKEND
        response.update(scope='endpoints-with-loop', backend=BACKEND, excluded=['cross_regulation','efficiency_sweep',
                        'tolerance','simulation','engineering_acceptance'],
                        code_fingerprint=_provenance(base)['code_fingerprint'])
        rows, solved, ids = [], {}, set()
        # At most one full, privately owned baseline per call. Hardware edits
        # never replace this anchor or leak into a subsequent compensation edit.
        fields = set(compensation_fields(base))
        def tuning_only(item):
            return (isinstance(item, dict) and isinstance(item.get('changes'), dict)
                    and bool(item['changes']) and fields.issuperset(item['changes']))
        keep_base = any(tuning_only(item) for item in variants)
        baseline = None
        for index, item in enumerate([dict(id='base', changes={}), *variants]):
            check_calculation_cancelled()
            name = item.get('id') if isinstance(item, dict) else None
            row = dict(index=index, id=name if isinstance(name, str) else None)
            rows.append(row)
            try:
                if not isinstance(name, str) or not name.strip() or name != name.strip() or name in ids:
                    _invalid('id', 'invalid_id', '请用唯一非空名称，base 保留给基准方案')
                ids.add(name)
                if set(item) != {'id', 'changes'}:
                    _invalid('$', 'fields', '每个候选项仅包含 id 和 changes')
                changes = item['changes']
                p = _parameters(_patch(spec, base, options, changes)) if index else base
                key = content_hash(json_value(p))
                row.update(input_id=key, changes=dict(changes))
                if key in solved:
                    source, payload = solved[key]
                    row.update(snapshot_copy(payload), reused_from=source)
                else:
                    bundle = None
                    if not index and keep_base:
                        bundle = _bundle(p)
                    elif baseline is not None and tuning_only(item):
                        bundle = _bundle(p, reference=baseline)
                    payload = _solve(p, bundle=bundle)
                    row.update(payload)
                    if payload['status'] == 'completed':
                        if not index:
                            baseline = bundle
                        solved[key] = (name, payload)
            except CalculationCancelled:
                raise
            except SpecValidationError as exc:
                row.update(status='invalid', issues=exc.issues)
            except (ValueError, TypeError, KeyError, ArithmeticError, RuntimeError) as exc:
                row.update(status='error', message=f'{type(exc).__name__}: {exc}')
        return dict(response, ok=all(r['status']=='completed' for r in rows), results=rows)
