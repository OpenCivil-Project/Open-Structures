"""Portable Python export of the existing OpenSees engines, without solving.

The bundle carries byte-for-byte source copies. Import discovery is shared with
the desktop build so a new local dependency travels with subsequent exports.
"""
from __future__ import annotations

import ast
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
from types import SimpleNamespace


SOURCE_RESOURCE = "opensees_export_sources"
CASE_TYPES = frozenset(("Linear Static", "Nonlinear Static", "Modal", "Buckling"))
_SEEDS = (
    "core/opensees_port/OS_OP.py",
    "core/opensees_port/os_buckling.py",
    "core/solver/modal/modal_engine.py",
    "core/opensees_port/python_export_runner.py",
)
_IMPORT_ROOTS = (
    "", "core/solver", "core/solver/linear_static", "core/solver/modal",
    "core/opensees_port",
)


def _source_root():
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / SOURCE_RESOURCE
    return Path(__file__).resolve().parents[2]


def collect_runtime_source_files(repository_root: Path) -> list[Path]:
    """Find local imports using source only; safe to call from a build spec."""
    root = Path(repository_root).resolve()
    roots = [root / item for item in _IMPORT_ROOTS]
    pending = [root / item for item in _SEEDS]
    seen = set()

    def resolve(name):
        parts = name.split(".")
        if not name or any(not part.isidentifier() for part in parts):
            return None
        for base in roots:
            stem = base.joinpath(*parts)
            for candidate in (stem.with_suffix(".py"), stem / "__init__.py"):
                if candidate.is_file():
                    return candidate.resolve()
        return None

    while pending:
        path = pending.pop().resolve()
        if path in seen:
            continue
        if not path.is_relative_to(root) or not path.is_file():
            raise FileNotFoundError(f"OpenSees export source is unavailable: {path.name}")
        seen.add(path)
        # Preserve any actual package initializers as well as module sources.
        parent = path.parent
        while parent != root:
            initializer = parent / "__init__.py"
            if initializer.is_file() and initializer.resolve() not in seen:
                pending.append(initializer)
            parent = parent.parent
        tree = ast.parse(path.read_bytes(), filename=str(path))
        relative = path.relative_to(root)
        package_parts = list(relative.parent.parts)
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [item.name for item in node.names]
            elif isinstance(node, ast.ImportFrom):
                prefix = node.module or ""
                if node.level:
                    prefix = ".".join(package_parts[:len(package_parts) - node.level + 1]
                                      + ([prefix] if prefix else []))
                names = [prefix]
                names.extend(f"{prefix}.{item.name}" if prefix else item.name
                             for item in node.names if item.name != "*")
            elif (isinstance(node, ast.Call) and node.args
                  and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "import_module"
                  and isinstance(node.args[0], ast.Constant)
                  and isinstance(node.args[0].value, str)):
                names = [node.args[0].value]
            for name in names:
                dependency = resolve(name)
                if dependency is not None and dependency not in seen:
                    pending.append(dependency)
    return sorted(seen, key=lambda path: path.relative_to(root).as_posix())


def supported_export_cases(model_data: dict) -> list[dict]:
    """OpenSees-supported analysis types; the source engine is not changed."""
    return [{"name": case["name"], "type": case["type"]}
            for case in model_data.get("load_cases", [])
            if isinstance(case, dict) and isinstance(case.get("name"), str)
            and case.get("name") and case.get("type") in CASE_TYPES]


