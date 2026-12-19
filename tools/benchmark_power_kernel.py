"""Local A/B wall times and electrical equivalence; no external simulators."""
import argparse
import json
import math
from pathlib import Path
import statistics
import sys
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from runtime_resources import configure_numeric_threads
configure_numeric_threads()
import numpy as np
import acf_periodic
import coupled_flyback
import qr_coupled
import power_kernel
import psr_loop
from design_engine.service import calculate


EXAMPLES = dict(ccm='40W_CCM_3OUT_FLYBACK', coupled='3_OUTPUT_COUPLED_FLYBACK',
                acf='33W_3OUT_ACF_MP6005_COMPACT', qr='90W_QR_L6565_252_442V_REFERENCE',
                psr='MP6005_PSR_FLYBACK')


def clear():
    for fn in (acf_periodic._cached_point,coupled_flyback._periodic_solution,
               qr_coupled._solution,psr_loop._sampled_kernel):
        fn.cache_clear()


def compare(a,b,path,errors):
    if isinstance(a,dict) and isinstance(b,dict) and a.keys()==b.keys():
        return sum(compare(v,b[k],path+'.'+k,errors) for k,v in a.items())
    if isinstance(a,list) and isinstance(b,list) and len(a)==len(b):
        if a and type(a[0]) in (int,float) and all(type(x) in (int,float) for x in a+b):
            x,y=np.asarray(a),np.asarray(b)
            if not np.allclose(x,y,rtol=2e-8,atol=2e-10):
                errors.append((path,'max abs',float(np.max(abs(x-y)))))
            return len(a)
        return sum(compare(x,y,f'{path}[{i}]',errors) for i,(x,y) in enumerate(zip(a,b)))
    if type(a) in (int,float) and type(b) in (int,float):
        if a!=b and (not math.isfinite(a) or not math.isfinite(b) or abs(a-b)>2e-10+2e-8*abs(a)):
            errors.append((path,a,b))
        return 1
    if a!=b or type(a)!=type(b):
        errors.append((path,str(a)[:70],str(b)[:70]))
    return 0


def benchmark(name,repeat,analysis):
    spec=json.loads((ROOT/'examples'/(EXAMPLES[name]+'.json')).read_text(encoding='utf-8-sig'))
    records={}
    times={'python':[], 'cpp':[]}
    for iteration in range(repeat+1):
        for mode in (('python','cpp') if iteration%2==0 else ('cpp','python')):
            # This single-threaded benchmark is the only place that changes
            # backend in-process. A new numerical cache precedes every call.
            clear()
            with patch.object(power_kernel,'ENABLED',mode=='cpp'):
                start=perf_counter()
                run=calculate(spec,analysis=analysis,include_loop=True,include_cross_regulation=False)
                seconds=perf_counter()-start
                for case in run.runtime_bundle()['cases']:
                    if case['error'] or case['loop_error']:
                        raise ValueError((name,mode,case['error'],case['loop_error']))
                if iteration:
                    times[mode].append(seconds)
                if iteration==repeat:
                    records[mode]=run.to_dict()['cases']
    errors=[]
    count=compare(records['python'],records['cpp'],'cases',errors)
    for mode in times:
        print(name,mode,round(1000*statistics.median(times[mode]),2),'ms',flush=True)
    print(count,'numeric fields, mismatches:',len(errors),errors[:3],flush=True)
    return dict(analysis=analysis,seconds=times,compared=count,mismatches=len(errors),examples=errors[:25])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeat',type=int,default=3)
    parser.add_argument('--analysis',choices=['selected','endpoints'],default='endpoints')
    parser.add_argument('--cases',nargs='+',choices=EXAMPLES,default=list(EXAMPLES))
    parser.add_argument('--output',type=Path,default=ROOT/'artifacts/power-kernel/comparison.json')
    args=parser.parse_args()
    if not power_kernel.ENABLED or args.repeat<1:
        parser.error('Build C++ backend first, enable it and set repeat >= 1')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    results={}
    for name in args.cases:
        results[name]=benchmark(name,args.repeat,args.analysis)
        args.output.write_text(json.dumps(results,indent=2,ensure_ascii=False),encoding='utf-8')
    sys.exit(int(any(r['mismatches'] for r in results.values())))
