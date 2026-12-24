"""Application service shared by future Web/API clients and today's desktop.

No server, GUI or report libraries are imported at module import time. Formula
modules are deliberately reused rather than translated into another language.
"""
from __future__ import annotations

import copy
from functools import lru_cache
from datetime import datetime, timezone
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import math
from pathlib import Path
import platform
import re
import tempfile
import os
from typing import Any, Callable, Literal

from . import CONTRACT_VERSION, MODEL_VERSION
from .contracts import content_hash, json_value
from .snapshot_copy import snapshot_copy

Analysis = Literal['selected', 'endpoints']
CancelCallback = Callable[[], bool]
ProgressCallback = Callable[[int, int, str], None]


class SpecValidationError(ValueError):
    def __init__(self, issues):
        self.issues = issues
        super().__init__('; '.join(issue['message'] for issue in issues))


def _parameters(spec):
    from runtime_resources import configure_numeric_threads
    configure_numeric_threads()
    if not isinstance(spec, dict):
        raise SpecValidationError([dict(field='$', code='type', message='设计输入必须为 JSON 对象')])
    from .specification import load_spec
    from .catalog import parameter_catalog
    from power_stage import validate_design_inputs
    try:
        # load_spec builds on private defaults. Detach user-supplied nested
        # values at entry, before decoding any optional model configuration.
        p = load_spec(snapshot_copy(spec))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise SpecValidationError([dict(field='$', code='decode', message=str(exc))]) from exc
    issues = []
    for row in parameter_catalog():
        key, kind = row['name'], row['type']
        if key not in p:
            continue
        value = p[key]
        if key in ('input_capacitors','output_capacitors') and value is None:
            continue  # Legacy scalar banks remain valid until explicitly edited.
        correct = (isinstance(value, (int, float)) and not isinstance(value, bool) if kind == 'number'
                   else isinstance(value, bool) if kind == 'boolean'
                   else isinstance(value, str) if kind == 'string'
                   else isinstance(value, list) if kind == 'array'
                   else isinstance(value, dict))
        if not correct:
            issues.append(dict(field=key, code='type', message=f'{key} 应为 {kind}'))
        elif kind == 'number' and not math.isfinite(value):
            issues.append(dict(field=key, code='finite', message=f'{key} 必须为有限数值'))
    if issues:
        raise SpecValidationError(issues)
    diagnostics = []
    try:
        json_value(p, diagnostics)
    except TypeError as exc:
        raise SpecValidationError([dict(field='$', code='json_type', message=str(exc))]) from exc
    if diagnostics:
        raise SpecValidationError([dict(field=row['path'], code='finite',
            message=row['path']+' 必须为有限数值') for row in diagnostics])
    try:
        # Reuse existing conditional engineering rules; do not duplicate them.
        validate_design_inputs(p)
    except (ValueError, TypeError, KeyError) as exc:
        message = str(exc)
        field = next((key for key in p if message.startswith(key + ' ')), '$')
        raise SpecValidationError([dict(field=field, code='engineering_input', message=message)]) from exc
    return p


