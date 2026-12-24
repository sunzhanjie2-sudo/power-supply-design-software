"""Optional C++20 backend for short, bounded, double-precision calls.

POWER_DESIGN_KERNEL is read once per process so cache entries never change
backends during a run. Only library availability controls fallback. Never hide
a failed numerical solve by retrying with another backend.
"""
import ctypes as ct
import os
from pathlib import Path
import sys
from threading import local

import numpy as np


def _blas_address(name, arguments, result='void'):
    """Accept only the exact SciPy Cython BLAS interface (32-bit integers)."""
    from scipy.linalg import cython_blas
    types = {'i': 'int', 'c': 'char', 'd': '__pyx_t_5scipy_6linalg_11cython_blas_d'}
    signature = types.get(result, result) + ' (' + ', '.join(types[t] + ' *' for t in arguments) + ')'
    capsule = cython_blas.__pyx_capi__[name]
    pointer = ct.pythonapi['PyCapsule_GetPointer']
    pointer.argtypes = (ct.py_object, ct.c_char_p)
    pointer.restype = ct.c_void_p
    return pointer(capsule, signature.encode('ascii'))


def _load():
    mode = os.environ.get('POWER_DESIGN_KERNEL', 'auto').lower()
    if mode == 'python':
        return None, 'forced Python'
    if mode not in ('auto', 'cpp'):
        raise ValueError('POWER_DESIGN_KERNEL 应为 auto、cpp 或 python')
    suffix = '.dll' if sys.platform == 'win32' else '.dylib' if sys.platform == 'darwin' else '.so'
    base = Path(__file__).resolve().parent
    frozen = getattr(sys, 'frozen', False)
    folder = base if frozen else base / 'artifacts' / 'power-kernel'
    path = folder / ('power_kernel' + suffix)
    try:
        if not frozen and (base/'native'/'power_kernel.cpp').stat().st_mtime_ns > path.stat().st_mtime_ns:
            raise OSError('C++ 源文件已更新，需重新编译')
        lib = ct.CDLL(str(path))
        if lib.power_kernel_abi() != 12:
            raise OSError('C++ kernel ABI mismatch')
        i, d, ptr = ct.c_int, ct.c_double, ct.c_void_p
        lib.device_lookup.argtypes = [i, i] + [ptr]*5
        lib.schur_response.argtypes = [i,i,i,i] + [ptr]*7
        lib.transfer_response.argtypes = [i,i,i] + [ptr]*4
        lib.load_step_block.argtypes = [i,i,i,i] + [ptr]*9
        lib.step_extrema.argtypes = [i,i,i] + [ptr]*7
        lib.flyback_constraints.argtypes = [i,i,d] + [ptr]*14
        lib.flyback_phase.argtypes = [i,i,d,d,d,d] + [ptr]*10
        lib.flyback_end.argtypes = [i,d] + [ptr]*9
        lib.flyback_settle.argtypes = [i,i,i,d,d] + [ptr]*6
        lib.flyback_bracket.argtypes = [i,i,i,d,d] + [ptr]*11
        lib.flyback_trial_current.argtypes = [i,i,d] + [ptr]*8
        lib.flyback_trial_current.restype = d
        lib.forward_advance.argtypes = [i,i,i,ptr,d,d] + [ptr]*10
        lib.llc_rhs.argtypes = [i,i] + [ptr]*5
        lib.llc_half.argtypes = [i,ptr,ptr,ptr,ptr,d,i,d,ptr,ptr,ptr]
        lib.llc_dense.argtypes = [i,d,ptr,ptr,i,ptr,ptr]
        lib.ddot = _blas_address('ddot','ididi','d')
        lib.blas = (_blas_address('dgemv','ciiddididdi'),
                    _blas_address('dgemm','cciiiddididdi'))
        return lib, ''
    except (OSError, AttributeError, KeyError, ValueError, ImportError) as exc:
        if mode == 'cpp':
            raise RuntimeError(f'无法启用 C++ 内核。{exc}') from exc
        return None, str(exc)


_LIB, FALLBACK_REASON = _load()
ENABLED = _LIB is not None
BACKEND = 'cpp' if ENABLED else 'python'
_period_local = local()


def _read(a, shape):
    arr = np.ascontiguousarray(a, dtype=np.float64)
    if arr.shape != shape or not arr.flags.aligned:
        raise ValueError(f'原生内核输入布局异常。需要 {shape}，实际 {arr.shape}')
    return arr


def _address(a):
    return None if a is None else a.ctypes.data


