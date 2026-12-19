"""Bounded, ordered numerical batches. Only the owner publishes progress."""
from collections import deque
from concurrent.futures import ProcessPoolExecutor, wait
import logging
import multiprocessing as mp
import os
import sys
import threading
from time import perf_counter
import warnings

from calculation_scheduler import check_calculation_cancelled

# One pool per host process. A second simultaneous request stays local.
_pool_slot = threading.Lock()
_log = logging.getLogger(__name__)


def worker_limit():
    """Leave headroom for the UI and avoid recursively spawning workers."""
    if mp.current_process().daemon or mp.parent_process() is not None:
        return 1
    main = sys.modules.get('__main__')
    path = getattr(main, '__file__', '')
    if not getattr(sys, 'frozen', False) and (not path or path.startswith('<')):
        return 1
    cores = getattr(os, 'process_cpu_count', os.cpu_count)() or 1
    try:
        limit = int(os.environ.get('POWER_DESIGN_BATCH_WORKERS', '4'))
    except ValueError:
        limit = 4
    return max(1, min(8, limit, cores-1))


def _initialize(function, common, stop):
    from runtime_resources import configure_numeric_threads
    configure_numeric_threads()
    global _task, _common, _stop
    _task, _common, _stop = function, common, stop


def _run(job):
    from input_voltage_range import _cancellation_scope
    with _cancellation_scope(_stop.is_set):
        return _task(_common, job)


def _probe(_, index):
    import power_kernel
    # Import both entry points inside the packaged process, not just the host.
    from cross_regulation import _corner
    from tolerance_analysis import _sample_unit
    return index, os.getpid(), power_kernel.BACKEND


def verify_packaged_pool():
    """Release smoke test for Windows spawn and bundled solver dependencies."""
    if worker_limit() < 2:
        return
    import power_kernel
    results = list(ordered_units(_probe, None, range(6), min_seconds=0.))
    if any(i != j or (i >= 2 and pid == os.getpid()) or backend != power_kernel.BACKEND
           for i, (j, pid, backend) in enumerate(results)):
        raise RuntimeError('并行计算子进程或计算内核加载异常')


def ordered_units(function, common, jobs, *, min_seconds=5.0):
    """Pilot two real units. Never repeat them, even on serial fallback.

    Function and common state are transferred once per worker. Caller-owned
    callbacks, solver caches, and Tk objects never cross the process boundary.
    """
    workers = min(worker_limit(), max(1, (len(jobs)-2)//2))
    elapsed = 0.
    source = iter(jobs)
    for _ in range(min(2, len(jobs))):
        check_calculation_cancelled()
        t = perf_counter()
        result = function(common, next(source))
        elapsed += perf_counter()-t
        yield result
    estimate = elapsed*(len(jobs)-2)/2
    if workers < 2 or estimate < min_seconds or not _pool_slot.acquire(False):
        _log.info('%s: serial, %d units, estimated remaining %.2fs', function.__name__, len(jobs), estimate)
        for job in source:
            check_calculation_cancelled()
            yield function(common, job)
        return

    try:
        check_calculation_cancelled()
        context = mp.get_context('spawn')
        try:
            stop = context.Event()
            pool = ProcessPoolExecutor(max_workers=workers, mp_context=context,
                                       initializer=_initialize, initargs=(function, common, stop))
        except OSError as error:
            warnings.warn(f'无法创建并行计算资源，继续单进程计算。{error}', RuntimeWarning)
            for job in source:
                check_calculation_cancelled()
                yield function(common, job)
            return

        _log.info('%s: %d workers, %d units, estimated remaining %.2fs', function.__name__, workers, len(jobs), estimate)
        pending = deque()
        try:
            while True:
                check_calculation_cancelled()
                while len(pending) < workers*2:
                    try:
                        job = next(source)
                    except StopIteration:
                        break
                    pending.append(pool.submit(_run, job))
                if not pending:
                    return
                # Do not confuse a solver's TimeoutError with a poll timeout.
                if wait([pending[0]], timeout=.05).done:
                    check_calculation_cancelled()
                    yield pending.popleft().result()
        finally:
            stop.set()
            for future in pending:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
    finally:
        _pool_slot.release()
