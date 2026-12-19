"""Time a full load sweep and a reproducible boundary/MC continuation."""
from pathlib import Path
import argparse
import json
import logging
import re
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from runtime_resources import configure_numeric_threads
    configure_numeric_threads()
    from design_engine.specification import load_spec
    from cross_regulation import scan_cross_regulation
    from tolerance_analysis import available_variables, analyze, resume_monte_carlo
    import power_kernel

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--label', default='current')
    parser.add_argument('--samples', type=int, default=64)
    parser.add_argument('--compare', help='Compare full results against an earlier label')
    parser.add_argument('--cases', nargs='+', default=['cross','mc'],
                        choices=['cross','mc','acf','legacy','qr-defaults'])
    args = parser.parse_args()
    for label in (args.label, args.compare):
        if label is not None and not re.fullmatch(r'[A-Za-z0-9_-]+', label):
            parser.error('Use short identifiers for benchmark files')
    if args.label == args.compare or args.samples < 1:
        parser.error('Use distinct labels and a positive sample count')
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger('batch_execution').setLevel(logging.INFO)
    folder = ROOT/'artifacts/power-kernel/batch'
    folder.mkdir(parents=True, exist_ok=True)
    examples = dict(cross='3_OUTPUT_CROSS_REGULATION', acf='33W_3OUT_ACF_MP6005_COMPACT',
                    mc='90W_QR_L6565_252_442V_REFERENCE', legacy='90W_QR_L6565_252_442V_REFERENCE')
    examples['qr-defaults'] = examples['mc']
    for name in args.cases:
        boundary_time = None
        spec = json.loads((ROOT/'examples'/(examples[name]+'.json')).read_text(encoding='utf-8-sig'))
        p = load_spec(spec)
        if name in ('cross','acf'):
            t = perf_counter()
            result = scan_cross_regulation(p, include_flyback_stress=True)
            count = result['total_cases']
            assert result['complete'], result.get('error')
        else:
            path = 'outputs.0.output_capacitors.0.C'
            nominal = next(v['nominal'] for v in available_variables(p) if v['path']==path)
            variables = [dict(path=path,low=.9*nominal,high=1.1*nominal,
                              distribution='normal',sigma=nominal/30)]
            if name in ('mc', 'qr-defaults'):
                options = {}
                if name == 'qr-defaults':
                    from tolerance_defaults import default_variables
                    variables = default_variables(p)
                    options['boundary_strategy'] = 'theory_guided'
                # A deliberately tight test limit triggers the sampling branch.
                t = perf_counter()
                boundary, plan = analyze(p,variables,load_fracs=(1.,),staged=True,retain_plan=True,
                                         external_limits={'outputs':{'1':{'ripple_pp':.001}}}, **options)
                boundary_time = perf_counter()-t
                print(name, len(variables), 'variables,', boundary['evaluations'],
                      'boundary evaluations', round(boundary_time,3),'s',flush=True)
                t = perf_counter()
                result = resume_monte_carlo(p,boundary,plan,samples=args.samples,seed=2026)
                count = result['monte_carlo']['evaluations']
            else:
                t = perf_counter()
                result = analyze(p,variables,samples=args.samples,seed=2026,load_fracs=(1.,))
                count = result['evaluations']
            assert result['samples'] == args.samples
        elapsed = perf_counter()-t
        print(name, power_kernel.BACKEND, count, 'evaluations',round(elapsed,3),'s',flush=True)
        data = dict(elapsed=elapsed, count=count, result=result)
        if boundary_time is not None:
            data['boundary_seconds'] = boundary_time
        serialized = json.dumps(data,ensure_ascii=False,allow_nan=False)
        (folder/(args.label+'-'+name+'.json')).write_text(serialized,encoding='utf-8')
        if args.compare:
            before = json.loads((folder/(args.compare+'-'+name+'.json')).read_text(encoding='utf-8'))
            if before['result'] != json.loads(serialized)['result']:
                raise ValueError(name+' results differ')
            print('Complete results match', args.compare, flush=True)


if __name__ == '__main__':
    main()