def device_lookup(axes, values, points):
    """Batch lookups in an already validated, strictly ascending grid."""
    if not ENABLED:
        return None
    from calculation_scheduler import check_calculation_cancelled
    dims = len(axes)
    sizes = np.array([len(a) for a in axes], dtype=np.int32)
    grid = _read(np.concatenate(axes), (sum(map(len, axes)),))
    data = _read(values, tuple(map(len, axes)))
    points = _read(points, (len(points), dims))
    result = np.empty(len(points))
    for start in range(0, len(points), 65536):
        check_calculation_cancelled()
        query = points[start:start+65536]
        status = _LIB.device_lookup(dims, len(query), _address(sizes), _address(grid),
                                    _address(data), _address(query), _address(result[start:]))
        if status:
            raise ValueError('器件查表维度或工况超出有效范围')
    return result


def transfer_response(num, den, omega):
    """Evaluate long SISO scans in original polynomial order."""
    if not ENABLED or not (1 <= len(num) <= 65 and 1 <= len(den) <= 65):
        return None
    from calculation_scheduler import check_calculation_cancelled
    if any(x.dtype != np.float64 or x.ndim != 1 for x in (num, den, omega)):
        return None
    n, d, w = (_read(x, x.shape) for x in (num, den, omega))
    result = np.empty(len(w), dtype=np.complex128)
    for start in range(0, len(w), 8192):
        check_calculation_cancelled()
        block = w[start:start+8192]
        status = _LIB.transfer_response(len(n), len(d), len(block), _address(n), _address(d),
                                        _address(block), _address(result[start:]))
        if status == 1:
            return None
        if status:
            raise ValueError('传递函数扫频维度异常')
    return result


def schur_response(t, b, c, d, omega):
    """Solve independent jw systems in bounded blocks, preserving port order."""
    if not ENABLED:
        return None
    from calculation_scheduler import check_calculation_cancelled
    n, inputs = b.shape
    outputs, count = len(c), len(omega)
    if not (1 <= n <= 128 and 1 <= inputs <= 7 and 1 <= outputs <= 6 and count):
        return None
    arrays = (_read(t,(n,n)), _read(b,(n,inputs)), _read(c,(outputs,n)),
              _read(d,(outputs,inputs)))
    pairs = np.diag(arrays[0], -1) != 0
    if np.any(np.tril(arrays[0], -2)) or np.any(pairs[:-1] & pairs[1:]):
        raise ValueError('实 Schur 矩阵应仅含一阶和二阶对角块')
    w = _read(omega, (count,))
    args = tuple(map(_address, arrays))
    work = np.empty((n, 2, 256))
    batch = np.empty((outputs, inputs, 256), dtype=np.complex128)
    result = np.empty((outputs, inputs, count), dtype=np.complex128)
    for start in range(0, count, 256):
        check_calculation_cancelled()
        block = w[start:start+256]
        size = len(block)
        status = _LIB.schur_response(n, inputs, outputs, size, *args, _address(block),
                                     _address(work), _address(batch))
        if status == 1:
            return None  # near a pole or outside the scaled arithmetic range
        if status:
            raise ValueError('环路扫频矩阵维数异常')
        # The last native block is packed at its actual frequency count.
        result[:, :, start:start+size] = batch.reshape(-1)[:outputs*inputs*size].reshape(
            outputs, inputs, size)
    return result


def load_step_block(transition, c, dc, state):
    """Return a private final state and 256 samples or use the NumPy path."""
    if not ENABLED or any(x.dtype != np.float64 or x.ndim != 2
                          for x in (transition, c, dc, state)):
        return None
    n, inputs = state.shape
    outputs = c.shape[0]
    if not (1 <= n <= 64 and 1 <= inputs <= 6 and 1 <= outputs <= 6):
        return None
    final = state.copy(order='C')
    trace = np.empty((256, outputs, inputs))
    arrays = (_read(transition,(n,n)), _read(c,(outputs,n)), _read(dc,(outputs,inputs)),
              final, np.empty_like(final), trace)
    if _LIB.load_step_block(n, inputs, outputs, len(trace), *map(_address, arrays),
                            *_LIB.blas, _LIB.ddot):
        raise ValueError('负载阶跃状态矩阵维度异常')
    return final, trace


