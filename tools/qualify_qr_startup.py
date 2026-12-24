"""Rebuild the dedicated QR cold-start deck and verify two complete LTspice records.

Run from the project root. Supply --solver to create new runs or --collect to
verify a finished run. No inputs or waveforms from a personal project enter
the public resource. --check compares the saved per-deck SHA without LTspice.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runtime_resources import configure_numeric_threads
configure_numeric_threads()

from app_resources import resource_path
from design_engine.service import prepare_endpoint_bundle
from design_engine.specification import load_spec
from engineering_acceptance import input_fingerprint
from example_catalog import (PUBLIC_QR, PERSONAL_QR, example_path,
                             example_device_defaults, example_feedback_defaults)
from power_stage import DEFAULT_PARAMS
from qr_bias import observe, with_startup_window
from qr_example_evidence import PUBLIC, PERSONAL, SCHEMA, _valid, verified_input
from qr_spice_export import project_files
from spice_runtime import TransientRaw
from tolerance_defaults import example_tolerance_defaults


def menu_spec(name):
    data = json.loads(example_path(name).read_text(encoding='utf-8-sig'))
    p = dict(DEFAULT_PARAMS, **example_device_defaults(name, data))
    return load_spec(example_tolerance_defaults(example_feedback_defaults(p)))


def deck(p, bundle, voltage):
    q = copy.deepcopy(p)
    q['_qr_vcc_observation_V'] = voltage
    settings = with_startup_window(q, q['spice_config'], voltage=voltage)
    q['spice_config'] = dict(settings, short_test=0., load_after=1.)
    files = project_files(q, bundle=bundle)
    meta = json.loads(files['manifest.json'])
    end = settings['step_ms'] * 1e-3
    lines = files['design_params.inc'].decode('ascii').splitlines()
    params = [line for line in lines if not line.startswith(('.step ', '.param VIN='))]
    params.append(f'.param VIN={voltage:.12g}')
    files['design_params.inc'] = ('\n'.join(params)+'\n').encode()
    # Preserve the full pre-step window, UIC, hardware and original maximum step.
    lines = files['analysis.inc'].decode('ascii').splitlines()
    analysis = [line.replace('threads=2','threads=1').replace('{TSTOP}',str(end))
                for line in lines if line.startswith(('.tran ', '.options '))]
    analysis.append('.save V(vcc) V(gate) V(sense) V(xu_ctrl:uv) I(V_VCC_RECT) I(R_VCC_START) I(xu_ctrl:bvccclamp)')
    files['analysis.inc'] = ('\n'.join(analysis)+'\n').encode()
    return {k:v for k,v in files.items() if k.lower().endswith(('.cir','.inc','.lib'))}, meta, end


def digest(files):
    hashes = {k:hashlib.sha256(v).hexdigest() for k,v in files.items()}
    return hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()


def collect(directory, files, meta, end):
    for name, blob in files.items():
        if (directory/name).read_bytes() != blob:
            raise ValueError(f'{directory.name} 的 {name} 与当前导出网表不同')
    log = (directory/'Flyback.log').read_text(encoding='utf8',errors='replace')
    if not log.startswith('LTspice ') or 'Total elapsed time:' not in log:
        raise ValueError(f'{directory.name} 未完成')
    path = directory/'Flyback.raw'
    if path.stat().st_mtime < max((directory/k).stat().st_mtime for k in files):
        raise ValueError('波形早于本次网表')
    raw = TransientRaw(path)
    observed = observe(raw,end,meta['resolved_controller'],meta['qr']['vcc_supply'])
    observed.pop('waveform', None)
    if not observed.get('complete') or abs(observed['end_s']-end) > 1e-7:
        raise ValueError(f'{directory.name} 缺少完整冷启动记录')
    return log.splitlines()[0].split(' for ')[0], observed


def verify_profiles(name):
    """Register only exact netlist matches. Never edit a solver observation."""
    from example_models import MODES, select
    dest = resource_path(PERSONAL if name == PERSONAL_QR else PUBLIC)
    saved = json.loads(dest.read_text('utf8'))
    if saved['schema'] != SCHEMA:
        raise ValueError('启动记录版本不匹配')
    original = menu_spec(name)
    matches = {}
    for mode in MODES:
        p = load_spec(select(original, mode))
        bundle = prepare_endpoint_bundle(p, include_loop=True, include_cross_regulation=True,
                                         include_efficiency=False)
        hashes = {}
        for case in bundle['cases']:
            case_id = case['id']
            record = saved['cases'][case_id]
            files, _, end = deck(p, bundle, case['voltage'])
            sha = digest(files)
            if (not _valid(record, case['voltage']) or abs(end-record['bias']['end_s']) > 1e-7
                    or sha != record['netlist_sha256']):
                raise ValueError(f'{name} {mode} {case_id} 启动网表或观测窗口不同')
            hashes[case_id] = sha
        if set(hashes) != {'Vinmin', 'Vinmax'}:
            raise ValueError('须同时核对两个输入端点')
        matches[input_fingerprint(p, electrical_only=True)] = hashes
        print(name, mode, 'both startup netlists identical')
    saved['identical_decks'] = matches
    tmp = dest.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(saved, indent=2, ensure_ascii=False, allow_nan=False)+'\n', 'utf8')
    tmp.replace(dest)


def verify(name, args):
    local = name == PERSONAL_QR
    dest = resource_path(PERSONAL if local else PUBLIC)
    p = menu_spec(name)
    bundle = prepare_endpoint_bundle(p,include_loop=True,include_cross_regulation=True,include_efficiency=False)
    record = dict(schema=SCHEMA, electrical_fingerprint=input_fingerprint(p,electrical_only=True), cases={})
    if args.check:
        saved = json.loads(dest.read_text('utf8'))
        if saved['schema'] != SCHEMA or not verified_input(saved, record['electrical_fingerprint']):
            raise ValueError(name + ' 电气指纹已变')
    if {c['id'] for c in bundle['cases']} != {'Vinmin','Vinmax'}:
        raise ValueError(name+' 必须包含两个输入端点')
    for c in bundle['cases']:
        cid, v = c['id'], c['voltage']
        files, meta, end = deck(p,bundle,v)
        sha = digest(files)
        if args.check:
            case = saved['cases'][cid]
            if case['netlist_sha256'] != sha or not _valid(case,v):
                raise ValueError(f'{name} {cid} 网表或启动证据已变')
        else:
            directory = args.directory / (('local_' if local else 'reference_')+cid)
            if args.solver:
                directory.mkdir(parents=True,exist_ok=False)
                for key, blob in files.items():
                    (directory/key).write_bytes(blob)
                subprocess.run([str(args.solver.resolve()),'-b',str((directory/'Flyback.cir').resolve())],
                               cwd=directory,timeout=1800,check=True,
                               creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            solver, observation = collect(directory,files,meta,end)
            if record.setdefault('solver',solver) != solver:
                raise ValueError('两端求解器版本不同')
            case = dict(voltage=v, netlist_sha256=sha, bias=observation)
            if not _valid(case,v):
                raise ValueError('启动观察量不完整')
            record['cases'][cid] = case
        bias = case['bias']
        print(name,cid,'VCC min',bias['vcc_min_running']['value'],'maintained',bias['maintained'],
              'clamp A',bias['clamp_peak']['value'])
    if not args.check:
        dest.parent.mkdir(parents=True,exist_ok=True)
        tmp = dest.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(record,indent=2,ensure_ascii=False,allow_nan=False)+'\n','utf8')
        tmp.replace(dest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument('--solver',type=Path)
    commands.add_argument('--collect',action='store_true')
    commands.add_argument('--check',action='store_true')
    commands.add_argument('--verify-profiles',action='store_true')
    parser.add_argument('--directory',type=Path)
    parser.add_argument('--personal',action='store_true')
    args = parser.parse_args()
    if args.verify_profiles:
        verify_profiles(PERSONAL_QR if args.personal else PUBLIC_QR)
        sys.exit()
    if not args.check and not args.directory:
        parser.error('--directory is required when running or collecting')
    verify(PERSONAL_QR if args.personal else PUBLIC_QR,args)
