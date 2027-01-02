"""C5-00N integration diagnostic. No campaign dispatch and no material search."""
import argparse
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

from validation.peerV3.run_specimen import execute, fingerprint, write_json
from validation.peerV3.runtime import HERE, ROOT, digest, require_runtime
from validation.peerV3.metrics import reference_si

OLD = HERE / "_verification" / "feature_pilot_20261127"
FIELDS = ("fallback_source", "fallback_shared_width_cover", "default_source")


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def quadrature(model):
    """Ask the constructed OpenSees element itself; no analysis is performed."""
    sys.path.insert(0, str(ROOT / "core" / "solver" / "linear_static"))
    from core.opensees_port.OS_OP import OpenCivilToOpenSees
    import openseespy.opensees as ops
    cyclic = next(c for c in model["load_cases"] if c["name"] == "Cyclic")
    k = cyclic["opensees"]
    radau = k["integration"] == "HingeRadau"
    assert cyclic["geom_nonlin"] == "Large Displacements"
    cv = OpenCivilToOpenSees(model)
    try:
        cv.enable_nonlinear("Corotational",k["fiber_size_ratio"],k["n_int_pts"],
            hinge="radau" if radau else "lobatto", hinge_lp=(k["hinge_length"] or None) if radau else None,
            bar_slip=k["bar_slip"],shear_spring=k["shear_spring"],fiber_mesh_mode=k["fiber_mesh_mode"],
            strip_bending_depth=k["strip_bending_depth"])
        cv.build_model()
        assert len(model["elements"]) == len(cv.nl_elements) == 1
        e = model["elements"][0]["id"]
        h = getattr(cv._nl_builder, "hinge_lengths", {}).get(e)
        return dict(rule=k["integration"],hinge_lengths_m=h,
                    points_m=ops.eleResponse(e,"integrationPoints"),weights_m=ops.eleResponse(e,"integrationWeights"))
    finally:
        ops.wipe()


def main(dest):
    require_runtime()
    if dest.parent.resolve() != (HERE / "_verification").resolve():
        raise ValueError("Choose a fresh directory under peerV3/_verification")
    state = HERE / "campaign_state.json"
    state_hash = digest(state)
    dest.mkdir(exist_ok=False)
    plan = read(OLD / "plan.json")
    jobs = []
    facts = {"campaign_state_before":state_hash, "old_pilot_quadrature":{}, "comparisons":{}}
    for sid in plan["ids"]:
        old = OLD / f"{sid:03d}" / "fixed_source.mf"
        facts["old_pilot_quadrature"][sid] = quadrature(read(old))
    for name in FIELDS:
        old = OLD / "181" / (name+".mf")
        recipe = name.split("_")[0]
        assert digest(old) == next(r["sha256"] for r in plan["scheduled"]["181"][recipe] if r["model"] == "181/"+old.name)
        prev = read(old); model = copy.deepcopy(prev)
        for case in model["load_cases"]:
            assert case["opensees"]["integration"] == "HingeRadau" and case["opensees"]["n_int_pts"] == 5
            case["opensees"]["integration"] = "Lobatto"
        # Prove that reverting these two flags recovers the entire original input.
        check = copy.deepcopy(model)
        for case in check["load_cases"]:
            case["opensees"]["integration"] = "HingeRadau"
        assert check == prev
        assert fingerprint(model)[1] == fingerprint(prev)[1] and reference_si(model) == reference_si(prev)
        live = quadrature(model)
        assert len(live["weights_m"])==5 and min(live["weights_m"])>0
        assert min(live["points_m"]) >= 0 and max(live["points_m"]) <= .61 + 1e-12
        assert abs(sum(live["weights_m"]) - .61)<1e-12
        statement = {"purpose":"Paired integration diagnostic, not a campaign specimen or selected fit.",
            "comparison":name,"historical_model":old.relative_to(ROOT).as_posix(),
            "historical_sha256":digest(old),"changes":"AXIAL and Cyclic integration=5-point Lobatto; all physical and material inputs held fixed",
            "actual_integration":live,"original_campaign_assumptions":"Any historical run descriptions in the source metadata refer to the original model."}
        for pv in (model["peer_v3"],model["peer_validation"]["peer_v3"]):
            pv["integration_diagnostic"] = copy.deepcopy(statement)
        if name == "default_source":
            pv = model["peer_validation"]
            pv["trial_parameters"]["integration"]="Lobatto"
            pv["resolved_model_parameters"].update(integration="Lobatto",active_gauss_count=5)
            pv["resolved_model_parameters"].pop("hinge_lengths_m",None)
            pv["inactive_parameters"]=[n for n in pv["inactive_parameters"] if not n.startswith("n_int_pts:")]
            pv["inactive_parameters"].append("hinge_length: Lobatto has no end-hinge rule")
        path = dest / (name+"_lobatto5.mf")
        write_json(path,model)
        facts["comparisons"][name] = {**statement,"diagnostic_sha256":digest(path),"model":path.name}
        jobs.append((name,path))
    write_json(dest / "plan.json",facts)
    def one(job):
        name,path = job
        m = execute(path)
        print(name, m["outcome"], m.get("curve_error"), m.get("energy_error"), flush=True)
        return name, {k:m.get(k) for k in ("outcome","matched_points","closed_cycles","curve_error","energy_error","failed_steps",
                                             "validity","relaxed_steps","warnings","review_required","wall_seconds","reason")}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(pool.map(one,jobs))
    assert digest(state)==state_hash
    write_json(dest/"results.json",dict(comparisons=results,campaign_state_unchanged=True))


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    main(parser.parse_args().output.resolve())
