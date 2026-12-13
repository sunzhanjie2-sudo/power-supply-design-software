"""Phase-margin acceptance shared by design calculations and reports."""
import math
from numbers import Real


MIN_PHASE_MARGIN_DEG = 45.0


def phase_margin_review_reason(loop):
    """An estimated Bode result can be useful for tuning before it is admissible evidence."""
    return ((loop or {}).get('model') or {}).get('margin_review_reason', '')


def phase_margin_for_acceptance(loop):
    return None if phase_margin_review_reason(loop) else (loop or {}).get('min_pm')


def phase_margin_passes(value):
    return isinstance(value, Real) and math.isfinite(value) and value > MIN_PHASE_MARGIN_DEG
