"""Re-solve the book's frozen three-output circuit while varying only k(S1,S2).

Run with the project's numerical Python. The reader and Word manuals consume
the resulting evidence without running an optimizer when a page is opened.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads

configure_numeric_threads()
import numpy as np
from coupled_flyback import _Circuit, _periodic_solution, _segment_integrals
from cross_regulation import summarize
from winding_coupling import shorted_port_response

ARCHIVE = Path(__file__).with_name('cross_regulation_worked_example.json')
OUTPUT = Path(__file__).with_name('coupling_cross_lesson.json')
BASE_K = .995
# Integer ticks prevent drift at the reference and at the two printed limits.
COUPLINGS = (BASE_K, *(i / 4000 for i in range(3968, 3993) if i != 3980))


def variant_matrix(hardware, k12):
    matrix = np.array(hardware['matrix'])
    matrix[1, 2] = matrix[2, 1] = k12 * np.sqrt(matrix[1, 1] * matrix[2, 2])
    np.linalg.cholesky(matrix)
    return matrix


def solve_corner(hardware, matrix, corner, input_drop):
    """The archive supplies the fixed electrical inputs; scale and duty are optimizer seeds."""
    h = hardware
    rated = np.array(corner['powers'])
    seed_ratio = rated / h['rated']
    scale = np.maximum(h['current_scale'] * seed_ratio, .01)
    bus = corner['V_in'] - input_drop
    args = (tuple(map(tuple, matrix)), tuple(h['dcr']), bus, tuple(h['vf']), tuple(h['rd']),
            h['ron'], h['rs'], h['clamp'], h['period'])
    p = _periodic_solution(*args, tuple(h['target']), tuple(h['blocking']), tuple(rated), h['main'],
                           tuple(scale), tuple(h['initial'] * seed_ratio), corner['D'], h['nominal_sw_peak'])
    output = p['voltage'] - h['blocking']
    resistance = np.square(h['target']) / rated
    charge, squares, q_on, q2_on, q_clamp = p['integrals']
    period = h['period']
    np.testing.assert_allclose(charge[1:] / period, output / resistance, rtol=2e-5, atol=2e-8)
    # The clamp returns to the power bus. Use the same bus boundary for the energy check.
    pin = bus * q_on / period
    losses = (np.dot(h['dcr'], squares) + np.dot(h['rd'], squares[1:]) + (h['ron'] + h['rs']) * q2_on +
              np.dot(np.add(h['vf'], h['blocking']), charge[1:]) + h['clamp'] * q_clamp) / period
    balance = float(pin - np.sum(output**2 / resistance) - losses)
    if abs(balance) > max(.001, .002 * pin):
        raise ValueError(f'{corner["id"]} lacks periodic energy balance: {balance:g} W')
    case = dict(id=corner['id'], V_in=corner['V_in'], powers=corner['powers'], status='ok',
                voltages=output.tolist(), D=p['duty'], charge2_nC=charge[2]*1e9,
                residual=max(abs(p['error'])), energy_error_W=balance)
    return case, p, _Circuit(*args)


def pulse(circuit, point):
    """Positive rectifier current on OUT2, with times relative to MOS turn-off."""
    _, segments = circuit.cycle(point['start'], point['voltage'], point['duty'])
    off = circuit.period * point['duty']
    trace = []
    for seg in segments:
        if 2 not in seg.active:
            continue
        times = np.linspace(0, seg.dt, 33)
        current = seg.flow.prepare_current(seg.initial, seg.voltage)(times)[seg.active.index(2)]
        trace.extend([[round((seg.t+t-off)*1e9, 6), round(float(i), 9)] for t, i in zip(times, current)])
    if not trace or min(t for t, i in trace) < -1e-4 or abs(trace[-1][1]) > 1e-6:
        raise ValueError('Expected the complete OUT2 charging pulse inside the off interval.')
    area = np.trapezoid([i for t,i in trace], [t for t,i in trace])  # A ns = nC
    exact = point['integrals'][0][2]*1e9
    if abs(area - exact) > .001*exact:
        raise ValueError('The displayed pulse must preserve its analytical charge to 0.1%.')
    return trace


def collect():
    original = json.loads(ARCHIVE.read_bytes())
    h = original['focus']['inputs']
    book = original['result']
    corners = book['cases']
    focus = next(c for c in corners if c['id']==original['focus']['case_id'])
    drop = focus['V_in'] - h['vin']
    r2 = h['target'][1]**2 / focus['powers'][1]
    baseline = {}
    variants = []
    for k12 in COUPLINGS:
        matrix = variant_matrix(h, k12)
        cases, waveforms = [], {}
        for corner in corners:
            case, point, circuit = solve_corner(h, matrix, corner, drop)
            cases.append(case)
            if k12 == BASE_K:
                np.testing.assert_allclose(case['voltages'], corner['voltages'], atol=2e-6, rtol=0)
            key = case['id']
            if k12 == BASE_K:
                baseline[key] = point
            old = baseline[key]
            _, fixed_segments = circuit.cycle(old['start'], old['voltage'], old['duty'])
            q_fixed = _segment_integrals(fixed_segments, len(matrix), squares=False)[0][2]
            r_load = h['target'][1]**2 / corner['powers'][1]
            demand = (old['voltage'][1] - h['blocking'][1]) / r_load * h['period']
            waveforms[key] = dict(trace=pulse(circuit, point), fixed_net_nC=(q_fixed-demand)*1e9)
        stats = summarize(book['rails'], cases, book['feedback_output'])
        if len(cases)!=16 or not all(row['complete'] for row in stats):
            raise ValueError('A coupling comparison requires all sixteen verified corners.')
        variants.append(dict(k12=k12, mutual12_uH=matrix[1,2]*1e6,
                             short2_by1_nH=shorted_port_response(matrix, 2, [1])[0]*1e9,
                             shortP_by2_nH=shorted_port_response(matrix, 0, [2])[0]*1e9,
                             shortP_by_all_nH=shorted_port_response(matrix, 0, [1,2,3])[0]*1e9,
                             cases=cases, waves=waveforms, cross2_pct=stats[1]['cross_only_pct'],
                             span2_pct=stats[1]['span_pct']))
        print(f'k12={k12}: 16 corners, OUT2 max cross={stats[1]["cross_only_pct"]:.5f}%', flush=True)
    return dict(schema='power-design.coupling-cross-lesson.v1',
                source=ARCHIVE.name, source_sha256=sha256(ARCHIVE.read_bytes()).hexdigest(),
                code_sha256={p:sha256((ROOT/p).read_bytes()).hexdigest() for p in
                             ('coupled_flyback.py','cross_regulation.py','winding_coupling.py')},
                baseline_k=BASE_K, Vref2=h['target'][1], light_R2_ohm=r2, Ts_s=h['period'],
                variants=sorted(variants, key=lambda v:v['k12']))


if __name__ == '__main__':
    evidence = collect()
    OUTPUT.write_text(json.dumps(evidence, ensure_ascii=False, allow_nan=False, separators=(',', ':'))+'\n',
                      encoding='utf-8')
