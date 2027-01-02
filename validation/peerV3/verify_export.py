"""Exercise the real portable OpenSees export on the two new reinforcement cases."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from core.opensees_port.python_export import export_opensees_package
from validation.peerV3.prepare_specimen import HERE, _folder, _manifest_row
from validation.peerV3.runtime import digest, require_runtime


def verify():
    require_runtime()
    rows = []
    with TemporaryDirectory() as tmp:
        outside = Path(tmp)
        for sid in (175, 18):
            baseline = _folder(_manifest_row(sid)) / "baseline.mf"
            model = json.loads(baseline.read_text(encoding="utf8"))
            # Verification copy ONLY: axial preload then six small cyclic targets
            # through the full reversible table, covering the two changed routes.
            model["materials"][0]["nonlinear"]["os_concrete_model"] = "ConfinementEnvelope"
            targets = [0.00005, 0.0001, 0., -0.00005, -0.0001, 0.]
            cyclic = next(c for c in model["load_cases"] if c["name"] == "Cyclic")
            cyclic["opensees"]["disp_history"] = targets
            cyclic["nl_params"]["disp_control_magnitude"] = max(targets)
            package, output = outside / f"package_{sid}", outside / f"output_{sid}"
            export_opensees_package(model, package, ["Cyclic"])
            saved = json.loads((package / "model.json").read_text(encoding="utf8"))
            assert saved["sections"] == model["sections"] and saved["materials"] == model["materials"]
            assert saved["load_cases"] == model["load_cases"] and saved["info"] == model["info"]
            child = subprocess.run([sys.executable,"-I","-B",str(package/"run_opensees.py"),"--case","Cyclic",
                                    "--output-dir",str(output)],cwd=outside, env=dict(os.environ,PYTHONPATH=""),
                                   stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=90)
            log = child.stdout.decode("utf8",errors="replace")
            if child.returncode:
                raise RuntimeError(log[-2400:])
            result = next(output.rglob("*results.json"))
            info = json.loads(result.read_text(encoding="utf8"))["info"]
            assert not info.get("failed_steps") and not info.get("warnings") and info["fiber_elements"] == 1, info.get("warnings")
            from validation.peerV3.metrics import match_targets
            hist = info["opensees_history"]
            forces = match_targets(targets, hist["u_m"], hist["V_N"])
            assert len(forces) == len(targets) and min(forces) < 0 < max(forces)
            r = saved["sections"][0]["reinforcement"]
            rows.append({"id":sid,"baseline_sha256":digest(baseline),"exported_model_sha256":digest(package/"model.json"),
                         "concrete_law":"ConfinementEnvelope","covers_m":[r["clear_cover"],r["clear_cover_local3"]],
                         "layout":r["tie_layout"],"calculator":saved["materials"][0]["nonlinear"]["os_confinement_model"],
                         "fiber_elements":info["fiber_elements"],"failed_steps":info.get("failed_steps",[]),
                         "verification_targets_m":targets,"forces_N":forces})
    return rows


if __name__ == "__main__":
    from validation.peerV3.artifacts import _write_json
    rows = verify()
    _write_json(HERE / "reports" / "portable_export.json", rows)
    print(json.dumps(rows, indent=2))
