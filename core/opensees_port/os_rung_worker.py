"""Run one native static recovery rung in a process with a wall-clock limit."""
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


def rung_seconds(block):
    seconds = block.get(SETTING, DEFAULT_RUNG_SECONDS)
    if type(seconds) is not int or not 1 <= seconds <= MAX_RUNG_SECONDS:
        raise ValueError(f"{SETTING} must be a whole number from 1 to {MAX_RUNG_SECONDS}")
    return seconds


class RungTimeout(TimeoutError):
    def __init__(self, seconds):
        self.seconds = seconds
        super().__init__(f"Recovery rung reached its {seconds}-second limit; remaining rungs skipped.")


def _windows_run(argv, deadline, seconds):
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
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if _winapi.WaitForSingleObject(process, remaining_ms) == _winapi.WAIT_TIMEOUT:
            raise RungTimeout(seconds)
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


def run_command(argv, seconds):
    deadline = time.monotonic() + seconds
    if os.name == "nt":
        return _windows_run(argv, deadline, seconds)
    with subprocess.Popen(argv, start_new_session=True) as child:
        try:
            return child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise RungTimeout(seconds) from None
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
    request.write_text(json.dumps(dict(model=model, output=str(Path(output).resolve()), name=name,
        paths=list(sys.path), units=unit_registry.current_unit_label, progress=bool(callback))), encoding="utf8")
    argv = _command(request)
    if callback:
        # Wait/kill independently of progress delivery (a slow UI callback must not extend the deadline).
        from concurrent.futures import ThreadPoolExecutor
        with progress.open("w+b") as log, ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(run_command, argv, seconds)
            while True:
                finished = task.done()
                while line := log.readline():
                    if not line.endswith(b"\n"):
                        log.seek(-len(line), 1)
                        break
                    callback(*json.loads(line))
                if finished:
                    break
                time.sleep(.1)
            code = task.result()
    else:
        code = run_command(argv, seconds)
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
