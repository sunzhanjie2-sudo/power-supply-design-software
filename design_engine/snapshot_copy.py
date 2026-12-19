"""Private copies of calculation inputs and snapshots, without shared mutable data."""
from copy import deepcopy

_SCALARS = frozenset((str, int, float, bool, complex, bytes, type(None)))


def snapshot_copy(value):
    """Copy plain parameter trees; keep standard semantics for arrays and models."""
    return _clone(value, {})


def _clone(value, memo):
    kind = type(value)
    if kind in _SCALARS:
        return value
    key = id(value)
    if key in memo:
        return memo[key]
    # Only plain dicts/lists take the fast path. The same per-call memo also
    # preserves aliases across numpy arrays, custom classes and containers.
    if kind is dict:
        result = memo[key] = {}
        for name, item in value.items():
            result[name if type(name) is str else _clone(name, memo)] = (
                item if type(item) in _SCALARS else _clone(item, memo))
        return result
    if kind is list:
        result = memo[key] = []
        for item in value:
            result.append(item if type(item) in _SCALARS else _clone(item, memo))
        return result
    return deepcopy(value, memo)