def step_extrema(response, dc, port_voltages, case_currents, rated_currents):
    """Reduce all rated load excitations without storing each voltage trace."""
    data = (response, dc, port_voltages, case_currents, rated_currents)
    if not ENABLED or any(not isinstance(x, np.ndarray) or x.dtype != np.float64 for x in data):
        return None
    if response.ndim != 3:
        return None
    samples, outputs, inputs = response.shape
    if not (1 <= samples <= 4096 and 1 <= outputs <= 6 and 1 <= inputs <= 6):
        return None
    result = np.empty((outputs, 3))
    arrays = (_read(response, response.shape), _read(dc, (outputs, inputs)),
              _read(port_voltages, (outputs,)), _read(case_currents, (inputs,)),
              _read(rated_currents, (inputs,)), result)
    if _LIB.step_extrema(samples, inputs, outputs, *map(_address, arrays), _LIB.blas[0]):
        raise ValueError('负载阶跃响应或端口维度异常')
    return result


def llc_interval(tank, rectifier, bridge, load_step):
    """Bind immutable electrical inputs once per integration interval."""
    n = len(tank.a)
    if not ENABLED or not 1 <= n <= 64:
        return None
    size = tank.size + 1
    params = np.concatenate((
        [tank.n, tank.l, tank.cr, tank.lm, tank.vblock, tank.vf2, tank.rrect2,
         tank.dv, tank.rect_c, tank.ceq, -tank.amplitude if bridge == 'low' else tank.amplitude,
         tank.tank_r + (tank.rsw if bridge == 'on' else 0.), rectifier, load_step,
         tank.n**2, bridge == 'slew'],
        _read(tank.a, (n, n)).ravel(), _read(tank.b, (n,)), _read(tank.cv, (n,))),
        dtype=np.float64)
    # data_as retains the owner for the entire lifetime of the callback.
    buf = params.ctypes.data_as(ct.c_void_p)
    rhs, gemv, ddot = _LIB.llc_rhs, _LIB.blas[0], _LIB.ddot

    def evaluate(_t, x):
        if x.shape != (size,):
            raise ValueError('LLC 状态维数与电容支路不匹配')
        # Radau probes strided Jacobian columns. Packing them would change
        # the dot-product reduction order and perturb the sampled plant.
        if x.dtype != np.float64 or not x.flags.c_contiguous or not x.flags.aligned:
            return tank.derivative(x, rectifier, bridge, load_step)
        y = np.empty(size)
        if rhs(n, size, buf, x.ctypes.data, y.ctypes.data, gemv, ddot):
            raise ValueError('LLC 谐振腔状态维数或换流电容异常')
        return y

    return evaluate


class FlybackStates:
    """Per-circuit, bounded storage. No borrowed pointers survive a call."""
    def __init__(self, circuit):
        n = circuit.count
        self.L = _read(circuit.L, (n,n))
        self.table = np.zeros((1 << n, 1+n*n))
        self.flows = None
        self.signatures = [tuple(i for i in range(n) if mask & (1 << i))
                           for mask in range(1 << n)]

    def settle(self, circuit, current, seed, on, resistance, applied):
        n = circuit.count
        mask = sum(1 << int(j) for j in seed)
        arrays = (self.table, self.L, _read(resistance,(n,)), _read(applied,(n,)),
                  _read(current,(n,)))
        args = (n, mask, on, circuit.current_tol, circuit.voltage_tol,
                *map(_address, arrays), _LIB.blas[0])
        while True:
            result = _LIB.flyback_settle(*args)
            if result == 128:
                return None
            if 0 <= result < len(self.signatures):
                return self.signatures[result]
            self.load_inverse(circuit,-result)

    def load_inverse(self, circuit, mask):
        if not 0 < mask < len(self.signatures) or self.table[mask, 0]:
            raise ValueError('换流导通状态索引错误')
        inv = circuit._inverse(self.signatures[mask])
        self.table[mask, 1:1+inv.size] = inv.ravel()
        self.table[mask, 0] = 1.


class _LoopHeader(ct.Structure):
    # Prefix of NumPy's versioned numpy_1.24_ufunc_call_info capsule.
    _fields_ = [('loop',ct.c_void_p), ('context',ct.c_void_p), ('aux',ct.c_void_p),
                ('requires_pyapi',ct.c_ubyte)]


