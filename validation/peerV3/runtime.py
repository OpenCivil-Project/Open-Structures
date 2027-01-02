"""Fail before a campaign worker touches a domain if its qualified runtime changed."""
from functools import lru_cache
import hashlib
import importlib.metadata as md
import json
from pathlib import Path
import platform
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LOCK = HERE / "runtime.lock.json"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def identity():
    import openseespy.opensees as ops
    import openseespywin.opensees as native
    exe = Path(sys.executable).resolve()
    return {"python": platform.python_version(), "os": platform.system(), "architecture": platform.machine(),
            "executable": str(exe), "executable_sha256": digest(exe),
            "base_executable": sys._base_executable, "base_executable_sha256": digest(sys._base_executable),
            "python_dll_sha256": digest(Path(sys.base_prefix) / f"python{sys.version_info.major}{sys.version_info.minor}.dll"),
            "stdlib_zip_sha256": digest(Path(sys.base_prefix) / "python312.zip"),
            "isolated_search_path_sha256": digest(Path(sys.base_prefix) / "python312._pth"),
            "engine_version": ops.version(), "native_module": str(Path(native.__file__).resolve()),
            "native_sha256": digest(native.__file__),
            "gmsh_dll_sha256": digest(Path(sys.prefix) / "Lib" / "gmsh-4.15.dll"),
            "packages": {k: md.version(k) for k in ("openseespy", "openseespywin", "numpy", "scipy", "psutil", "PyQt6", "gmsh")}}


@lru_cache(maxsize=1)
def require_runtime():
    expected = json.loads(LOCK.read_text(encoding="utf8"))
    if Path(sys.executable).resolve() != Path(expected["executable"]):
        raise RuntimeError("PEER V3 requires the qualified executable: " + expected["executable"])
    import os
    temp_root = ROOT.parent / "scratch"
    for key in ("TEMP", "TMP", "TMPDIR", "PIP_CACHE_DIR", "PYTHONPYCACHEPREFIX"):
        if not os.environ.get(key) or not Path(os.environ[key]).resolve().is_relative_to(temp_root):
            raise RuntimeError(f"{key} must be under {temp_root}")
    if any(not Path(p).resolve().is_relative_to(ROOT.parent) for p in sys.path if p):
        raise RuntimeError("Unexpected import path outside the qualified E: workspace")
    actual = identity()
    changed = [k for k in expected if expected[k] != actual.get(k)]
    if changed:
        raise RuntimeError("PEER V3 runtime differs from runtime.lock.json: " + ", ".join(changed))
    return actual
