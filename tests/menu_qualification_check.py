"""Check every advertised switch-mode example against the actual engineering sheet.

Run with no arguments for the full catalog. --json saves the underlying rows
for inspection. Public and locally installed QR variants are independent.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.qualify_qr_startup import menu_spec
from design_engine.service import prepare_endpoint_bundle
from engineering_acceptance import report_snapshot
from example_catalog import EXAMPLES, available_examples


def check_example(name, label):
    spec = menu_spec(name)
    bundle = prepare_endpoint_bundle(spec, include_loop=True, include_cross_regulation=True,
                                     include_efficiency=False)
    snap = report_snapshot(spec,bundle)
    if not snap['calculation_matched'] or not snap['rows']:
        raise AssertionError(name+' 缺少一致的验收快照')
    endpoints = []
    for case in bundle['cases']:
        if case.get('error') or case.get('loop_error') or not case.get('result'):
            raise AssertionError((name,case['id'],case.get('error'),case.get('loop_error')))
        result = case['result']
        cross = result.get('cross_regulation') or {}
        corners = cross.get('cases') or []
        if corners and (not cross.get('complete') or any(c.get('error') for c in corners)):
            raise AssertionError(name+' 交叉调整率有未收敛工况')
        if spec['topology']=='ACF-FORWARD' and len(corners)!=8:
            raise AssertionError(name+' 每端应覆盖 8 个组合')
        endpoints.append(dict(id=case['id'],voltage=case['voltage'],eta=result['eta'],
                              corners=len(corners)))
    if {e['id'] for e in endpoints} != {'Vinmin','Vinmax'}:
        raise AssertionError(name+' 缺少端点')
    rows = []
    for r in snap['rows']:
        if r['id'] in {'eta','efficiency','efficiency_preset_gap'}:
            raise AssertionError('效率只作参考')
        cells = [{k:c[k] for k in ('V_in','calculation','simulation','comparison','limit','status',
                                   'pending_reason','margin')} for c in r['cases'].values()]
        rows.append(dict(id=r['id'],title=r['name'],unit=r['unit'],group=r['group'],cells=cells))
    failed = [r['id'] for r in rows if any(c['status']!='pass' for c in r['cells'])]
    if failed or snap['summary']['state']!='pass':
        raise AssertionError((name,failed,snap['summary']))
    print(name,len(rows),'项 × 2 端通过',flush=True)
    return dict(filename=name, label=label, endpoints=endpoints, rows=rows,
                startup_reference=snap['startup_reference_matched'])


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json',type=Path)
    parser.add_argument('--group', choices=('all','qr','other'),default='all')
    args=parser.parse_args()
    results=[]
    for name,label in {**EXAMPLES,**available_examples()}.items():
        if args.group!='all' and ('_QR_' in name)!=(args.group=='qr'):
            continue
        results.append(check_example(name,label))
    if not results:
        raise AssertionError('没有示例')
    if args.json:
        args.json.parent.mkdir(parents=True,exist_ok=True)
        args.json.write_text(json.dumps(results,ensure_ascii=False,allow_nan=False,indent=2),'utf-8')
