"""One runtime snapshot constructor for desktop, range analysis and services."""
from .snapshot_copy import snapshot_copy


def build_snapshot(parameters, result=None, *, include_loop=True, for_tolerance=False,
                   _retune_plant=None):
    from calculation_scheduler import CalculationCancelled, check_calculation_cancelled
    from loss_model import compute_design
    from design_checks import check_catalog
    from input_voltage_range import _gate_context

    p = snapshot_copy(parameters)
    check_calculation_cancelled()
    res = _gate_context(compute_design(p) if result is None else result, p)
    if res.get('lut_projection'):
        from device_lut_models import projected
        p=projected(p,res)
    models, error = None, None
    res['loop'] = None
    if include_loop:
        try:
            from plants import build_loop_models
            from loop_tuning import analyze_loop
            if _retune_plant is None:
                models, _ = build_loop_models(p, res['op'])
            else:
                from .retuning import reclose_loop
                models = reclose_loop(p, _retune_plant)
            res['loop'] = analyze_loop(p, models, res['op'])
        except CalculationCancelled:
            raise
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
    check_calculation_cancelled()
    # Tolerance statistics and the design checks consume the same physical
    # devices at this point. Keep the per-case catalog out of shared results.
    extra = {}
    # Only the fresh solve owns these rails. A provided snapshot may have
    # different loads, turns or capacitor banks, even at the same input.
    op = res['op']
    resolved = None
    if (result is None and p.get('outputs') and op.get('output_turns')
            and not (op.get('coupled_model') or {}).get('ideal_fallback')):
        resolved = (op['outputs'], op['output_turns'])
    if for_tolerance:
        from component_management import evaluate_components
        extra['component_checks'] = evaluate_components(
            p, res, checks_only=True, _rails=resolved[0] if resolved else None)['checks']
    checks = check_catalog(p, res, res['loop'], loop_error=error, _resolved=resolved, **extra)
    res['checks'] = checks
    return dict(p=p, op=res['op'], wf=res['wf'], res=res, result=res,
                checks=checks, models=models, loop_error=error, **extra)
