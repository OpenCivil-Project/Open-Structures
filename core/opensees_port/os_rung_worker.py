"""Run one native static recovery rung in a supervised child process."""
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


DEFAULT_RUNG_SECONDS = 90
MAX_RUNG_SECONDS = 86400
SETTING = "recovery_rung_timeout_seconds"
MARCHING_SETTING = "recovery_marching_watchdog"
STALL_SETTING = "recovery_stall_timeout_seconds"
WALL_SETTING = "recovery_max_wall_seconds"
MIN_STALL_SECONDS, MAX_STALL_SECONDS = 10, 3600
DEFAULT_STALL_SECONDS, DEFAULT_WALL_SECONDS, FINALIZATION_SECONDS = 60, 1800, 300


def rung_seconds(block):
    seconds = block.get(SETTING, DEFAULT_RUNG_SECONDS)
    if type(seconds) is not int or not 1 <= seconds <= MAX_RUNG_SECONDS:
        raise ValueError(f"{SETTING} must be a whole number from 1 to {MAX_RUNG_SECONDS}")
    return seconds


def stall_seconds(block):
    seconds = block.get(STALL_SETTING, DEFAULT_STALL_SECONDS)
    if type(seconds) is not int or not MIN_STALL_SECONDS <= seconds <= MAX_STALL_SECONDS:
        raise ValueError(f"{STALL_SETTING} must be a whole number from {MIN_STALL_SECONDS} to {MAX_STALL_SECONDS}")
    return seconds


def watchdog_settings(block):
    marching = block.get(MARCHING_SETTING, False)
    if type(marching) is not bool:
        raise ValueError(f"{MARCHING_SETTING} must be True or False")
    wall = block.get(WALL_SETTING, DEFAULT_WALL_SECONDS)
    if type(wall) is not int or not 60 <= wall <= MAX_RUNG_SECONDS:
        raise ValueError(f"{WALL_SETTING} must be a whole number from 60 to {MAX_RUNG_SECONDS}")
    return marching, stall_seconds(block), wall


class RungTimeout(TimeoutError):
    def __init__(self, seconds, reason=None, *, kind="wall-clock"):
        self.seconds = seconds
        self.kind = kind
        super().__init__(reason or f"Recovery rung reached its {seconds}-second limit; remaining rungs skipped.")


def _progress_rows(log):
    # The child may still be in the middle of writing the last line.
    while line := log.readline():
        if not line.endswith(b"\n"):
            log.seek(-len(line), 1)
            break
        yield json.loads(line)


class MarchingWatchdog:
    """Only advancing target indices or a completed preload reset the stall clock."""

    def __init__(self, log, start, stall, wall):
        self.log, self.start, self.stall, self.wall = log, start, stall, wall
        self.last = start
        self.finalizing = None
        self.stage, self.target, self.total = -1, 0, None
        self.preloads = set()

    def time_left(self, now):
        for row in _progress_rows(self.log):
            if len(row) != 3:
                continue
            kind, stage, index, total, stamp = row[2]
            stamp = min(now, max(self.start, stamp))
            if kind == "finalizing":
                if self.finalizing is None:
                    self.finalizing = stamp
            elif kind == "preload" and stage not in self.preloads:
                self.preloads.add(stage)
                self.last = max(self.last, stamp)
            elif kind in ("targets", "target") and stage >= self.stage:
                if stage > self.stage:
                    self.stage, self.target = stage, 0
                self.total = total
                if kind == "target" and index > self.target:
                    self.target = index
                    self.last = max(self.last, stamp)
        if self.finalizing is not None:
            remaining = self.finalizing + FINALIZATION_SECONDS - now
            if remaining <= 0:
                raise RungTimeout(FINALIZATION_SECONDS, f"Recovery rung finalization exceeded {FINALIZATION_SECONDS} seconds",
                                  kind="finalization")
            return remaining
        if now >= self.start + self.wall:
            raise RungTimeout(self.wall, f"Recovery rung reached the {self.wall}-second marching safety ceiling",
                              kind="marching ceiling")
        if now >= self.last + self.stall:
            point = f"{self.target}/{self.total}" if self.total is not None else "0/?"
            raise RungTimeout(self.stall, f"Recovery rung stalled for {self.stall} seconds without advancing targets "
                              f"at target {point}", kind="stall")
        return min(self.start + self.wall, self.last + self.stall) - now


def _wait_for_exit(wait, deadline, seconds, watchdog):
    if watchdog is None:
        if not wait(max(0, deadline - time.monotonic())):
            raise RungTimeout(seconds)
        return
    while not wait(0):
        if wait(min(.1, watchdog.time_left(time.monotonic()))):
            return


