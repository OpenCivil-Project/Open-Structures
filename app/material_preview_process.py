"""Native material preview entry point; never imported to execute in the UI process.

The parent supplies a JSON request and receives one atomic JSON result. Files
also work in a frozen windowed executable with no standard streams.
"""

import json
import math
import os
import sys


def _prepare_process():
    if not getattr(sys, "frozen", False):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
    if sys.platform == "win32":
        try:
            import ctypes
            # Keep native failures inside the child without a Windows crash popup.
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)
        except Exception:
            pass
    stream = None
    if sys.stdout is None or sys.stderr is None:
        stream = open(os.devnull, "w")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def execute_preview(payload):
    """Run exactly the existing emitter and strain-controlled material driver."""
    from core.opensees_port import os_materials as osm

    kind, name = payload["kind"], payload["name"]
    context, user = payload["ctx"], payload["user"]
    rupture = bool(payload.get("rupture", False))

    def emit(ops, tag):
        if rupture:
            osm.emit_material(ops, kind, name, tag + 10, context, user,
                              True, next_tag=lambda: tag)
        else:
            osm.emit_material(ops, kind, name, tag, context, user)

    results = []
    for history in payload["histories"]:
        if not history or not all(math.isfinite(float(value)) for value in history):
            raise ValueError("The preview strain history must contain finite values.")
        strains, stresses, converged = osm.run_uniaxial(emit, history)
        if len(strains) != len(stresses) or not strains:
            raise ValueError("OpenSees returned an incomplete material response.")
        if not all(math.isfinite(float(value)) for values in (strains, stresses) for value in values):
            raise ValueError("OpenSees returned non-finite strain or stress. Check this material's parameters.")
        results.append({"strain": strains, "stress": stresses, "converged": bool(converged)})
    return results


def main(argv=None):
    _prepare_process()
    argv = list(sys.argv if argv is None else argv)
    payload_path, result_path = argv[-2:]
    try:
        with open(payload_path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        response = {"ok": True, "results": execute_preview(payload)}
    except Exception as exc:
        response = {"ok": False, "error": str(exc) or type(exc).__name__,
                    "error_type": type(exc).__name__}
    temporary = result_path + ".writing"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(response, handle, allow_nan=False)
    os.replace(temporary, result_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
