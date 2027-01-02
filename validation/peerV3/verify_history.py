"""One equal-cover control; compare full chronological grid and strip histories."""
import copy
import json
import math
from pathlib import Path
import tempfile

from validation.peerV3.prepare_specimen import prepare, HERE
from validation.peerV3.runtime import require_runtime
from validation.peerV3.run_specimen import execute
from validation.peerV3.metrics import match_targets, cycle_work, reference_si
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from core.opensees_port.os_fiber_mesh import element_local_axes


def compare_history(sid=3, concrete="Concrete02", steel="Steel02"):
    require_runtime()
    parent = HERE / "_verification"
    parent.mkdir(exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix=f"control_{sid}_", dir=parent))
    prepared = prepare(sid, dest)
    data = json.loads(Path(prepared["baseline_model_path"]).read_text(encoding="utf8"))
    r = data["sections"][0]["reinforcement"]
    assert r.pop("clear_cover_local3") == r["clear_cover"]  # use legacy shared cover for both
    data["materials"][0]["nonlinear"]["os_concrete_model"] = concrete
    data["materials"][1]["nonlinear"]["os_steel_model"] = steel
    u, fe = reference_si(data)
    forces, runs = {}, {}
    for mode in ("grid", "uniaxial"):
        model = copy.deepcopy(data)
        for case in model["load_cases"]:
            case["opensees"]["fiber_mesh_mode"] = mode
        case = model["load_cases"][-1]["opensees"]
        builder = NonlinearSectionBuilder(model, fiber_mesh_mode=mode, fiber_size_ratio=case["fiber_size_ratio"])
        mesh = builder.mesh_summary("PEER_section", element_local_axes((0,0,0), (0,0,1)))
        path = dest / (mode + ".mf")
        path.write_text(json.dumps(model, allow_nan=False), encoding="utf8")
        metric = execute(path)
        row = runs[mode] = {k: metric.get(k) for k in ("complete", "coverage", "matched_points", "closed_cycles",
              "curve_error", "energy_error", "model_energy_J", "wall_seconds", "outcome", "reason")}
        row["planned_fibers"] = mesh["fiber_count"]
        assert metric["complete"] and metric["coverage"] == 1 and metric["energy_scorable"], row
        info = json.loads(path.with_name(mode + "_Cyclic_results.json").read_text(encoding="utf8"))["info"]
        hist = info["opensees_history"]
        forces[mode] = match_targets(u, hist["u_m"], hist["V_N"])
        row["fiber_elements"] = info["fiber_elements"]
        assert row["fiber_elements"] == len(model["elements"])
        row["force_extrema_N"] = [min(forces[mode]), max(forces[mode])]
    diff = [a-b for a,b in zip(forces["grid"], forces["uniaxial"])]
    peak = max(map(abs, forces["grid"]))
    energies = [[c["area_J"] for c in cycle_work(u, forces[m])["cycles"]] for m in runs]
    delta_E = sum(abs(a-b) for a,b in zip(*energies)) / sum(energies[0])
    delta_F = math.sqrt(sum(d*d for d in diff)/len(diff)) / peak
    assert delta_F < .001 and delta_E < .001, (delta_F, delta_E)
    return {"specimen_id":sid, "concrete":concrete, "steel":steel, "artifacts":dest.relative_to(HERE).as_posix(), "targets":len(u),
            "active_dofs":data["info"]["active_dofs"], "runs":runs, "per_loop_areas_J":dict(zip(runs, energies)),
            "max_abs_force_difference_N":max(map(abs,diff)), "force_RMSE_over_grid_peak":delta_F,
            "sum_abs_loop_differences_over_grid_area":delta_E}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", type=int, default=3, choices=(186, 3, 2, 72, 94))
    parser.add_argument("--concrete", choices=("Concrete04", "Concrete01", "Concrete02", "Concrete07"), default="Concrete02")
    parser.add_argument("--steel", choices=("ReinforcingSteel", "Steel02"), default="Steel02")
    args = parser.parse_args()
    print(json.dumps(compare_history(args.id, args.concrete, args.steel), indent=2, allow_nan=False))
