"""OpenCivil's existing nonlinear converter/solver; retain only curve and metrics."""
import argparse
import csv
import json
import os
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
sys.path.insert(0, str(REPOSITORY))
sys.path.insert(0, str(REPOSITORY / "core" / "solver" / "linear_static"))


def run(model_path):
    path = Path(model_path).resolve()
    if not path.is_relative_to(PEER) or path.parent.name != "trials":
        raise ValueError("Only validation/peer specimen model/trials files may run")
    metrics_path = path.with_name(path.stem + "_compact_metrics.json")
    curve_path = path.with_name(path.stem + "_curve.csv")
    if metrics_path.exists() or curve_path.exists():
        raise FileExistsError("Existing trial outputs are protected")
    started = time.monotonic()
    metrics = {"model": path.name, "complete": False, "output_mode": "curve_and_metrics_only"}
    messages = []
    stdout_fd, stderr_fd = os.dup(1), os.dup(2)
    sys.stdout.flush()
    sys.stderr.flush()
    with open(os.devnull, "w") as discarded_native_output:
        os.dup2(discarded_native_output.fileno(), 1)
        os.dup2(discarded_native_output.fileno(), 2)
        try:
            from core.opensees_port.OS_OP import OpenCivilToOpenSees
            from peer_metrics_v2 import compare
            data = json.loads(path.read_text(encoding="utf-8"))
            cases = {case["name"]: case for case in data["load_cases"]}
            chain = []
            current = "Cyclic"
            while current:
                if current in chain:
                    raise ValueError("Circular case continuation")
                chain.insert(0, current)
                current = (cases[current].get("nl_params") or {}).get("continue_from_case")
            rank = {"None": 0, "P-Delta": 1, "Large Displacements": 2}
            geometry = ["Linear", "PDelta", "Corotational"][max(rank.get(cases[case].get("geom_nonlin", "None"), 0) for case in chain)]
            block = dict(OpenCivilToOpenSees.NL_DEFAULT_BLOCK)
            block.update(cases["Cyclic"].get("opensees") or {})
            radau = str(block.get("integration", "Lobatto")).lower().startswith("hinge")
            hinge_length = float(block.get("hinge_length") or 0)
            converter = OpenCivilToOpenSees(data)
            converter.enable_nonlinear(
                geometry, block["fiber_size_ratio"], block["n_int_pts"],
                hinge="radau" if radau else "lobatto",
                hinge_lp=hinge_length if radau and hinge_length > 0 else None,
                bar_slip=bool(block.get("bar_slip", False)),
                shear_spring=block.get("shear_spring") or None,
                slip_concrete=block.get("slip_concrete", "stiff"),
                slip_R=float(block.get("slip_R", 0.5)), slip_b=float(block.get("slip_b", 0.3)),
                slip_sy_mult=float(block.get("slip_sy_mult", 1)), slip_su_mult=float(block.get("slip_su_mult", 35)),
            )
            converter.build_model()
            def progress(message, percent):
                text = str(message)
                if any(word in text.lower() for word in ("failed", "stopped", "warning", "[!]")) and len(messages) < 20:
                    messages.append(text[:500])
            info = converter.run_nonlinear_static_chain(chain, progress, want_states=False)
            history = info.get("history") or {}
            control_dof = info.get("control_dof", 1)
            u = history.get("u", [])
            bases = history.get("base", [])
            shear = [-base[control_dof - 1] for base in bases]
            validation = data["peer_validation"]
            nodes_by_id = {node["id"]: node for node in data["nodes"]}
            control_node = nodes_by_id[int(cases["Cyclic"]["nl_params"]["disp_control_node_id"])]
            support_node = nodes_by_id[1]
            support = [float(support_node[axis]) for axis in ("x", "y", "z")]
            length = sum((float(control_node[axis]) - float(support_node[axis])) ** 2 for axis in ("x", "y", "z")) ** 0.5
            # Shift aggregate moments from global origin to the specimen support.
            support_bases = []
            for base in bases:
                corrected = list(base)
                rx, ry, rz = support
                fx, fy, fz = base[:3]
                corrected[3] -= ry * fz - rz * fy
                corrected[4] -= rz * fx - rx * fz
                corrected[5] -= rx * fy - ry * fx
                support_bases.append(corrected)
            metrics["material_warnings"] = list(getattr(converter._nl_builder, "warnings", []))
            metrics["monitor_warnings"] = list(getattr(info.get("monitor"), "warnings", []))
            metrics["equivalent_length_m"] = length
            observable = validation["p_delta_source"]
            forces = [-base[4] / length for base in support_bases] if observable == "Feff provided" else shear
            if u:
                with curve_path.open("x", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(["u_m", "comparison_force_N", "base_shear_N"])
                    writer.writerows(zip(u, forces, shear))
            compact_result = {"info": {
                "failed_steps": [info["failed"]] if info.get("failed") else [],
                "warnings": list(converter.unsupported),
                "relaxed_steps": info.get("relaxed_steps", []),
                "steps_accepted": info.get("steps"),
                "opensees_history": {"u_m": u, "V_N": shear, "base_reaction": support_bases},
            }}
            curve = data["reference_curves"][0]
            metrics.update(compare([x * 1e-3 for x in curve["raw_x"]], [f * 1e3 for f in curve["raw_y"]], compact_result, observable, length))
            metrics["complete"] = True
        except Exception as exc:
            metrics["reason"] = type(exc).__name__ + ": " + str(exc)
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(stdout_fd, 1)
            os.dup2(stderr_fd, 2)
            os.close(stdout_fd)
            os.close(stderr_fd)
    metrics["elapsed_seconds"] = time.monotonic() - started
    if messages:
        metrics["solver_messages"] = messages
    with metrics_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(metrics, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps(metrics), flush=True)
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    run(args.model)
