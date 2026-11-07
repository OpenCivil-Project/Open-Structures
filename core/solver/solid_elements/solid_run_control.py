"""Qt-independent observation and cooperative control of a solid analysis.

Requests are serviced only at accepted-state/attempt boundaries. Timings are
exclusive: the time of a nested bucket is subtracted from its parent bucket.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
from pathlib import Path
import cProfile
import io
import pstats
import sys
import threading
import time


_active_control = ContextVar('solid_run_control', default=None)
TIMING_BUCKETS = ('material_integration', 'element_bar_mechanics', 'scatter',
                  'factorization', 'back_substitution', 'line_search_overhead',
                  'snapshots', 'io')


class SolidRunStopped(RuntimeError):
    """Cooperative stop; the current attempt has finished before it is raised."""


class SolidRunControl:
    def __init__(self, callback=None):
        self.callback = callback
        self.started = time.perf_counter()
        self._condition = threading.Condition()
        self._stop = False
        self._pause = False
        self._paused = False
        self._stack = []
        self.timings = {name: 0.0 for name in TIMING_BUCKETS}
        self.counters = {'attempts': 0, 'accepted_steps': 0, 'rejected_attempts': 0,
                         'newton_iterations': 0, 'assemblies': 0}
        self.accepted_snapshots = []
        self.case_name = None
        self.termination_reason = None
        self._path_total = 0.0
        self._path_done = 0.0
        self._case_current = 0.0
        self._profiler = None
        self.profile_paths = []
        self._parallel_profile_stats = None
        self._parallel_material_task_seconds = 0.
        self._parallel_timing_used = False

    @property
    def profiling(self):
        return self._profiler is not None

    @property
    def worker_profile_required(self):
        # Python3.12 cProfile uses global sys.monitoring and already records
        # worker threads. A second active cProfile raises ValueError there.
        return self.profiling and not hasattr(sys, 'monitoring')

    @property
    def elapsed(self):
        return time.perf_counter() - self.started

    @property
    def paused(self):
        with self._condition:
            return self._paused

    @property
    def stop_requested(self):
        with self._condition:
            return self._stop

    def request_stop(self):
        with self._condition:
            self._stop = True
            self._pause = False
            self._condition.notify_all()

    def request_pause(self):
        with self._condition:
            self._pause = True

    def resume(self):
        with self._condition:
            self._pause = False
            self._condition.notify_all()

    def checkpoint(self):
        """Wait or stop at a safe boundary, never inside a Newton attempt."""
        with self._condition:
            if self._pause and not self._stop:
                self._paused = True
                self.log('Solid run paused at an accepted-state boundary')
                while self._pause and not self._stop:
                    self._condition.wait()
                self._paused = False
                if not self._stop:
                    self.log('Solid run resumed')
            if self._stop:
                self.termination_reason = 'stopped'
                raise SolidRunStopped('Solid run stopped at an accepted-state boundary')

    def log(self, message, percent=0):
        # Receivers can close while the worker is running. Observation errors
        # must never change accepted material histories or equilibrium.
        lines = str(message).splitlines() or ['']
        for line in lines:
            rendered = f'[{datetime.now().isoformat(timespec="seconds")}] [+{self.elapsed:.3f}s] {line}'
            if self.callback is not None:
                try:
                    self.callback(rendered, int(percent))
                except Exception:
                    pass
            else:
                print(rendered)

    def configure_path(self, factors_by_case):
        self._path_total = sum(sum(abs(float(b)-float(a)) for a, b in
            zip([0.0]+list(factors[:-1]), factors)) for factors in factors_by_case)
        self._path_done = 0.0

    def begin_case(self, name):
        self.case_name = name
        self._case_current = 0.0

    def rejected(self):
        self.counters['rejected_attempts'] += 1

    def accepted(self, result, step, attempt_seconds):
        """Keep recoverable snapshots even when successful export is final-only."""
        from .result_snapshots import (DeferredList, SnapshotStep,
                                       independent_records)
        snapshot = SnapshotStep({key: dict.__getitem__(step, key) for key in step})
        snapshot.update(displacements=DeferredList(result.displacements),
                        reactions=DeferredList(result.reactions),
                        element_results=independent_records(object.__getattribute__(result, 'element_results')),
                        reinforcement_results=independent_records(object.__getattribute__(result, 'reinforcement_results')),
                        case_name=self.case_name)
        self.accepted_snapshots.append(snapshot)
        path = float(result.path_factor)
        self._path_done += abs(path-self._case_current)
        self._case_current = path
        self.counters['accepted_steps'] += 1
        remaining = max(self._path_total-self._path_done, 0.0)
        eta = self.elapsed*remaining/self._path_done if self._path_done > 0 else None
        self.log(f'Accepted step: wall {attempt_seconds:.3f}s; iterations {step["iterations"]}; '
                 f'cumulative rejections {self.counters["rejected_attempts"]}; '
                 f'path {path:.9g}; lambda {result.load_factor:.9g}; '
                 f'control displacement {result.control_displacement}; '
                 f'rough ETA {eta:.1f}s based on completed path distance' if eta is not None else
                 f'Accepted step: wall {attempt_seconds:.3f}s; iterations {step["iterations"]}; rough ETA unavailable')

    @contextmanager
    def measure(self, name):
        frame = [name, time.perf_counter(), 0.0]
        self._stack.append(frame)
        try:
            yield
        finally:
            elapsed = time.perf_counter()-frame[1]
            self._stack.pop()
            self.timings[name] = self.timings.get(name, 0.0)+max(elapsed-frame[2], 0.0)
            if self._stack:
                self._stack[-1][2] += elapsed

    @contextmanager
    def activate(self):
        token = _active_control.set(self)
        try:
            yield self
        finally:
            _active_control.reset(token)

    def record_parallel_material_intervals(self, intervals, profiles=()):
        """Merge material wall intervals once; never share worker timing stacks.

        Overlap between worker material and other worker mechanics is attributed
        to the material bucket. Enclosing mechanics contains the remaining wall
        time, including serial preparation, executor startup and collection.
        """
        spans = sorted(intervals)
        duration = 0.
        if spans:
            left, right = spans[0]
            for begin, end in spans[1:]:
                if begin <= right:
                    right = max(right, end)
                else:
                    duration += right-left
                    left, right = begin, end
            duration += right-left
            self.timings['material_integration'] += duration
            if self._stack:
                self._stack[-1][2] += duration
        self._parallel_material_task_seconds += sum(end-begin for begin, end in spans)
        self._parallel_timing_used = True
        for profile in profiles:
            if self._parallel_profile_stats is None:
                self._parallel_profile_stats = pstats.Stats(profile)
            else:
                self._parallel_profile_stats.add(profile)

    def start_profile(self):
        # Worker observation can begin before meshing and continue into the
        # engine's finalizer without replacing an already active profile.
        if self._profiler is not None:
            return
        self._profiler = cProfile.Profile()
        self._profiler.enable()

    def finish_profile(self, result_path):
        if self._profiler is None:
            return []
        profiler = self._profiler
        parallel = self._parallel_profile_stats
        self._profiler = None
        self._parallel_profile_stats = None
        self.profile_paths = []
        profiler.disable()
        destination = Path(result_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        profile = destination.with_suffix('.prof')
        summary = destination.with_suffix('.profile.txt')
        stats = pstats.Stats(profiler)
        if parallel is not None:
            stats.add(parallel)
        stats.dump_stats(str(profile))
        self.profile_paths.append(str(profile))
        stream = io.StringIO()
        if hasattr(sys, 'monitoring'):
            stream.write('cProfile uses global Python monitoring; all Python threads '
                         'during this run, including numerical workers, are recorded.\n')
        if parallel is not None:
            stream.write('Worker profiles are aggregated with the main thread; overlapping '
                         'cumulative task durations can exceed run wall time.\n')
        for order in ('cumulative', 'tottime'):
            stream.write(f'\nSorted by {order}\n')
            stats.stream = stream
            stats.strip_dirs().sort_stats(order).print_stats(60)
        summary.write_text(stream.getvalue(), encoding='utf-8')
        self.profile_paths.append(str(summary))
        return self.profile_paths

    def metadata(self):
        metadata = {'elapsed_seconds': self.elapsed, 'exclusive_timings_seconds': dict(self.timings),
                'counters': dict(self.counters), 'termination_reason': self.termination_reason,
                'profile_paths': list(self.profile_paths),
                'timing_notes': ['Legacy spsolve combines factorization and back-substitution; '
                                 'its complete duration is reported in factorization.',
                                 'Scalar fallback integration is included in element/bar mechanics.',
                                 'Line-search overhead includes Newton residual/control orchestration '
                                 'outside the separately timed assembly and solve buckets.']}
        metadata['profile_scope'] = ('all Python threads while run is active' if hasattr(sys, 'monitoring')
                                     else 'run thread plus aggregated numerical worker profiles')
        if self._parallel_timing_used:
            metadata['parallel_material_task_seconds'] = self._parallel_material_task_seconds
            metadata['timing_notes'].append('Threaded material integration uses the union of '
                'wall intervals; overlapping worker mechanics is attributed to material once. '
                'Sum of individual material task durations is reported separately.')
        return metadata

    def report(self):
        self.log('Exclusive timing totals (s): '+', '.join(f'{k}={v:.6f}' for k, v in self.timings.items()))


@contextmanager
def measure(name):
    control = _active_control.get()
    if control is None:
        yield
    else:
        with control.measure(name):
            yield


def timed(name):
    def decorate(function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            with measure(name):
                return function(*args, **kwargs)
        return wrapper
    return decorate


def count(name, amount=1):
    control = _active_control.get()
    if control is not None:
        control.counters[name] = control.counters.get(name, 0)+amount