def validate_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Decode and validate inputs without solving the converter.

    Success is not proof of feasibility, convergence or hardware safety.
    """
    try:
        return dict(ok=True, spec=json_value(_parameters(spec)), issues=[], scope='input-validation-only')
    except SpecValidationError as exc:
        return dict(ok=False, spec=None, issues=exc.issues, scope='input-validation-only')


@lru_cache(maxsize=6)
def _runtime_version(name):
    """Installed dependencies are fixed for this interpreter's lifetime.

    Store only successful lookups. Missing metadata is retried, and each
    snapshot owns its own package map. Never cache user files or evidence.
    """
    return version(name)


def _provenance(spec):
    from capacitor_impedance import active_curve
    root = Path(__file__).resolve().parents[1]
    names = ('capacitor_banks.py','capacitor_impedance.py','power_stage.py', 'loss_model.py', 'semiconductor.py', 'magnetics.py', 'inductor_selection.py',
             'waveforms.py', 'capripple.py', 'plants.py', 'qr_loop.py', 'loop_tuning.py',
             'design_checks.py', 'isolated_outputs.py', 'coupled_flyback.py', 'qr_coupled.py', 'qr_bias.py',
             'winding_coupling.py', 'winding_layout.py', 'winding_length.py', 'core_shape_catalog.py',
             'resources/core_shapes/catalog.json', 'transformer_geometry.py', 'transformer_geometry_contract.py',
             'transformer_turns.py', 'transformer_gap.py', 'voltage_nodes.py', 'custom_cores.py',
             'input_voltage_range.py', 'analysis_workflows.py', 'flyback_clamp.py',
             'active_clamp.py', 'mp6005.py', 'psr_loop.py', 'multi_output_loop.py', 'output_capacitors.py', 'cross_regulation.py',
             'diode_curves.py', 'mos_curves.py', 'mos_gate_charge.py', 'mos_gate.py',
             'device_lut.py', 'device_lut_models.py', 'power_kernel.py', 'native/power_kernel.cpp',
             'mos_manual.py', 'device_curve_sources.py', 'config_io.py', 'component_management.py',
             'parasitics.py', 'parasitic_ringing.py', 'switching_stress.py', 'examples/40W_CCM_FLYBACK.json')
    paths = [root / name for name in names] + sorted((root / 'design_engine').glob('*.py'))
    sources = {}
    for path in paths:
        try:
            data = path.read_bytes()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            continue  # Frozen builds may omit all source files.
        except PermissionError:
            if path.is_dir():
                continue  # Windows reports directory reads as access denied.
            raise
        sources[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
    packages = {}
    for name in ('numpy', 'scipy', 'control', 'matplotlib', 'python-docx', 'openpyxl'):
        try:
            packages[name] = _runtime_version(name)
        except PackageNotFoundError:
            packages[name] = None
    curves = {key: content_hash(json_value(spec[key])) for key in
              ('mos_miller_curve', 'mos_charge_curve', 'diode_curves','device_luts') if spec.get(key)}
    banks = {key: spec.get(key) for key in ('input_capacitors', 'output_capacitors')}
    banks.update({f'OUT{index}.output_capacitors': rail.get('output_capacitors')
                  for index, rail in enumerate(spec.get('outputs') or (), 1)})
    for label, bank in banks.items():
        for index, cap in enumerate(bank or (), 1):
            curve = active_curve(cap)
            if curve:
                curves[f'{label}.{index}'] = content_hash(json_value(curve))
    return dict(model_version=MODEL_VERSION,
                code_fingerprint=content_hash(sources) if sources else None,
                source_complete=all(name in sources for name in names),
                source_hashes=sources, python=platform.python_version(), packages=packages,
                curve_hashes=curves, provenance_scope='available-source-files; not a physical accuracy certificate')


def prepare_endpoint_bundle(parameters: dict[str, Any], *, cancelled: CancelCallback | None = None,
                            progress: ProgressCallback | None = None, include_loop: bool = True,
                            include_cross_regulation: bool = True,
                            include_efficiency: bool = True) -> dict[str, Any]:
    """Desktop-compatible preparation; all additional calculations happen here.

    Exporters receive this completed bundle and must not redesign the hardware.
    """
    from input_voltage_range import calculate_input_endpoints
    from calculation_scheduler import CalculationCancelled
    cancel = cancelled if cancelled is not None else lambda: False
    # calculate_input_endpoints detaches the entire input at its boundary.
    bundle = calculate_input_endpoints(parameters, include_loop=include_loop,
        include_cross_regulation=include_cross_regulation, cancelled=cancel, progress=progress)
    if include_efficiency:
        _prepare_efficiency(bundle, cancel)
    if cancel():
        raise CalculationCancelled()
    return bundle


def _prepare_efficiency(bundle, cancel, case_id=None):
    """Use the same load grid and fixed hardware for eager and deferred scans."""
    from calculation_scheduler import calculate_report_efficiency_curve, CalculationCancelled
    from calculation_scheduler import parameter_signature
    from mos_manual import distinct_endpoints
    efficiency_curves = {}
    for case in bundle['cases']:
        if cancel():
            raise CalculationCancelled()
        if case.get('result') is not None and not case.get('error'):
            electrical = dict(case['p'])
            if not distinct_endpoints(electrical):
                electrical.pop('input_voltage_case', None)
            coupled = bool(case['result']['op'].get('coupled_model'))
            key = (parameter_signature(electrical), coupled)
            if case.get('efficiency_curve') is not None:
                efficiency_curves[key] = case['efficiency_curve']
                continue
            if case_id is not None and case['id'] != case_id:
                continue
            if key not in efficiency_curves:
                efficiency_curves[key] = calculate_report_efficiency_curve(
                    dict(p=case['p'], coupled=coupled), cancel)
            case['efficiency_curve'] = copy.deepcopy(efficiency_curves[key])


def _public_result(value, include_waveforms):
    """Keep canonical wf data, never duplicate private periodic-solver traces."""
    if isinstance(value, dict):
        projected = {key: _public_result(child, include_waveforms) for key, child in value.items()
                     if key != 'coupled_solution' and (include_waveforms or key != 'wf')}
        if not include_waveforms and 'acceptance_ports' in projected:
            projected['acceptance_ports'].pop('traces', None)
        return projected
    if isinstance(value, (tuple, list)):
        return [_public_result(child, include_waveforms) for child in value]
    return value  # Arrays are converted/copied once at the strict JSON boundary.


class DesignRun:
    """Owned runtime data plus a versioned, strict-JSON view.

    Consumers get copies, never mutable engine-owned dictionaries. Transfer-
    function objects remain runtime-only; saved JSON is a read-only audit record,
    not a pickle or a promise of bit-identical re-execution on another platform.
    """
    def __init__(self, spec: dict[str, Any], bundle: dict[str, Any],
                 analysis: Analysis, options: dict[str, bool]):
        self._spec = snapshot_copy(spec)
        self._bundle = snapshot_copy(bundle)
        self._analysis = analysis
        self._options = dict(options)
        self._created = datetime.now(timezone.utc).isoformat()
        self._provenance = _provenance(self._spec)

    def runtime_bundle(self) -> dict[str, Any]:
        return snapshot_copy(self._bundle)

    def with_efficiency(self, *, cancelled=None, case_id=None):
        """Return a new prepared snapshot, retaining the original on cancellation."""
        if self._options['include_efficiency']:
            return self
        from input_voltage_range import _cancellation_scope
        cancel = cancelled if cancelled is not None else lambda: False
        with _cancellation_scope(cancel):
            prepared = copy.copy(self)
            prepared._bundle = self.runtime_bundle()
            _prepare_efficiency(prepared._bundle, cancel, case_id)
            complete = all(c.get('error') or c.get('result') is None or c.get('efficiency_curve') is not None
                           for c in prepared._bundle['cases'])
            prepared._options = dict(self._options, include_efficiency=complete)
        return prepared

    def report_preview(self):
        """Bounded measurements and waveform samples for a live report view."""
        from report_demo_data import design_readout
        metrics, trace = design_readout(self._bundle)
        failed = sum(bool(case.get('error') or case.get('result') is None) for case in self._bundle['cases'])
        return metrics, trace, failed

    @property
    def analysis(self) -> Analysis:
        return self._analysis

    def reports(self) -> list[dict[str, Any]]:
        from .reporting import report_for_result
        reports = []
        for case in self._bundle['cases']:
            if case.get('error') or case.get('result') is None:
                report = dict(ok=False, error=case.get('error') or 'Missing calculation result')
            else:
                public = {key: copy.deepcopy(value) for key, value in case['p'].items() if not key.startswith('_')}
                report = report_for_result(case['p'], case['result'], public)
            reports.append(dict(id=case['id'], V_in=case['voltage'], report=report))
        return copy.deepcopy(reports)

    def legacy_report(self) -> dict[str, Any]:
        """Preserve the original scalar/range API keys and numerical values."""
        from .reporting import report_for_result
        case = self._bundle['cases'][0]
        context = self._bundle if 'V_in_min' in self._spec else None
        return report_for_result(case['p'], case['result'], self._spec, context)

    def legacy_endpoints(self) -> dict[str, Any]:
        cases = self.reports()
        return dict(base_spec=copy.deepcopy(self._bundle['base_spec']),
                    hardware=copy.deepcopy(self._bundle['hardware']),
                    hardware_reference='Vinmin', fixed_hardware=self._bundle['fixed_hardware'],
                    same_voltage=self._bundle['same_voltage'], cases=cases,
                    ok=all(case['report']['ok'] for case in cases),
                    cross_regulation=copy.deepcopy(self._bundle.get('cross_regulation')))

    def to_dict(self, *, include_waveforms: bool = True, include_details: bool = True) -> dict[str, Any]:
        cases = []
        for case, report in zip(self._bundle['cases'], self.reports()):
            result = _public_result(case.get('result'), include_waveforms) if include_details else None
            cases.append(dict(id=case['id'], V_in=case['voltage'],
                parameters={key: value for key, value in case['p'].items() if not key.startswith('_')},
                result=result, summary=report['report'], checks=case.get('checks', []),
                error=case.get('error'), loop_error=case.get('loop_error'),
                efficiency_curve=case.get('efficiency_curve')))
        diagnostics = []
        payload = json_value(dict(schema=CONTRACT_VERSION, model_version=MODEL_VERSION,
            analysis=self.analysis, options=dict(self._options, include_waveforms=include_waveforms,
                                               include_details=include_details),
            spec=self._spec, hardware=self._bundle.get('hardware', {}),
            hardware_reference=self._bundle.get('hardware_reference'),
            fixed_hardware=self._bundle.get('fixed_hardware', False), cases=cases,
            cross_regulation=self._bundle.get('cross_regulation'), provenance=self._provenance,
            ok=all(case['summary'].get('ok', False) for case in cases)), diagnostics)
        payload['numeric_diagnostics'] = diagnostics
        payload['snapshot_id'] = content_hash(payload)
        payload['created_at'] = self._created
        return payload

    def save(self, path: str | Path, *, include_waveforms: bool = True) -> str:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        payload = self.to_dict(include_waveforms=include_waveforms)
        # Interrupted writes never leave a half-written final engineering record.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent,
                                             prefix=destination.name + '.', suffix='.tmp', delete=False) as stream:
                temporary = stream.name
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=2)
                stream.write('\n')
            os.replace(temporary, destination)
        finally:
            if temporary is not None and os.path.exists(temporary):
                os.unlink(temporary)
        return payload['snapshot_id']


def read_snapshot(path: str | Path) -> dict[str, Any]:
    def reject_constant(value):
        raise ValueError(f'Invalid JSON numeric token: {value}')
    payload = json.loads(Path(path).read_text(encoding='utf-8-sig'), parse_constant=reject_constant)
    if not isinstance(payload, dict) or payload.get('schema') != CONTRACT_VERSION:
        raise ValueError('不支持的设计快照版本')
    content = {key: value for key, value in payload.items() if key not in ('snapshot_id', 'created_at')}
    if payload.get('snapshot_id') != content_hash(content):
        raise ValueError('设计快照内容哈希不匹配，文件可能被修改或损坏')
    return payload


def _restore_nonfinite(snapshot):
    nonfinite = {'NaN': math.nan, '+Infinity': math.inf, '-Infinity': -math.inf}
    diagnostics = snapshot.get('numeric_diagnostics', [])
    if not isinstance(diagnostics, list):
        raise ValueError('设计快照的非有限数诊断格式无效')
    for entry in diagnostics:
        try:
            path = entry['path']
            parts = re.findall(r'\.([^.[\]]+)|\[(\d+)\]', path[1:])
            if path != '$' + ''.join(f'.{key}' if key else f'[{index}]' for key, index in parts):
                raise ValueError('invalid field path')
            keys = [key if key else int(index) for key, index in parts]
            target = snapshot
            for key in keys[:-1]:
                target = target[key]
            if entry['kind'] != 'nonfinite' or target[keys[-1]] is not None:
                raise ValueError('invalid nonfinite entry')
            target[keys[-1]] = nonfinite[entry['value']]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError('设计快照的非有限数诊断与数据不一致') from exc


def _restore_waveforms(wf, label):
    import numpy as np
    required = ('t', 'iL', 'i_sw', 'i_d', 'v_sw', 'v_d', 'i_c', 'i_in',
                'vout_ripple', 'vout', 'v_esl', 'ripple_pp')
    if not isinstance(wf, dict) or any(key not in wf for key in required):
        raise ValueError(f'{label} 缺少完整时域波形')
    time = wf['t']
    if not isinstance(time, list) or len(time) < 2:
        raise ValueError(f'{label} 时间轴缺少采样点')
    for key, values in wf.items():
        if isinstance(values, list) and key != 'outputs':
            if len(values) != len(time) or any(type(item) not in (int, float) for item in values):
                raise ValueError(f'{label} 波形 {key} 与时间轴不一致')
            wf[key] = np.asarray(values, dtype=float)
    if any(not isinstance(wf[key], np.ndarray) for key in required[:-1]):
        raise ValueError(f'{label} 缺少波形采样序列')
    if not np.isfinite(wf['t']).all() or np.any(np.diff(wf['t']) <= 0):
        raise ValueError(f'{label} 时间轴无效')
    children = wf.get('outputs', [])
    if not isinstance(children, list):
        raise ValueError(f'{label} 各输出波形格式无效')
    for index, child in enumerate(children, 1):
        _restore_waveforms(child, f'{label} OUT{index}')


def _restore_loop(loop):
    import numpy as np

    def complex_array(points, shape):
        source = np.asarray(points, dtype=object)
        if source.shape != shape:
            raise ValueError('频响数组维度不一致')
        values = [complex(sample['real'], sample['imag']) for sample in source.flat]
        return np.asarray(values, dtype=complex).reshape(shape)

    frequency = np.asarray(loop['f'], dtype=float)
    if (frequency.ndim != 1 or len(frequency) < 2 or not np.isfinite(frequency).all()
            or frequency[0] <= 0 or np.any(np.diff(frequency) <= 0)):
        raise ValueError('频率轴无效')
    shape = (3, len(frequency))
    phases = np.asarray(loop['phases'], dtype=float)
    if phases.shape != shape:
        raise ValueError('相频数组维度不一致')
    loop.update(f=frequency, gains=complex_array(loop['gains'], shape), phases=phases)
    multi = loop.get('multi_output')
    if multi:
        count = len(multi['outputs'])
        multi['reference'] = complex_array(multi['reference'], (count, len(frequency)))
        if multi['load'] is not None:
            multi['load'] = complex_array(multi['load'], (count, count, len(frequency)))


def _shared_saved_endpoint(left, right):
    """Only the named endpoint and a matching manual MOS label may differ."""
    if any(left[key] != right[key] for key in ('loop_error', 'checks', 'efficiency_curve')):
        return False
    if any(dict(case['parameters'], input_voltage_case='min') != left['parameters']
           for case in (left, right)):
        return False
    a, b = left['result'], right['result']
    if a == b:
        return True
    gate = b['semi']['switch'].get('gate') or {}
    if gate.get('manual_case') != 'max' or gate.get('label') != '手动四事件 Vinmax':
        return False
    gate = dict(gate, manual_case='min', label='手动四事件 Vinmin')
    return a == dict(b, semi=dict(b['semi'], switch=dict(b['semi']['switch'], gate=gate)))


def restore_report_bundle(payload: dict[str, Any]) -> dict[str, Any]:
    """Restore report data from a verified complete endpoint snapshot.

    Pass the result of read_snapshot. Rebuild only presentation arrays and
    saved metadata. Transfer functions and private solver traces stay absent.
    """
    from input_voltage_range import normalize_input_voltage_spec
    from mos_manual import distinct_endpoints

    if (not isinstance(payload, dict) or payload.get('schema') != CONTRACT_VERSION
            or payload.get('analysis') != 'endpoints'):
        raise ValueError('完整设计报告需要双端点设计快照')
    options = payload.get('options')
    if (not isinstance(options, dict) or options.get('include_details') is not True
            or options.get('include_waveforms') is not True):
        raise ValueError('设计快照未保存完整计算明细与波形')
    snapshot = copy.deepcopy(payload)
    _restore_nonfinite(snapshot)
    try:
        base = normalize_input_voltage_spec(snapshot['spec'])
        hardware = snapshot['hardware']
        if not isinstance(hardware, dict):
            raise ValueError('设计快照的固定硬件格式无效')
        saved = snapshot['cases']
        by_id = {case['id']: case for case in saved}
        if len(saved) != 2 or set(by_id) != {'Vinmin', 'Vinmax'}:
            raise ValueError('快照须包含 Vinmin 与 Vinmax 两个具名工况')
        left, right = (by_id[key] for key in ('Vinmin', 'Vinmax'))
        same_voltage = base['V_in_min'] == base['V_in_max']
        shared = (same_voltage and not distinct_endpoints(base)
                  and all(case.get('result') and not case.get('error') for case in (left, right))
                  and _shared_saved_endpoint(left, right))
        cases = []
        for case, selector in ((left, 'min'), (right, 'max')):
            label = case['id']
            p = case['parameters']
            voltage = case['V_in']
            if (voltage != base[f'V_in_{selector}'] or p['V_in'] != voltage
                    or p['topology'] != base['topology']):
                raise ValueError(f'{label} 快照工况与需求不一致')
            if case.get('error'):
                result = None
            else:
                result = case['result']
                if not isinstance(result, dict) or any(
                        not isinstance(result.get(key), dict) or not result[key]
                        for key in ('op', 'wf', 'capacitors', 'mag', 'semi')):
                    raise ValueError(f'{label} 缺少完整电路计算结果')
                if not isinstance(case['checks'], list) or not case['checks']:
                    raise ValueError(f'{label} 缺少设计核查结果')
                result['checks'] = case['checks']
                efficiency = case['efficiency_curve']
                if (not isinstance(efficiency, dict) or not efficiency.get('fracs')
                        or len(efficiency['fracs']) != len(efficiency['etas'])
                        or len(efficiency['fracs']) != len(efficiency['modes'])):
                    raise ValueError(f'{label} 缺少完整效率扫描')
                if shared and cases:
                    result.update(op=cases[0]['result']['op'], wf=cases[0]['result']['wf'])
                else:
                    _restore_waveforms(result['wf'], label)
                if result.get('loop') is not None:
                    _restore_loop(result['loop'])
                elif options.get('include_loop') and not case.get('loop_error'):
                    raise ValueError(f'{label} 缺少环路数据或失败记录')
                if result.get('outputs') and len(result['outputs']) != len(result['wf'].get('outputs') or []):
                    raise ValueError(f'{label} 各输出明细与波形数量不一致')
                rcd = (result['op'].get('qr_coupled_model') or {}).get('rcd_hardware')
                if rcd:
                    p['_qr_rcd_hardware'] = rcd
            for key, value in hardware.items():
                p['_fixed_' + key] = value
            cases.append(dict(id=label, voltage=voltage, V_in=voltage, p=p,
                              result=result, models=None, checks=case['checks'],
                              error=case['error'], loop_error=case['loop_error'],
                              efficiency_curve=case['efficiency_curve']))
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError(f'设计快照明细缺失或格式无效：{exc}') from exc
    return dict(base_spec=base, hardware=hardware,
                hardware_reference=snapshot.get('hardware_reference'),
                fixed_hardware=bool(snapshot.get('fixed_hardware')),
                reference_voltage=base['V_in_min'], same_voltage=same_voltage, cases=cases,
                cross_regulation=snapshot.get('cross_regulation'))


def calculate(spec: dict[str, Any], *, analysis: Analysis = 'selected', include_loop: bool = True,
              include_cross_regulation: bool = True, include_efficiency: bool = False,
              progress: ProgressCallback | None = None,
              cancelled: CancelCallback | None = None) -> DesignRun:
    if analysis not in ('selected', 'endpoints'):
        raise ValueError("analysis 必须为 'selected' 或 'endpoints'")
    return calculate_parameters(_parameters(spec), analysis=analysis, include_loop=include_loop,
        include_cross_regulation=include_cross_regulation, include_efficiency=include_efficiency,
        progress=progress, cancelled=cancelled)


def calculate_parameters(parameters: dict[str, Any], *, analysis: Analysis = 'selected',
                         include_loop: bool = True, include_cross_regulation: bool = True,
                         include_efficiency: bool = False, progress: ProgressCallback | None = None,
                         cancelled: CancelCallback | None = None) -> DesignRun:
    """Internal normalized-SI entry; external clients should use calculate()."""
    from input_voltage_range import (_cancellation_scope, has_input_voltage_range,
                                    calculate_input_operating_point)
    from .calculation import build_snapshot
    options = dict(include_loop=include_loop, include_cross_regulation=include_cross_regulation if analysis == 'endpoints' else False,
                   include_efficiency=include_efficiency)
    p = snapshot_copy(parameters)
    with _cancellation_scope(cancelled):
        if analysis == 'endpoints':
            bundle = prepare_endpoint_bundle(p, cancelled=cancelled, progress=progress, **options)
        elif analysis == 'selected':
            snap = (calculate_input_operating_point(p, include_loop=include_loop) if has_input_voltage_range(p)
                    else build_snapshot(p, include_loop=include_loop))
            label = ('Vinmax' if p.get('input_voltage_case') == 'max' else 'Vinmin') if has_input_voltage_range(p) else 'Nominal'
            case = dict(id=label, voltage=snap['p']['V_in'], p=snap['p'], result=snap['res'],
                        models=snap['models'], checks=snap['checks'], loop_error=snap['loop_error'], error=None)
            if include_efficiency:
                from calculation_scheduler import calculate_report_efficiency_curve
                case['efficiency_curve'] = calculate_report_efficiency_curve(
                    dict(p=case['p'], coupled=bool(case['result']['op'].get('coupled_model'))),
                    cancelled if cancelled is not None else lambda: False)
            bundle = dict(base_spec=p, hardware=snap.get('hardware', {}),
                hardware_reference='Vinmin' if has_input_voltage_range(p) else None,
                fixed_hardware=snap.get('fixed_hardware', False), cases=[case])
        else:
            raise ValueError("analysis 必须为 'selected' 或 'endpoints'")
    return DesignRun(p, bundle, analysis, options)


def export_report(run: DesignRun, path: str | Path, *, compensation_state: dict | None = None,
                  mos_real_time: bool = False, power_supply_name: str | None = None) -> dict[str, Any]:
    """Author only: consumes a prepared run, never silently solves new points."""
    if not isinstance(run, DesignRun) or run.analysis != 'endpoints':
        raise ValueError("报告需要 analysis='endpoints' 的设计快照")
    suffix = Path(path).suffix.lower()
    if suffix not in ('.docx', '.xlsx', '.html', '.htm'):
        raise ValueError('报告格式必须为 .docx、.xlsx 或 .html')
    bundle = run.runtime_bundle()
    bundle['power_supply_name'] = power_supply_name
    if bundle['base_spec']['topology'] != 'LLC' and any(
            case.get('result') is not None and not case.get('error') and not case.get('efficiency_curve')
            for case in bundle['cases']):
        raise ValueError('快照缺少效率扫描；请先以 include_efficiency=True 计算，导出阶段不会补算')
    if suffix == '.xlsx':
        from report_xlsx import export_input_range_xlsx as writer
    elif suffix in ('.html', '.htm'):
        from report_html import export_input_range_html as writer
    else:
        from input_range_report import export_input_range_docx as writer
    return writer(path, bundle, compensation_state=compensation_state, mos_real_time=mos_real_time)