def _selected_cases(model_data, case_names):
    cases = {}
    for case in model_data.get("load_cases", []):
        if not isinstance(case, dict) or not isinstance(case.get("name"), str):
            raise ValueError("Each load case must have a name.")
        if case["name"] in cases:
            raise ValueError(f"Duplicate load case name: {case['name']}")
        cases[case["name"]] = case
    names = ([case["name"] for case in supported_export_cases(model_data)]
             if case_names is None else list(case_names))
    if not names:
        raise ValueError("Select at least one Linear Static, Nonlinear Static, Modal or Buckling case.")
    if len(set(names)) != len(names):
        raise ValueError("Select each case only once.")
    selected = []
    for index, name in enumerate(names, 1):
        case = cases.get(name)
        if case is None:
            raise ValueError(f"Unknown load case: {name}")
        if case.get("type") not in CASE_TYPES:
            raise ValueError(f"OpenSees Python export does not support case type: {case.get('type')}")
        chain = []
        if case["type"] == "Nonlinear Static":
            current = name
            while current:
                if current in chain:
                    raise ValueError(f"Circular nonlinear prerequisite chain at '{current}'.")
                predecessor = cases.get(current)
                if predecessor is None:
                    raise ValueError(f"Missing nonlinear prerequisite case: {current}")
                if predecessor.get("type") != "Nonlinear Static":
                    raise ValueError(f"Nonlinear prerequisite '{current}' must be Nonlinear Static.")
                chain.insert(0, current)
                current = ((predecessor.get("nl_params") or {}).get("continue_from_case")
                           or predecessor.get("continue_from_case"))
        safe_name = re.sub(r"[^\w.-]+", "_", name, flags=re.UNICODE).strip(" ._")[:70] or "case"
        selected.append({"name": name, "type": case["type"], "chain": chain,
                         "result_file": f"{index:03d}_{safe_name}_results.json"})
    return selected


def _conversion_warnings(model_data, source_root, cases):
    # Execute only the existing pure input-check method, extracted from its AST.
    # Loading OS_OP itself imports OpenSeesPy; export must not load/run a solver
    # and must also work on a computer that will install numerical packages later.
    source = source_root / "core/opensees_port/OS_OP.py"
    tree = ast.parse(source.read_bytes(), filename=str(source))
    converter_class = next(node for node in tree.body
                           if isinstance(node, ast.ClassDef) and node.name == "OpenCivilToOpenSees")
    check = next(node for node in converter_class.body
                 if isinstance(node, ast.FunctionDef) and node.name == "_check_unsupported_data")
    namespace = {}
    exec(compile(ast.Module(body=[check], type_ignores=[]), str(source), "exec"), namespace)
    from core.opensees_port.os_case_scope import case_patterns
    scope = set().union(*(case_patterns(model_data["load_cases"], case["name"]) for case in cases))
    probe = SimpleNamespace(d=model_data, unsupported=[], chain_patterns=scope,
                            load_patterns={item["name"]: item for item in model_data.get("load_patterns", [])})
    namespace[check.name](probe)
    warnings = list(probe.unsupported)
    if model_data.get("frame_hinges"):
        warnings.append("Native frame-hinge assignments are not used by the existing OpenSees frame converter.")
    return warnings


_README = """# OpenSees Python model export

Run from this folder or any other working directory:

    python run_opensees.py

The folder is portable. Keep run_opensees.py, model.json, manifest.json and the
runtime directory together. OpenCivil and its desktop GUI are not required.
Install the numerical dependencies from requirements.txt in your chosen Python
environment. Use an OpenSeesPy-supported Python/platform version; Windows
OpenSeesPy currently uses 64-bit Python 3.12. No packages are installed by export.

Optional commands:

    python run_opensees.py --list-cases
    python run_opensees.py --case "Cyclic"
    python run_opensees.py --output-dir "my_results"

The default run executes the selected cases in manifest order. Nonlinear
prerequisite cases are rebuilt in the same OpenSees domain by the original
runner. Results and chronological nonlinear history CSV files go to results/.
run_summary.json also distinguishes invalid_integration, invalid_equilibrium and
unsupported checks. OpenSees reads back the actual stations before analysis.
If a frame emits in-span signed HingeRadau weights, its result records the
overlap and all six signed weights in command order, just as in the desktop app.
The case results record the end assignment, SI inputs and unit-correct native
bond command, material commands, equilibrium receipt and native log filename.
A stopped
nonlinear analysis preserves its last converged results and returns a nonzero
exit status. Review the result warnings and failed_steps before using a curve.

model.json is the exported model snapshot in SI units. Its info.units setting
controls display columns in history CSVs. The engine is explicitly OpenSees.
runtime/ contains exact copies of the current converter, analysis runner and
local dependencies, including their existing offset/release/material/control
behavior. manifest.json records source SHA-256 hashes and selected cases.
This export does not analyze, remesh, or change the original OpenCivil model.

The export supports OpenSees Linear Static, Nonlinear Static, Modal and Buckling.
Buckling uses the case's load-pattern scale factors as a proportional elastic
reference load and reports critical load factors and mode shapes. Its solver
reports unsupported geometry and analysis errors during a run. Native-only or
currently unconverted objects retain the converter's limitations/warnings.
Exported code is a versioned snapshot. Export again to receive later changes.
"""


