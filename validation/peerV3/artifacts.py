"""Write immutable source copies and preparation artifacts."""
import math
import json
import hashlib
from pathlib import Path

def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value) -> None:
    # Raw target tables can contain tens of thousands of pairs. Keep the
    # ordinary .mf JSON compact; keep audit records human-readable.
    options = {"separators": (",", ":")} if path.suffix == ".mf" else {"indent": 2}
    encoded = (json.dumps(value, **options, ensure_ascii=(path.suffix.lower() == ".mf"), allow_nan=False) + "\n").encode("utf-8")
    if path.exists():
        if path.read_bytes() != encoded:
            raise FileExistsError(f"Refusing to overwrite a different prepared artifact: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)


def _copy_exact(source: Path, target: Path) -> None:
    payload = source.read_bytes()
    if target.exists():
        if target.read_bytes() != payload:
            raise FileExistsError(f"Refusing to overwrite a different source copy: {target}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)


def _equal(actual, expected, label: str) -> dict:
    passed = math.isclose(float(actual), float(expected), rel_tol=1e-10, abs_tol=1e-14)
    if not passed:
        raise ValueError(f"Source/model mismatch for {label}: {actual!r} versus {expected!r}")
    return {"quantity": label, "model_value": actual, "source_value": expected, "matches": True}
