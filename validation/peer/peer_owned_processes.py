"""Win32 process identity/snapshot helpers; no WMI and no unrelated PID kills."""
from __future__ import annotations
import ctypes
from ctypes import wintypes as W
import os
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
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
K.GetProcessTimes.argtypes = [W.HANDLE] + [ctypes.POINTER(W.FILETIME)] * 4
K.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]
K.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
K.WaitForSingleObject.restype = W.DWORD
K.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
K.CreateMutexW.argtypes = [ctypes.c_void_p, W.BOOL, W.LPCWSTR]
K.CreateMutexW.restype = W.HANDLE
K.ReleaseMutex.argtypes = [W.HANDLE]


def snapshot():
    handle = K.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), "Toolhelp process snapshot failed")
    item = PROCESSENTRY32W()
    item.dwSize = ctypes.sizeof(item)
    result = {}
    try:
        valid = K.Process32FirstW(handle, ctypes.byref(item))
        while valid:
            result[int(item.th32ProcessID)] = {"parent": int(item.th32ParentProcessID), "exe": item.szExeFile}
            valid = K.Process32NextW(handle, ctypes.byref(item))
    finally:
        K.CloseHandle(handle)
    return result


class Identity:
    def __init__(self, pid, *, terminate=False):
        self.pid = int(pid)
        self.handle = K.OpenProcess(0x100000 | 0x1000 | (1 if terminate else 0), False, self.pid)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "Cannot open process identity " + str(pid))
        try:
            times = [W.FILETIME() for _ in range(4)]
            if not K.GetProcessTimes(self.handle, *(ctypes.byref(value) for value in times)):
                raise OSError(ctypes.get_last_error(), "Cannot query process creation time")
            self.created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            size = W.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not K.QueryFullProcessImageNameW(self.handle, 0, buffer, ctypes.byref(size)):
                raise OSError(ctypes.get_last_error(), "Cannot query process image")
            self.image = Path(buffer.value).resolve()
        except BaseException:
            self.close()
            raise

    def alive(self):
        result = K.WaitForSingleObject(self.handle, 0)
        if result == 0xFFFFFFFF:
            raise OSError(ctypes.get_last_error(), "Process wait failed")
        return result == 258

    def close(self):
        if self.handle:
            K.CloseHandle(self.handle)
            self.handle = None


class Mutex:
    def __init__(self, name):
        self.handle = K.CreateMutexW(None, True, "Local\\OpenCivilPEER_" + name)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "Cannot create campaign mutex")
        if ctypes.get_last_error() == 183:
            K.CloseHandle(self.handle)
            self.handle = None
            raise RuntimeError("Another PEER controller already owns " + name)

    def close(self):
        if self.handle:
            K.ReleaseMutex(self.handle)
            K.CloseHandle(self.handle)
            self.handle = None


def wait_for_parent(pid, expected_runtime):
    try:
        identity = Identity(pid)
    except OSError as exc:
        if exc.errno in (87, 1168):  # Exited/nonexistent process.
            return
        if pid not in snapshot():
            return
        raise
    try:
        if identity.image != Path(expected_runtime).resolve():
            raise RuntimeError("Wait PID image differs from the authorized initial Python process")
        print("WAIT_PARENT", pid, "creation", identity.created, flush=True)
        while identity.alive():
            K.WaitForSingleObject(identity.handle, 30000)
            if identity.alive():
                print("WAIT_PARENT", pid, "still running", flush=True)
    finally:
        identity.close()


def terminate_owned_tree(root, expected_runtime):
    """Root is a retained identity of our own Popen child; verify every descendant."""
    if root.pid == os.getpid() or root.image != Path(expected_runtime).resolve():
        raise RuntimeError("Refusing unowned or wrong-image root process")
    processes = snapshot()
    if root.pid in processes and processes[root.pid]["parent"] != os.getpid():
        raise RuntimeError("Root PID is not this coordinator's direct child")
    ancestors = {root.pid}
    while True:
        children = {pid for pid, row in processes.items() if row["parent"] in ancestors}
        updated = ancestors | children
        if updated == ancestors:
            break
        ancestors = updated
    handles, notes = [], []
    for pid in sorted(ancestors - {root.pid}):
        try:
            identity = Identity(pid, terminate=True)
        except OSError as exc:
            notes.append({"pid": pid, "action": "already_exited_or_inaccessible", "reason": str(exc)})
            continue
        if identity.created < root.created or identity.image != root.image:
            notes.append({"pid": pid, "action": "refused_identity_mismatch"})
            identity.close()
            continue
        handles.append(identity)
    # Stop the root from spawning more children, then terminate captured handles.
    if root.alive():
        notes.append({"pid": root.pid, "terminated": bool(K.TerminateProcess(root.handle, 124))})
    for identity in reversed(handles):
        try:
            if identity.alive():
                notes.append({"pid": identity.pid, "terminated": bool(K.TerminateProcess(identity.handle, 124)),
                              "verified_creation": identity.created})
        finally:
            identity.close()
    K.WaitForSingleObject(root.handle, 5000)
    return notes
