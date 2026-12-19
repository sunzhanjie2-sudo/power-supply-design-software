"""Compare direct and native loop analysis at identical, pre-built work points."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()

import numpy as np
from design_engine.service import calculate
import loop_tuning
from plants import build_loop_models
import power_kernel


EXAMPLES = dict(acf='33W_3OUT_ACF_MP6005_COMPACT', cot='96W_BUCK_COT_4PH',
                ccm='40W_CCM_3OUT_FLYBACK', coupled='3_OUTPUT_COUPLED_FLYBACK',
                psr='MP6005_PSR_FLYBACK', llc='300W_LLC_HALF_HHC',
                qr='90W_QR_L6565_252_442V_REFERENCE', buck='24W_BUCK_VM_TPS40200')


@contextmanager
def direct_scan():
    # This single-threaded benchmark isolates frequency evaluation. The
    # operating points, controllers, and step response use the same backend.
    original = loop_tuning._frequency_values
    def direct(model, points):
        enabled = power_kernel.ENABLED
        try:
            power_kernel.ENABLED = False
            return original(model, points)
        finally:
            power_kernel.ENABLED = enabled
    with patch.object(loop_tuning, '_frequency_values', direct):
        yield


def verify(reference, actual):
    np.testing.assert_array_equal(reference['f'], actual['f'])
    for key in ('closed_loop_stable', 'gm_infinite', 'gm_scan_limited'):
        if reference.get(key) != actual.get(key):
            raise AssertionError(key)
    a, b = reference['all_crosses'], actual['all_crosses']
    if [x['direction'] for x in a] != [x['direction'] for x in b]:
        raise AssertionError('0 dB crossings changed')
    for key in ('pm','min_pm','fc','gm_db'):
        left, right = reference[key], actual[key]
        if left is None or right is None:
            if left is not right:
                raise AssertionError(key)
        else:
            np.testing.assert_allclose(left,right,rtol=1e-8,atol=1e-7)
    if (reference['min_pm'] is not None and
            (reference['min_pm']>45) != (actual['min_pm']>45)):
        raise AssertionError('PM acceptance changed')
    for key in ('reference','load','dc_load'):
        left = reference.get('multi_output',{}).get(key)
        right = actual.get('multi_output',{}).get(key)
        if left is None or right is None:
            if left is not right:
                raise AssertionError(key)
        else:
            np.testing.assert_allclose(left,right,rtol=1e-8,atol=1e-9)
    np.testing.assert_allclose(actual['gains'],reference['gains'],rtol=2e-8,atol=2e-10)
    np.testing.assert_allclose(actual['phases'],reference['phases'],rtol=0,atol=1e-5)
    for key in ('time_s','rise_voltage_V','fall_voltage_V'):
        np.testing.assert_array_equal(reference['load_step'].get(key),actual['load_step'].get(key))
    return dict(crossings=len(a), points=len(actual['f']),
                max_fc_error_Hz=max((abs(i['fc']-j['fc']) for i,j in zip(a,b)),default=0.),
                max_pm_error_deg=max((abs(i['pm']-j['pm']) for i,j in zip(a,b)),default=0.))


def benchmark(name, repeat):
    spec=json.loads((ROOT/'examples'/(EXAMPLES[name]+'.json')).read_bytes())
    run=calculate(spec,analysis='endpoints',include_loop=False,include_cross_regulation=False)
    cases=[]
    for case in run.runtime_bundle()['cases']:
        if case['error']:
            raise ValueError(case['error'])
        p,op=case['p'],case['result']['op']
        models,_=build_loop_models(p,op)
        cases.append((p,models,op))
    times={'direct':[], 'native':[]}
    results={}
    def measure():
        loop_tuning._sweep_cache.clear()
        start=perf_counter()
        rows=[loop_tuning.analyze_loop(*case) for case in cases]
        return perf_counter()-start,rows
    for i in range(repeat+1):
        for mode in (('direct','native') if i%2 else ('native','direct')):
            if mode=='direct':
                with direct_scan():
                    seconds, rows = measure()
            else:
                seconds, rows = measure()
            if i:
                times[mode].append(seconds)
            results[mode]=rows
    comparisons=[verify(a,b) for a,b in zip(results['direct'],results['native'],strict=True)]
    direct,native=(1000*median(times[k]) for k in ('direct','native'))
    print(f'{name:8} {len(cases)} endpoints  {direct:8.3f} -> {native:8.3f} ms  '
          f'{direct/native:5.2f}x  max PM delta {max(c["max_pm_error_deg"] for c in comparisons):.3g} deg',
          flush=True)
    return dict(seconds=times, endpoints=comparisons)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',nargs='+',choices=EXAMPLES,default=list(EXAMPLES))
    parser.add_argument('--repeat',type=int,default=5)
    parser.add_argument('--output',type=Path,default=ROOT/'artifacts/power-kernel/loop.json')
    args=parser.parse_args()
    if args.repeat < 1 or not power_kernel.ENABLED:
        parser.error('Build and enable the native kernel and set a positive repeat count')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    rows={}
    for name in args.cases:
        rows[name]=benchmark(name,args.repeat)
        args.output.write_text(json.dumps(rows,indent=2,allow_nan=False),encoding='utf-8')