def _period_math():
    """Pin thread-local ufunc descriptors and SciPy's Cython root solver.

    No assumptions about other capsule versions or Python-requiring loops.
    Those installations retain the existing segment-by-segment path.
    """
    if not hasattr(_period_local, 'functions'):
        try:
            from scipy.optimize.cython_optimize import _zeros
            ptr = ct.pythonapi['PyCapsule_GetPointer']
            ptr.argtypes = ct.py_object, ct.c_char_p
            ptr.restype = ct.c_void_p
            prefix = '__pyx_t_5scipy_8optimize_15cython_optimize_6_zeros_'
            signature = (f'double ({prefix}callback_type, double, double, void *, '
                         f'double, double, int, {prefix}zeros_full_output *)')
            root = _zeros.__pyx_capi__['brentq']
            functions = [ptr(root, signature.encode('ascii'))]
            owners = [root]
            for ufunc in (np.exp, np.expm1):
                types = (np.dtype('float64'),)*2
                dtypes, capsule = ufunc._resolve_dtypes_and_context(types)
                ufunc._get_strided_loop(capsule, fixed_strides=(8,8))
                addr = ptr(capsule, b'numpy_1.24_ufunc_call_info')
                info = _LoopHeader.from_address(addr)
                if dtypes != types or not info.loop or info.requires_pyapi:
                    raise ValueError('不支持的双精度指数运算接口')
                owners.append(capsule)
                functions.append(addr)
            _period_local.owners = owners
            _period_local.functions = tuple(functions)
        except (KeyError, AttributeError, ImportError, TypeError, ValueError, RuntimeError):
            _period_local.functions = None
    return _period_local.functions


def flyback_phase_available():
    """The DLL may be usable even if the optional host math ABI differs."""
    return ENABLED and _period_math() is not None


def flyback_summary(circuit, start, voltage, duty):
    """One fixed-frequency period, preserving charge order across both phases."""
    n = circuit.count
    if not ENABLED or not 2 <= n <= 7 or not circuit.L.flags.c_contiguous:
        return None
    functions = _period_math()
    if functions is None:
        return None
    if circuit._states is None:
        circuit._states = FlybackStates(circuit)
    tables = circuit._states
    if tables.flows is None:
        # Rows are packed only for masks visited by this circuit. The other
        # phase can have a different resistance even with the same mask.
        tables.flows = np.zeros((2, 1 << n, 1+n+4*n*n))
    state = np.zeros(2*n+1)
    state[1:n] = _read(start,(n-1,))
    state[-1] = np.nan  # no MOS interval unless the on phase advances
    voltage = _read(voltage,(n-1,))
    # Same winding voltages on both sides of the switching edge. Keep these
    # buffers alive locally, including during a retry that fills a missing mask.
    resistance, applied = circuit._drive(True, voltage)
    drive = resistance, applied
    table, inductance, r, a, x = map(_address, (tables.table, tables.L, *drive, state))
    for on, duration in ((True,duty*circuit.period), (False,(1-duty)*circuit.period)):
        if not on:
            resistance[0] = circuit.dcr[0] + 0.
            applied[0] = -circuit.clamp
        flows = tables.flows[int(on)]
        args = (n, on, duration, circuit.period*1e-12, circuit.current_tol,
                circuit.voltage_tol, table, _address(flows), inductance, r, a, x, _LIB.blas[0], *functions)
        while True:
            code = _LIB.flyback_phase(*args)
            if code == 0:
                break
            if code == -2:
                return None  # reference LCP resolves simultaneous transitions
            if code < 0:
                from coupled_flyback import CoupledConvergenceError
                raise CoupledConvergenceError({
                    -3: '耦合绕组换流求根失败或出现非有限值',
                    -4: '耦合绕组出现反向整流电流，二极管事件求解失败',
                    -5: '耦合绕组换流事件过密；本理想二极管模型未收敛',
                }.get(code, '耦合绕组周期参数错误'))
            if code < len(flows):
                tables.load_inverse(circuit,code)
            else:
                mask = code-len(flows)
                if not 0 < mask < len(flows) or flows[mask,0]:
                    raise ValueError('换流区间模态索引错误')
                active = tables.signatures[mask]
                _,_,_,flow = circuit._parameters(active,on,voltage,drive)
                packed = np.concatenate([a.ravel() for a in (
                    flow.eigen,flow.forward.T,flow.cinv,flow.basis,flow.back)])
                flows[mask,1:1+packed.size] = packed
                flows[mask,0] = 1.
    return state[:n], state[n:2*n], float(state[-1])