def _windows_run(argv, deadline, seconds, watchdog):
    # Start suspended: even a venv launcher cannot spawn its interpreter outside the job.
    # The last job handle is owned by THIS process. Its death also kills the native solve.
    import _winapi
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    size = ctypes.c_size_t
    class Basic(ctypes.Structure):
        _fields_ = [("per_process", ctypes.c_int64), ("per_job", ctypes.c_int64), ("flags", w.DWORD),
                    ("min_ws", size), ("max_ws", size), ("active", w.DWORD), ("affinity", size),
                    ("priority", w.DWORD), ("scheduling", w.DWORD)]
    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io_counters", ctypes.c_uint64 * 6),
                    ("memory", size * 4)]
    def api(name, result, *args):
        fn = getattr(kernel, name)
        fn.restype, fn.argtypes = result, args
        return fn
    create = api("CreateJobObjectW", w.HANDLE, ctypes.c_void_p, w.LPCWSTR)
    configure = api("SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD)
    assign = api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
    resume = api("ResumeThread", w.DWORD, w.HANDLE)
    job = create(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    process = thread = None
    try:
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not configure(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        process, thread, _, _ = _winapi.CreateProcess(
            argv[0], subprocess.list2cmdline(argv), None, None, False,
            subprocess.CREATE_NO_WINDOW | 0x4, None, None, subprocess.STARTUPINFO())
        if not assign(job, process) or resume(thread) == 0xffffffff:
            raise ctypes.WinError(ctypes.get_last_error())
        def wait(duration):
            return _winapi.WaitForSingleObject(process, int(duration * 1000)) != _winapi.WAIT_TIMEOUT
        _wait_for_exit(wait, deadline, seconds, watchdog)
        return _winapi.GetExitCodeProcess(process)
    finally:
        _winapi.CloseHandle(job)  # terminate the entire tree, including a blocked native call
        if process is not None:
            try:
                if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
                    _winapi.TerminateProcess(process, 1)  # also covers failure to assign the suspended process
            except PermissionError:
                pass  # another handle just terminated the process
            finally:
                _winapi.WaitForSingleObject(process, _winapi.INFINITE)
                _winapi.CloseHandle(process)
        if thread is not None:
            _winapi.CloseHandle(thread)


def run_command(argv, seconds, watchdog=None):
    deadline = time.monotonic() + seconds
    if os.name == "nt":
        return _windows_run(argv, deadline, seconds, watchdog)
    with subprocess.Popen(argv, start_new_session=True) as child:
        def wait(duration):
            try:
                child.wait(timeout=duration)
                return True
            except subprocess.TimeoutExpired:
                return False
        try:
            _wait_for_exit(wait, deadline, seconds, watchdog)
            return child.returncode
        finally:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _command(request):
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-opensees-rung", str(request)]
    flags = ["-I"] if sys.flags.isolated else []
    if sys.pycache_prefix:
        flags += ["-X", "pycache_prefix=" + sys.pycache_prefix]
    return [sys.executable, *flags, "-B", str(Path(__file__).resolve()), str(request)]


def timed_solve(model, output, name, callback, *, seconds):
    from core.units import unit_registry
    folder = Path(output).resolve().parent
    request, progress = folder / "rung-input.json", folder / "progress.jsonl"
    block = next((case.get("opensees") or {} for case in model.get("load_cases", []) if case["name"] == name), {})
    marching, stall, wall = watchdog_settings(block)
    request.write_text(json.dumps(dict(model=model, output=str(Path(output).resolve()), name=name,
        paths=list(sys.path), units=unit_registry.current_unit_label, progress=bool(callback) or marching,
        marching=marching)), encoding="utf8")
    argv = _command(request)
    if callback or marching:
        progress.write_bytes(b"")

    def supervise():
        if not marching:
            return run_command(argv, seconds)
        with progress.open("rb") as log:
            return run_command(argv, seconds, MarchingWatchdog(log, time.monotonic(), stall, wall))

    if callback:
        # Wait/kill independently of progress delivery (a slow UI callback must not extend the deadline).
        from concurrent.futures import ThreadPoolExecutor
        with progress.open("rb") as log, ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(supervise)
            while True:
                finished = task.done()
                for row in _progress_rows(log):
                    if len(row) == 3 and (event := getattr(callback, "watchdog_event", None)):
                        event(*row[2])
                    if row[0] is not None:
                        callback(*row[:2])
                if finished:
                    break
                time.sleep(.1)
            code = task.result()
    else:
        code = supervise()
    if code not in (0, 2):
        error = folder / "worker-error.txt"
        raise RuntimeError(error.read_text(encoding="utf8") if error.exists() else f"Rung worker exited with code {code}")
    return code == 0


def worker_main(request):
    request = Path(request)
    try:
        data = json.loads(request.read_bytes())
        if not getattr(sys, "frozen", False):
            sys.path[:] = data["paths"]  # same imports as desktop, isolated campaign or portable export
        from core.opensees_port.OS_OP import _run_static_attempt
        from core.units import unit_registry
        unit_registry.set_unit_system(data["units"])
        if data["progress"]:
            with (request.parent / "progress.jsonl").open("a", encoding="utf8") as log:
                def report(message, percent):
                    print(json.dumps([str(message), int(percent)]), file=log, flush=True)
                if data.get("marching"):
                    def watchdog_event(kind, stage, index, total, message=None, percent=0):
                        event = [kind, stage, index, total, time.monotonic()]
                        print(json.dumps([message, int(round(percent)), event]), file=log, flush=True)
                    report.watchdog_event = watchdog_event
                ok = _run_static_attempt(data["model"], data["output"], data["name"], report)
        else:
            ok = _run_static_attempt(data["model"], data["output"], data["name"], None)
        return 0 if ok else 2
    except Exception:
        import traceback
        (request.parent / "worker-error.txt").write_text(traceback.format_exc(), encoding="utf8")
        return 1


if __name__ == "__main__":
    raise SystemExit(worker_main(sys.argv[1]))
