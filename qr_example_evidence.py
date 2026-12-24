"""Only the cold-start observations from verified example circuits, never full-run evidence."""
import json
import math
from functools import lru_cache

from app_resources import resource_path

PUBLIC = "resources/spice/qr_startup_reference.json"
PERSONAL = "user_data/qr_startup_personal.json"
SCHEMA = "qr-bias-startup-v1"


@lru_cache(maxsize=2)
def _load(resource):
    # Read only packaged summaries. No path or measurement is taken from a project.
    return json.loads(resource_path(resource).read_text(encoding="utf-8"))


def _valid(case, voltage):
    bias = case["bias"]
    minimum, peak = bias["vcc_min_running"], bias["clamp_peak"]
    values = (minimum["value"], peak["value"], minimum["time_s"], peak["time_s"],
              bias["end_s"], bias["first_gate_s"])
    if not all(type(n) in (int, float) and math.isfinite(n) for n in values):
        return False
    return (case["voltage"] == voltage and len(case["netlist_sha256"]) == 64
            and bias["available"] is True and bias["complete"] is True
            and type(bias["maintained"]) is bool and bias["start_s"] == 0
            and 0 < bias["first_gate_s"] < bias["end_s"] and peak["value"] >= 0
            and 0 <= peak["time_s"] <= bias["end_s"]
            and 0 <= minimum["time_s"] <= bias["end_s"]
            and (not bias["maintained"] or (not bias["uvlo_fall_s"]
                 and bias["first_gate_s"] < bias["takeover_s"] <= bias["end_s"])))


def verified_input(data, key):
    """Certified alternatives must reproduce both stored cold-start decks exactly."""
    if data['electrical_fingerprint'] == key:
        return True
    pair = data.get('identical_decks', {}).get(key)
    return pair == {case: data['cases'][case]['netlist_sha256'] for case in ('Vinmin', 'Vinmax')}


def matching(parameters):
    """Return only the three bias metrics for an exact electrical match at both ends."""
    from engineering_acceptance import input_fingerprint
    from qr_bias import uses_auxiliary
    if not uses_auxiliary(parameters):
        return None
    key = input_fingerprint(parameters, electrical_only=True)
    for resource in (PUBLIC, PERSONAL):
        try:
            data = _load(resource)
            if data["schema"] != SCHEMA or not verified_input(data, key):
                continue
            cases = data["cases"]
            if all(_valid(cases[case], parameters[voltage]) for case, voltage in
                   (("Vinmin","V_in_min"), ("Vinmax","V_in_max"))):
                return {case: row["bias"] for case,row in cases.items()}, data["solver"]
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None
