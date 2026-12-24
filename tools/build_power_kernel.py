"""Build the optional C++20 backend for this machine without changing PATH."""
from pathlib import Path
import os
import shutil
import sys
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def build():
    windows = sys.platform == 'win32'
    suffix = '.dll' if windows else '.dylib' if sys.platform == 'darwin' else '.so'
    dst = ROOT / 'artifacts' / 'power-kernel'
    dst.mkdir(parents=True, exist_ok=True)
    source = ROOT / 'native' / 'power_kernel.cpp'
    zig = ROOT / 'artifacts' / 'cxx-toolchain' / 'ziglang' / ('zig.exe' if windows else 'zig')
    env = os.environ.copy()
    compiler = env.get('CXX')
    if not compiler and zig.is_file():
        cmd = [str(zig), 'c++', '-nostdlib++']
        env['ZIG_GLOBAL_CACHE_DIR'] = str(dst / 'zig-cache')
        env['ZIG_LOCAL_CACHE_DIR'] = str(dst / 'local-cache')
    else:
        compiler = compiler or shutil.which('cl' if windows else 'c++') or shutil.which('g++')
        if not compiler:
            raise SystemExit('未找到 C++ 编译器。请按 docs/POWER_KERNEL.md 配置开发工具。')
        cmd = [compiler]
    with tempfile.TemporaryDirectory(dir=dst) as stage:
        out = Path(stage) / ('power_kernel' + suffix)
        if Path(cmd[0]).stem.lower() == 'cl':
            cmd += ['/std:c++20','/O2','/LD','/MT','/fp:strict',str(source),'/Fe:'+str(out)]
        else:
            cmd += ['-std=c++20','-O3','-fno-fast-math','-ffp-contract=off',
                    '-fno-exceptions','-fno-rtti','-shared']
            if not windows:
                cmd.append('-fPIC')
            cmd += [str(source),'-o',str(out)]
        subprocess.run(cmd, cwd=stage, env=env, check=True)
        subprocess.run([sys.executable, '-c',
                        'import ctypes,sys; lib=ctypes.CDLL(sys.argv[1]); '
                        'assert lib.power_kernel_abi()==12; lib.device_lookup; lib.flyback_phase; lib.schur_response; '
                        'lib.transfer_response; lib.load_step_block; lib.flyback_end; '
                        'lib.step_extrema; lib.flyback_constraints; '
                        'lib.flyback_settle; lib.flyback_bracket; lib.forward_advance; lib.flyback_trial_current; '
                        'lib.llc_rhs; lib.llc_half; lib.llc_dense',
                        str(out)], check=True)
        target = dst/out.name
        if not target.exists() or target.read_bytes()!=out.read_bytes():
            os.replace(out, target)
        elif target.stat().st_mtime_ns < source.stat().st_mtime_ns:
            target.touch()
        print('C++20:', target)


if __name__ == '__main__':
    build()
