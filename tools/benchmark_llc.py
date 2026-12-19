"""Compare endpoint snapshots, PI retuning and full sweeps with a saved baseline."""
import argparse
import gzip
import json
from pathlib import Path
import statistics
import sys
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()

import control
import llc_model
import power_kernel
from design_engine.service import calculate
from loop_tuning import analyze_loop, _sweep_cache
from benchmark_power_kernel import compare


def cold(spec):
    for cache in (llc_model._period_cache, llc_model._plant_cache, _sweep_cache):
        cache.clear()
    start = perf_counter()
    run = calculate(spec, analysis='endpoints', include_loop=True, include_cross_regulation=False)
    seconds = perf_counter()-start
    for case in run.runtime_bundle()['cases']:
        if case['error'] or case['loop_error']:
            raise ValueError((case['id'], case['error'], case['loop_error']))
    return run, seconds


def paired(name, repeat):
    """Compare the same DLL with only the new propagation path toggled."""
    spec = json.loads((ROOT/'examples'/f'300W_LLC_{name}.json').read_bytes())
    times = {False: [], True: []}
    results = {}
    for i in range(repeat+1):
        for enabled in ((False, True) if i%2 == 0 else (True, False)):
            with patch.object(llc_model, '_NATIVE_PROPAGATION', enabled):
                run, dt = cold(spec)
                if i:
                    times[enabled].append(dt)
                if i == repeat:
                    results[enabled] = run.to_dict()['cases']
    for a, b in zip(results[False], results[True], strict=True):
        checks = lambda case: [(c['id'], c['state'], c['pass_']) for c in case['checks']]
        if checks(a) != checks(b):
            raise ValueError((name, a['id'], 'check states changed'))
        def metrics(case):
            op, loop = case['result']['op']['llc'], case['result']['loop']
            return [op['frequency_Hz'],op['output_voltage_V'],op['ir_peak_A'],loop['fc'],loop['min_pm']]
        print(name, a['id'], 'abs delta fs, Vo, Ipk, fc, PM',
              [abs(x-y) for x,y in zip(metrics(a),metrics(b))], flush=True)
    old, new = (statistics.median(samples) for samples in times.values())
    print(name, times, 'median ms', round(1000*old, 2), round(1000*new, 2),
          'speedup', round(old/new, 2), flush=True)


def measure(name, repeat, folder, save):
    spec = json.loads((ROOT/'examples'/f'300W_LLC_{name}.json').read_text(encoding='utf-8-sig'))
    timings = []
    for _ in range(repeat):
        run, seconds = cold(spec)
        cases = run.runtime_bundle()['cases']
        first = cases[0]
        p, op = first['p'], first['result']['op']
        t0 = perf_counter()
        gains = llc_model.controller_gains(dict(p, llc_kp=0., llc_ki=0.), op['llc'])
        t1 = perf_counter()
        scan = analyze_loop(p, first['models'], op)
        t2 = perf_counter()
        timings.append((seconds, t1-t0, t2-t1))
    print(name, power_kernel.BACKEND, 'endpoints / auto PI / scan (ms)',
          [round(statistics.median(col)*1000, 2) for col in zip(*timings)], flush=True)
    record = json.dumps([run.to_dict()['cases'], gains], ensure_ascii=False, allow_nan=False)
    path = folder / (name+'.json.gz')
    if save:
        with gzip.open(path, 'wt', encoding='utf-8') as stream:
            stream.write(record)
        return True
    errors = []
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        count = compare(json.load(stream), json.loads(record), name, errors)
    print(count, 'numeric fields, mismatches:', len(errors), errors[:3], flush=True)
    return not errors


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--save', action='store_true', help='write the reference snapshots')
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--paired', action='store_true', help='alternate native RHS and full half-cycle')
    parser.add_argument('--refined', action='store_true', help='use SciPy at rtol=1e-11, atol=5e-13')
    parser.add_argument('--folder', type=Path, default=ROOT/'artifacts/power-kernel/llc')
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error('repeat must be positive')
    if args.paired:
        if not power_kernel.ENABLED or args.save or args.refined:
            parser.error('--paired requires C++ and no other benchmark mode')
        for name in ('HALF_HHC', 'FULL_VCO', 'HALF_SPLIT'):
            paired(name, args.repeat)
        sys.exit(0)
    if args.refined:
        if power_kernel.ENABLED:
            parser.error('Set POWER_DESIGN_KERNEL=python for a refined independent reference')
        reference_ivp = llc_model.solve_ivp
        def refined_ivp(*a, **kw):
            return reference_ivp(*a, **dict(kw, rtol=1e-11, atol=5e-13))
        llc_model.solve_ivp = refined_ivp
    args.folder.mkdir(exist_ok=True, parents=True)
    ok = [measure(case, args.repeat, args.folder, args.save)
          for case in ('HALF_HHC', 'FULL_VCO', 'HALF_SPLIT')]
    sys.exit(0 if all(ok) else 1)