def export_opensees_package(model_data: dict, destination, case_names=None) -> dict:
    """Write a portable folder, preserving the input and all existing files."""
    if not isinstance(model_data, dict):
        raise TypeError("model_data must be a serialized model dictionary.")
    payload = copy.deepcopy(model_data)
    cases = _selected_cases(payload, case_names)
    source_engine = (payload.get("info") or {}).get("analysis_engine", "native")
    payload.setdefault("info", {})["analysis_engine"] = "opensees"
    # The preserved modal DataManager opens JSON with the platform text encoding.
    # ASCII escapes retain all Unicode values and work with Windows locales too.
    encoded_model = (json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    root = _source_root()
    sources = collect_runtime_source_files(root)
    warnings = _conversion_warnings(payload, root, cases)
    destination = Path(destination).expanduser().resolve()
    existed = destination.exists()
    if existed and (not destination.is_dir() or any(destination.iterdir())):
        raise FileExistsError("Choose a new or empty export folder; existing files are never overwritten.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{destination.name}.opensees-export-", dir=destination.parent))
    try:
        runtime = stage / "runtime"
        files = {}
        for source in sources:
            relative = source.relative_to(root)
            target = runtime / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            content = source.read_bytes()
            target.write_bytes(content)
            files[(Path("runtime") / relative).as_posix()] = hashlib.sha256(content).hexdigest()
        # Explicit local packages prevent an unrelated installed 'core' package
        # from taking precedence over namespace-package source directories.
        for directory in sorted({p.parent for p in runtime.rglob("*.py")}):
            parent = directory
            while parent != runtime:
                initializer = parent / "__init__.py"
                if not initializer.exists():
                    initializer.write_text('"""Bundled OpenCivil runtime package."""\n', encoding="utf-8")
                parent = parent.parent
        launcher = root / "core/opensees_port/python_export_runner.py"
        (stage / "run_opensees.py").write_bytes(launcher.read_bytes())
        (stage / "model.json").write_bytes(encoded_model)
        (stage / "README.md").write_text(_README, encoding="utf-8")
        (stage / "requirements.txt").write_text("numpy\nscipy\nopenseespy\n", encoding="utf-8")
        license_source = root / "LICENSE"
        if not license_source.is_file() and getattr(sys, "frozen", False):
            license_source = root.parent / "LICENSE"
        if license_source.is_file():
            (stage / "LICENSE").write_bytes(license_source.read_bytes())
        manifest = {"schema_version": 1, "entrypoint": "run_opensees.py", "model_file": "model.json",
                    "created_utc": datetime.now(timezone.utc).isoformat(),
                    "source_engine": source_engine, "engine": "opensees", "cases": cases,
                    "warnings": warnings, "runtime_files": files,
                    "model_sha256": hashlib.sha256(encoded_model).hexdigest()}
        (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if existed:
            destination.rmdir()  # Still must be empty: a concurrent file prevents replacement.
        stage.rename(destination)
        return manifest
    finally:
        if stage.exists():
            # Only this function's freshly allocated sibling staging directory.
            if stage.parent != destination.parent or not stage.name.startswith(f".{destination.name}.opensees-export-"):
                raise RuntimeError("Unexpected OpenSees export staging path.")
            shutil.rmtree(stage)
            if existed and not destination.exists():
                destination.mkdir()
