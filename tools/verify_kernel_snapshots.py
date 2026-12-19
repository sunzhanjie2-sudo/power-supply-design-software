"""Write or compare complete dual-endpoint snapshots, without numerical tolerances."""
import argparse
import gzip
import json
from pathlib import Path
import struct
import sys

from benchmark_power_kernel import EXAMPLES, ROOT, calculate, clear, power_kernel


def compare_exact(a, b, path, errors):
    """Count numerical leaves, detect changed fields, types and signed zero."""
    if type(a) is type(b):
        if isinstance(a, dict) and a.keys() == b.keys():
            return sum(compare_exact(v, b[k], f'{path}.{k}', errors) for k, v in a.items())
        if isinstance(a, list) and len(a) == len(b):
            return sum(compare_exact(x, y, f'{path}[{i}]', errors)
                       for i, (x, y) in enumerate(zip(a, b)))
        if type(a) in (float, int):
            if a == b and (a != 0 or struct.pack('d', a) == struct.pack('d', b)):
                return 1
        elif a == b:
            return 0
    if len(errors) < 5:
        print('difference', path, *(type(x).__name__ if isinstance(x, (list, dict))
                                    else repr(x)[:80] for x in (a, b)), flush=True)
    errors.append(None)
    return int(type(a) in (int, float))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--save', action='store_true', help='create new reference files')
    mode.add_argument('--other', type=Path, help='compare previously stored .json.gz files')
    parser.add_argument('--cases', nargs='+', choices=EXAMPLES, default=list(EXAMPLES))
    args = parser.parse_args()
    if args.save:
        args.reference.mkdir(parents=True, exist_ok=True)
    if args.other:
        paths = sorted(args.reference.glob('*.json.gz'))
        if not paths or {p.name for p in paths} != {p.name for p in args.other.glob('*.json.gz')}:
            parser.error('missing or different snapshot file sets')
    else:
        paths = [args.reference / (name+'.json.gz') for name in args.cases]
        print('backend', power_kernel.BACKEND)
    errors = []
    total = 0
    for path in paths:
        if args.other:
            with gzip.open(args.other/path.name, 'rt', encoding='utf-8') as f:
                actual = json.load(f)
        else:
            name = path.name.removesuffix('.json.gz')
            spec = json.loads((ROOT/'examples'/(EXAMPLES[name]+'.json')).read_bytes())
            clear()
            run = calculate(spec, analysis='endpoints', include_loop=True,
                            include_cross_regulation=False)
            for case in run.runtime_bundle()['cases']:
                if case['error'] or case['loop_error']:
                    raise ValueError((name, case['error'], case['loop_error']))
            record = json.dumps(run.to_dict()['cases'], allow_nan=False, ensure_ascii=False)
            if args.save:
                with gzip.open(path, 'xt', encoding='utf-8', compresslevel=1) as f:
                    f.write(record)
                continue
            actual = json.loads(record)
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            before = len(errors)
            count = compare_exact(json.load(f), actual, path.name, errors)
        print(path.name, count, 'numeric fields, differences', len(errors)-before, flush=True)
        total += count
    if not args.save:
        print('total', total, 'numeric fields, differences', len(errors))
    return int(bool(errors))


if __name__ == '__main__':
    sys.exit(main())
