"""Short material guard using Win32 process snapshots, without WMI access."""
import argparse
import ctypes
from ctypes import wintypes as W
import json
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
K = ctypes.WinDLL("kernel32", use_last_error=True)
class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", W.DWORD), ("cntUsage", W.DWORD), ("th32ProcessID", W.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", W.DWORD),
                ("cntThreads", W.DWORD), ("th32ParentProcessID", W.DWORD),
                ("pcPriClassBase", W.LONG), ("dwFlags", W.DWORD), ("szExeFile", W.WCHAR * 260)]
K.CreateToolhelp32Snapshot.argtypes = [W.DWORD, W.DWORD]
K.CreateToolhelp32Snapshot.restype = W.HANDLE
K.Process32FirstW.argtypes = [W.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
K.Process32NextW.argtypes = [W.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
K.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
K.OpenProcess.restype = W.HANDLE
K.CloseHandle.argtypes = [W.HANDLE]
K.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
K.GetExitCodeProcess.argtypes = [W.HANDLE, ctypes.POINTER(W.DWORD)]
K.GetProcessTimes.argtypes = [W.HANDLE] + [ctypes.POINTER(W.FILETIME)] * 4

def children(parent):
    handle = K.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), "process snapshot failed")
    item = PROCESSENTRY32W(); item.dwSize = ctypes.sizeof(item)
    found = []
    try:
        valid = K.Process32FirstW(handle, ctypes.byref(item))
        while valid:
            if item.th32ParentProcessID == parent and item.szExeFile.lower() == "python.exe":
                found.append(int(item.th32ProcessID))
            valid = K.Process32NextW(handle, ctypes.byref(item))
    finally:
        K.CloseHandle(handle)
    return found

def start_time(handle):
    times = [W.FILETIME() for _ in range(4)]
    if not K.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
        raise OSError(ctypes.get_last_error(), "process time query failed")
    first = times[0]
    return ((first.dwHighDateTime << 32) | first.dwLowDateTime) / 10000000 - 11644473600

def matching_model(created):
    candidates = []
    for folder in PEER.iterdir():
        trial_folder = folder / "model" / "trials"
        if not trial_folder.is_dir():
            continue
        for path in trial_folder.glob("v2_trial_*.mf"):
            delta = created - path.stat().st_mtime
            if -1 <= delta <= 20 and not path.with_name(path.stem + "_compact_metrics.json").exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                changed = (data.get("peer_validation") or {}).get("changed_parameter", "baseline")
                if changed in ("baseline", "concrete_model", "steel_model"):
                    candidates.append(path)
    return candidates[0] if len(candidates) == 1 else None

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--parent", type=int, required=True)
    parser.add_argument("--material-seconds", type=float, default=120)
    args = parser.parse_args()
    if args.parent <= 0 or not 0 < args.material_seconds <= 600:
        raise ValueError("Invalid campaign PID or cutoff")
    parent_handle = K.OpenProcess(0x1000, False, args.parent)
    if not parent_handle:
        raise OSError(ctypes.get_last_error(), "Cannot monitor campaign")
    with (PEER / "material_first_pass_timeouts_v3.jsonl").open("x", encoding="utf-8", buffering=1) as log:
        print("Win32 material guard active", flush=True)
        seen = set()
        try:
            while True:
                code = W.DWORD()
                if not K.GetExitCodeProcess(parent_handle, ctypes.byref(code)) or code.value != 259:
                    print("Material guard ended; campaign exited", flush=True)
                    break
                for pid in children(args.parent):
                    handle = K.OpenProcess(0x1001, False, pid)
                    if not handle:
                        if pid not in seen:
                            log.write(json.dumps({"pid": pid, "reason": "Process monitor blocked; original600s guard remains"}) + "\n")
                            seen.add(pid)
                        continue
                    try:
                        created = start_time(handle)
                        age = time.time() - created
                        if age < args.material_seconds:
                            continue
                        path = matching_model(created)
                        if path is None:
                            continue
                        metric = {"model": path.name, "complete": False, "curve_error": None, "energy_error": None,
                                  "elapsed_seconds": age, "output_mode": "curve_and_metrics_only",
                                  "reason": f"Material first pass exceeded {args.material_seconds:g} seconds; terminated to give all catalog materials a chance"}
                        output = path.with_name(path.stem + "_compact_metrics.json")
                        # Successful termination is checked before recording the timeout.
                        killed = bool(K.TerminateProcess(handle, 124))
                        if killed:
                            try:
                                with output.open("x", encoding="utf-8") as stream:
                                    json.dump(metric, stream, indent=2, allow_nan=False)
                                    stream.write("\n")
                            except FileExistsError:
                                pass
                        log.write(json.dumps({"model": str(path.relative_to(PEER)), "pid": pid, "seconds": age, "terminated": killed}) + "\n")
                        print("MATERIAL TIMEOUT", path.parent.parent.parent.name, path.name, round(age, 2), "seconds", killed, flush=True)
                    finally:
                        K.CloseHandle(handle)
                time.sleep(2)
        finally:
            K.CloseHandle(parent_handle)

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
