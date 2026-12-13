"""Inventory or locally revalidate installed examples against the manufacturer library."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from example_catalog import available_examples
from tools.qualify_qr_startup import menu_spec
import vendor_library as bank


def inventory(spec):
    matches = bank.positions(spec)
    proof = bank.proof(spec,matches=matches)
    reviews = bank.voltage_reviews(spec,proof)
    slots = {ref:dict(model=m['model'], status=m['status'], qualified=bool(m['ready'] and proof),
                      review=reviews.get(ref,'')) for ref,m in matches.items()}
    return dict(positions=slots, reviewed=sum(x['qualified'] for x in slots.values()),
                fingerprint=proof.get('fingerprint'), binding=proof.get('binding'),
                cases=[{'V':c['voltage'],'deck':c['deck'],'scope':c['scope']} for c in proof.get('cases',[])])


def main():
    parser = argparse.ArgumentParser(description='清点本机原厂模型与各示例的两端验证记录。默认只读。')
    parser.add_argument('--run',type=Path,help='启动本机 LTspice 并将每次的网表与 RAW 存在指定目录')
    parser.add_argument('--example',action='append',choices=tuple(available_examples()),help='指定示例文件名，可重复')
    parser.add_argument('--json',type=Path,help='另存清单')
    args = parser.parse_args()
    results = {}
    failed = False
    for name in args.example or available_examples():
        spec = menu_spec(name)
        note = {}
        if args.run and bank.selected_models(bank.positions(spec)):
            try:
                from vendor_validation import validate
                target = validate(spec,args.run/Path(name).stem,progress=lambda s:print(s,flush=True))
                note['run'] = str(target)
            except Exception as exc:
                failed = True
                note['error'] = str(exc)
                print(name, '本次未完成，清单仅表示已存记录。', exc, file=sys.stderr)
        row = results[name] = dict(inventory(spec), **note)
        print(name, f"已存 L4 {row['reviewed']}/{len(row['positions'])}",flush=True)
    if args.json:
        args.json.parent.mkdir(exist_ok=True,parents=True)
        args.json.write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    return int(failed)


if __name__=='__main__':
    sys.exit(main())
