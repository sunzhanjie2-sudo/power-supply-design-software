"""Reuse only the power stage of a previously solved, privately owned design."""
from __future__ import annotations

import math

from .contracts import canonical_json
from .snapshot_copy import snapshot_copy


def compensation_fields(p):
    """Independent compensator coefficients used by plants.make_compensator."""
    from cot_settings import active
    from plants import resolve_controller_type
    if (p.get('topology') not in ('BUCK', 'BOOST', 'BUCK-BOOST', 'FLYBACK', 'QR-FLYBACK', 'ACF-FORWARD')
            or p.get('feedback_mode', 'SSR') != 'SSR' or active(p)
            or p.get('control_mode') not in ('Peak Current Mode', 'Voltage Mode')):
        return ()
    kind = resolve_controller_type(p.get('controller_type', 'auto'), p['control_mode'])
    keys = ('KP', 'fz1', 'fp1')
    return keys + ('fz2', 'fp2') if kind == 'type3' else keys


def changes_for_retune(previous, current):
    """Fail closed. Include private hardware, evidence and all nested settings.

    Do not use the electrical fingerprint here. It intentionally rounds some
    values and excludes display choice, frozen hardware and evidence.
    """
    if not previous or previous.keys() != current.keys():
        return None
    try:
        keys = compensation_fields(current)
        if not keys or not all(type(p.get(k)) in (int, float) and math.isfinite(p[k]) and p[k] > 0
                               for k in keys for p in (current, previous)):
            return None
        if all(previous[k] == current[k] for k in keys):
            return None

        def remaining(p):
            return canonical_json({k: v for k, v in p.items() if k not in keys})

        if remaining(current) != remaining(previous):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return {key: current[key] for key in keys}


def copy_power(result, changes):
    """Clone the original stage, retaining internal aliases but no loop evidence."""
    data = snapshot_copy({key: value for key, value in result.items()
                          if key not in ('loop', 'checks', 'acceptance_ports')})
    # Both the aggregate plant and individual rectifier operating points can
    # carry their own parameter copy. Do not rewrite user data by key name.
    def refresh(op):
        if op and op.get('aggregate_params') is not None:
            op['aggregate_params'].update(changes)

    refresh(data['op'])
    for op in data['op'].get('output_ops') or ():
        refresh(op)
    for rectifier in data['semi'].get('output_rectifiers') or ():
        refresh(rectifier.get('op'))
    return data


def reclose_loop(p, plant):
    """Rebuild Gc and Gvc*Gc using the same operations as the full factory."""
    from plants import make_compensator
    gvc = snapshot_copy(plant)
    gc = make_compensator(p).get_transfer_function()
    return gvc, gc, gvc * gc