def bracket(circuit, flow, active, on, grid, propagate, resistance, applied):
    """Return first candidate grid index; 13 means the whole grid is clear."""
    n, m = circuit.count, len(active)
    if not ENABLED or n>7:
        return 1
    q, g = propagate.modal
    # Keep all arrays alive through the GIL-free call, including any copies.
    indices = np.asarray(active, dtype=np.int32)
    if indices.shape != (m,):
        raise ValueError('绕组索引维度异常')
    arrays = (indices, _read(grid,(13,)), _read(flow.eigen,(m,)),
              _read(q,(m,)), _read(g,(m,)), _read(flow.basis,(m,m)),
              _read(flow.back,(m,m)), _read(circuit.inverse_cache[active],(m,m)),
              _read(circuit.L,(n,n)), _read(resistance,(n,)), _read(applied,(n,)))
    pointers = tuple(map(_address, arrays))
    index = _LIB.flyback_bracket(n,m,on,circuit.current_tol,circuit.voltage_tol,*pointers)
    if not 0 <= index <= 12:
        raise ValueError('换流区间搜索参数错误')
    # Share NumPy exponentials and BLAS order between Brent and the endpoint.
    # Scratch and owner references remain private to this RL interval.
    owners = arrays[2:7]
    ez, em1 = np.empty(m), np.empty(m)
    args = (*pointers[2:7], _address(ez), _address(em1), _LIB.blas[0])
    rates = -owners[0]
    def endpoint(t, _keepalive=owners):
        z = rates*t
        np.exp(z, out=ez)
        np.expm1(z, out=em1)
        result = np.empty((2,m))
        if _LIB.flyback_end(m, t, *args, _address(result)):
            raise ValueError('换流区间时间或绕组数异常')
        return result[0], result[1]
    propagate.endpoint = endpoint
    if index:
        check_args = (*args, pointers[0], *pointers[7:])
        def constraints(t, _keepalive=arrays):
            z = rates*t
            np.exp(z, out=ez)
            np.expm1(z, out=em1)
            result = np.empty(m+n)
            if _LIB.flyback_constraints(n, m, t, *check_args, _address(result)):
                raise ValueError('换流复核时间或绕组索引异常')
            return result[:m], result[m:]
        propagate.constraints = constraints
        def trial(row, t, _keepalive=owners):
            z = rates*t
            np.exp(z, out=ez)
            np.expm1(z, out=em1)
            return _LIB.flyback_trial_current(m, row, t, *args)
        propagate.trial = trial
    return index or 13


def _output(a, shape):
    if (a.dtype != np.float64 or a.shape != shape or not a.flags.c_contiguous
            or not a.flags.aligned or not a.flags.writeable):
        raise ValueError('正激周期求解缓冲区布局异常')
    return a


def forward_phase(circuit, count, h, hd, bits, x, integral, jac, charge,
                  input_drive, trace, operator, cancelled):
    """Advance a phase in blocks. Each operator lives only for this phase."""
    size, n = circuit.size, circuit.n
    cols, nodes = size+n+1, 2*n+2
    if not 1 <= n <= 6 or not 1 <= count < 2**31 or bits.shape != (nodes,):
        raise ValueError('正激周期求解维度异常')
    state = np.array([0, sum(1<<i for i, bit in enumerate(bits) if bit)],dtype=np.int32)
    table = np.zeros(1<<nodes,dtype=np.uintp)
    keepalive = []
    history = np.empty((count,size)) if trace else None
    buffers = (table, _read(circuit._diode_threshold,(nodes,)), _read(input_drive,(size,)),
               _output(x,(size,)), _output(integral,(n,)),
               _output(jac,(size,cols)) if jac is not None else None,
               _output(charge,(n,cols)) if jac is not None else None, history)
    addresses = tuple(map(_address,buffers))
    flags = 1 << np.arange(nodes)
    for tick in range(0,count,128):
        cancelled()
        while True:
            rc = _LIB.forward_advance(n,size,min(tick+128,count),state.ctypes.data,h,hd,*addresses,*_LIB.blas)
            if rc == 0:
                break
            if rc == -2:
                raise ValueError('正激周期二极管状态迭代未收敛')
            if rc == -3:
                raise ValueError('正激周期状态出现非有限值')
            if not 1 <= rc <= len(table) or table[rc-1]:
                raise ValueError('正激周期算子索引异常')
            mask = rc-1
            values = operator((flags & mask)!=0)
            # Row-major order matches forward_advance: flow, q, drive, c, inverse, A, b.
            shapes = ((size,size),(size,n),(size,),(size,),(size,size),(size,size),(size,))
            packed = np.concatenate([_read(a, shape).ravel() for a,shape in zip(values,shapes,strict=True)])
            keepalive.append(packed)
            table[mask] = packed.ctypes.data
    return (flags & int(state[1]))!=0, history
