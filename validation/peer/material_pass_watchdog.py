"""Apply a short material first pass to an already-running campaign's workers."""
import argparse
import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
SHELL = ctypes.WinDLL("shell32", use_last_error=True)
KERNEL.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
KERNEL.OpenProcess.restype = ctypes.c_void_p
KERNEL.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
KERNEL.TerminateProcess.restype = ctypes.c_int
KERNEL.CloseHandle.argtypes = [ctypes.c_void_p]
SHELL.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
SHELL.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
KERNEL.LocalFree.argtypes = [ctypes.c_void_p]


def args_from_command_line(command):
    count = ctypes.c_int()
    pointer = SHELL.CommandLineToArgvW(command, ctypes.byref(count))
    if not pointer:
        return []
    try:
        return [pointer[i] for i in range(count.value)]
    finally:
        KERNEL.LocalFree(ctypes.cast(pointer, ctypes.c_void_p))


def children(parent_pid):
    command = "Get-CimInstance Win32_Process -Filter 'ParentProcessId=" + str(parent_pid) + "' | ForEach-Object { [PSCustomObject]@{ pid=$_.ProcessId; created=([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds(); command=$_.CommandLine } } | ConvertTo-Json -Compress"
    result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=15,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not result.stdout.strip():
        return []
    data = json.loads(result.stdout)
    return data if isinstance(data, list) else [data]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--parent", required=True, type=int)
    parser.add_argument("--material-seconds", type=float, default=90)
    options = parser.parse_args()
    if options.parent <= 0 or not 0 < options.material_seconds <= 600:
        raise ValueError("Invalid authorized campaign PID or cutoff")
    log_path = PEER / "material_first_pass_timeouts.jsonl"
    with log_path.open("x", encoding="utf-8", buffering=1) as log:
        while True:
            parent_handle = KERNEL.OpenProcess(0x1000, False, options.parent)
            if not parent_handle:
                print("Material watchdog ended; campaign parent exited", flush=True)
                break
            KERNEL.CloseHandle(parent_handle)
            try:
                processes = children(options.parent)
                for process in processes:
                    arguments = args_from_command_line(process.get("command") or "")
                    worker_index = next((i for i, argument in enumerate(arguments) if Path(argument).name in (
                        "run_peer_trial_compact_v2.py", "run_peer_trial_compact_v3.py")), None)
                    if worker_index is None or worker_index + 1 >= len(arguments):
                        continue
                    worker = Path(arguments[worker_index]).resolve()
                    model = Path(arguments[worker_index + 1]).resolve()
                    if worker.parent != PEER or not model.is_relative_to(PEER) or model.parent.name != "trials":
                        continue
                    age = time.time() - process["created"]
                    if age < options.material_seconds:
                        continue
                    data = json.loads(model.read_text(encoding="utf-8"))
                    changed = (data.get("peer_validation") or {}).get("changed_parameter", "baseline")
                    if changed not in ("baseline", "concrete_model", "steel_model"):
                        continue
                    metrics_path = model.with_name(model.stem + "_compact_metrics.json")
                    if metrics_path.exists():
                        continue
                    handle = KERNEL.OpenProcess(0x1, False, int(process["pid"]))
                    if not handle:
                        log.write(json.dumps({"model": model.name, "reason": "Could not obtain worker termination handle; original600s guard remains"}) + "\n")
                        continue
                    metric = {"model": model.name, "complete": False, "curve_error": None, "energy_error": None,
                              "elapsed_seconds": age, "output_mode": "curve_and_metrics_only",
                              "reason": f"Material first pass exceeded {options.material_seconds:g} seconds; terminated to give all catalog materials a chance"}
                    try:
                        with metrics_path.open("x", encoding="utf-8", newline="\n") as stream:
                            json.dump(metric, stream, indent=2, allow_nan=False)
                            stream.write("\n")
                        killed = bool(KERNEL.TerminateProcess(handle, 124))
                        log.write(json.dumps({"model": model.name, "pid": process["pid"], "seconds": age, "terminated": killed}) + "\n")
                        print("MATERIAL TIMEOUT", model.name, round(age, 2), "seconds", "terminated", killed, flush=True)
                    except FileExistsError:
                        pass
                    finally:
                        KERNEL.CloseHandle(handle)
            except Exception as exc:
                # Never print process command lines; they stay in temporary memory.
                log.write(json.dumps({"reason": type(exc).__name__ + ": watchdog query failed"}) + "\n")
            time.sleep(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
