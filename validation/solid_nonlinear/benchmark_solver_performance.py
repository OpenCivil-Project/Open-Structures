"""Non-gating timings and explicit frozen-original-fixture generation.

Run from the repository root using the existing build interpreter. Initial
fixtures can only be recorded before performance source changes; the additional
real-mesh oracle loads the immutable original Newton module from Git.
"""

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import sys
import gc
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/"tests"))

from solid_performance_support import (
    assembly_case, median_seconds, record_original_fixtures, scalar_assemble,
    short_run, short_run_solver, contained_bars, source_provenance, CONCRETE,
    FIXTURE_DIR, scalar_method_digests,
)
from solid_performance_real_support import (
    CONFIGURATIONS, load_real_mesh, make_real_solver, meshed_real_beam,
    original_solver_module, record_real_original_fixture,
)
from solid_test_support import block_mesh
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver


def original_short_run():
    solver, reference, control = short_run_solver(False)
    module = original_solver_module()
    original = module.NonlinearSolidSolver(solver.dm, quadrature="keast14",
        options=module.NewtonOptions(**asdict(solver.options)),
        reinforcement=contained_bars(solver.dm, 1), geometric_nonlinearity=True)
    return original.solve_displacement_control(reference, control, 2e-5, load_factors=[.2,.6,1.])


def timing_row(solver, u, repeats=5, large=False):
    element, dofs = solver.elements[0], solver.dofs[0]
    element_time = averaged_call_seconds(lambda: element.evaluate(u[dofs]), repeats)
    trial_method = getattr(element, "evaluate_trial", element.evaluate)
    trial_time = averaged_call_seconds(lambda: trial_method(u[dofs]), repeats)
    batch_method = getattr(element, "evaluate_batch_trial", trial_method)
    material_batch_time = averaged_call_seconds(lambda: batch_method(u[dofs]), repeats)
    # Large assemblies have no discarded warmup: avoid doubling an expensive
    # original-code run solely for timing. Every measured call is complete.
    warmup = 0 if large else 1
    scalar_time = median_seconds(lambda: scalar_assemble(solver, u), repeats, warmup)
    selected_time = median_seconds(lambda: solver.assemble(u), repeats, warmup)
    return dict(elements=len(solver.elements), dofs=solver.total_dofs,
                embedded_segments=len(solver.bars), repeats=repeats,
                scalar_element_ms=element_time*1000, trial_element_ms=trial_time*1000,
                material_batch_element_ms=material_batch_time*1000,
                scalar_assembly_ms=scalar_time*1000, selected_assembly_ms=selected_time*1000,
                original_seconds_per_assemble=scalar_time, selected_seconds_per_assemble=selected_time,
                original_assembly_ms_per_element=scalar_time*1000/len(solver.elements),
                selected_assembly_ms_per_element=selected_time*1000/len(solver.elements),
                assembly_speedup=scalar_time/selected_time,
                assembly_speedup_basis="cumulative preserved original scalar assembly time / selected path time in this same measurement; not an incremental stage ratio")


def averaged_call_seconds(function, repeats=5, target_seconds=.1):
    """Each timing sample averages enough calls to span roughly0.1seconds."""
    started=time.perf_counter(); function(); first=time.perf_counter()-started
    calls=max(1,int(np.ceil(target_seconds/max(first,1e-6))))
    def sample():
        for _ in range(calls):
            function()
    return median_seconds(sample,repeats,warmup=0)/calls


def numeric_values(value):
    if isinstance(value,dict):
        return [number for key in sorted(value) for number in numeric_values(value[key])]
    if isinstance(value,(list,tuple)):
        return [number for item in value for number in numeric_values(item)]
    if isinstance(value,np.ndarray):
        return value.astype(float).ravel().tolist()
    if isinstance(value,(int,float,np.integer,np.floating)):
        return [float(value)]
    return []


def relative_norm(actual,expected):
    a,b=np.array(numeric_values(actual)),np.array(numeric_values(expected))
    if a.shape!=b.shape:
        raise ValueError("Equivalence report numerical field shapes differ")
    difference=float(np.linalg.norm(a-b)); scale=float(np.linalg.norm(b))
    return difference/scale if scale else (0. if difference==0. else float("inf"))


def equivalence_report():
    frozen=json.loads((FIXTURE_DIR/"original_records.json").read_text(encoding="utf-8"))
    comparisons={}
    maxima={field:0. for field in ("stiffness","internal_force","trial_states","bar_trial_states")}
    with np.load(FIXTURE_DIR/"original_arrays.npz",allow_pickle=False) as arrays:
        for curved in (False,True):
            for geometric in (False,True):
                for damaged in (False,True):
                    name=f"{'curved' if curved else 'straight'}_{'tl' if geometric else 'small'}_{'damaged' if damaged else 'virgin'}"
                    solver,u=assembly_case(curved,geometric,damaged)
                    stiffness,force,responses,bars=solver.assemble(u)
                    values=dict(stiffness=relative_norm(stiffness.toarray(),arrays[name+"_stiffness"]),
                                internal_force=relative_norm(force,arrays[name+"_force"]),
                                trial_states=relative_norm([r.trial_states for r in responses],frozen["assemblies"][name]["trial_states"]),
                                bar_trial_states=relative_norm([r.trial_states for r in bars],frozen["assemblies"][name]["bar_trial_states"]))
                    comparisons[name]=values
                    maxima={field:max(value,values[field]) for field,value in maxima.items()}
    solver,result=short_run(False)
    expected=frozen["runs"]["line_search_False"]
    final={field:relative_norm(getattr(result,field),expected[field])
           for field in ("displacements","reactions","load_factor")}
    counts=dict(original_iterations=[step["iterations"] for step in expected["steps"]],
                selected_iterations=[step["iterations"] for step in result.steps],
                original_accepted_steps=len(expected["steps"]),selected_accepted_steps=len(result.steps),
                original_rejected_attempts=len(expected["failed_attempts"]),selected_rejected_attempts=len(solver.failed_attempts))
    return dict(original_revision=frozen["provenance"]["original_revision"],
                scalar_method_bodies_unchanged=scalar_method_digests()==frozen["provenance"]["scalar_method_ast_sha256"],
                cases=comparisons,maximum_relative_norm_differences=maxima,
                short_run_final_relative_norm_differences=final,short_run_counts=counts)


def synthetic_mesh(target_elements):
    # Six conforming tetrahedra per structured block, shared midsides retained.
    # The requested approximately5000-element workload has4998elements.
    divisions = max(1, int(target_elements)//6)
    dm = block_mesh((divisions,1,1), (divisions*.15,.3,.6), material=CONCRETE)
    coords = np.array([node["coords"] for node in dm.nodes])
    gradient = np.array([[1.7e-4, 2e-5, -3e-5], [1e-5,-8e-5,2e-5], [4e-5,1e-5,1.1e-4]])
    return dm, (coords @ gradient.T).ravel()


def large_workload_timings(report, args):
    if args.large_synthetic:
        dm, u = synthetic_mesh(args.synthetic_elements)
        report["large_synthetic"] = {}
        for name, geometric, quadrature in CONFIGURATIONS:
            print(f"Timing synthetic {len(dm.elements)}-element {name}", flush=True)
            started=time.perf_counter()
            solver = NonlinearSolidSolver(dm, quadrature=quadrature, geometric_nonlinearity=geometric,
                                          reinforcement=[])
            setup_seconds=time.perf_counter()-started
            row=timing_row(solver, u, args.large_repeats, large=True)
            row["setup_seconds"] = setup_seconds
            report["large_synthetic"][name] = row
            print(json.dumps({name:row}, indent=2), flush=True)
            del solver; gc.collect()
        del dm, u; gc.collect()
    if args.real_beam:
        if args.remesh_real:
            dm, setup, arrays = meshed_real_beam(args.real_mesh_size)
            mesh_kind="fresh_gmsh"
        else:
            dm, setup, arrays=load_real_mesh(); mesh_kind="frozen_actual_gmsh_snapshot"
        coords=np.array([node["coords"] for node in dm.nodes])
        gradient=np.array([[1.7e-4,2e-5,-3e-5],[1e-5,-8e-5,2e-5],[4e-5,1e-5,1.1e-4]])
        u=np.zeros(dm.total_dofs); u[:len(coords)*3]=(coords @ gradient.T).ravel()
        report["real_beam"] = dict(source=setup["source"],source_sha256=setup["source_sha256"],
                                    mesh_size=setup["mesh_size"],mesh_kind=mesh_kind,timings={})
        for name,geometric,quadrature in CONFIGURATIONS:
            print(f"Timing actual beam {len(dm.elements)}-element {name}",flush=True)
            started=time.perf_counter()
            solver=make_real_solver(dm,setup,geometric,quadrature)
            setup_seconds=time.perf_counter()-started
            row=timing_row(solver,u,args.large_repeats,large=True)
            row["setup_seconds"]=setup_seconds
            report["real_beam"]["timings"][name]=row
            print(json.dumps({name:row},indent=2),flush=True)
            del solver;gc.collect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-goldens", action="store_true")
    parser.add_argument("--record-real-golden", action="store_true")
    parser.add_argument("--equivalence", action="store_true")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--large-synthetic", action="store_true")
    parser.add_argument("--synthetic-elements", type=int, default=5000)
    parser.add_argument("--large-repeats", type=int, default=1)
    parser.add_argument("--real-beam", action="store_true")
    parser.add_argument("--remesh-real", action="store_true")
    parser.add_argument("--real-mesh-size", type=float, default=.6)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    for name in ("repeats", "large_repeats"):
        if getattr(args,name)<1:
            parser.error("--"+name.replace("_","-")+" must be positive")
    if args.synthetic_elements<6:
        parser.error("--synthetic-elements must request at least one six-Tet10 block")
    if not math.isfinite(args.real_mesh_size) or args.real_mesh_size<=0:
        parser.error("--real-mesh-size must be finite and positive")
    if args.record_goldens:
        print(json.dumps(record_original_fixtures(), indent=2), flush=True)
        return
    if args.record_real_golden:
        print(json.dumps(record_real_original_fixture(),indent=2),flush=True)
        return
    report = dict(provenance=source_provenance(), workload="six-Tet10 curved damaged concrete with two embedded steel segments",
                  timing_method="Median samples; element samples average calls for roughly0.1seconds each. Large assembly samples execute complete calls with no discarded warmup. No thread or numerical settings changed.",
                  speedup_basis="Cumulative speedups divide original scalar assembly or immutable-original Newton-driver time by selected-path time, measured side by side. Incremental ratios are separately labelled when reporting consecutive stage JSON files.",
                  timings={})
    for name,geometric,quadrature in (*CONFIGURATIONS,("small_strain_keast14",False,"keast14")):
        solver,u=assembly_case(curved=True,geometric=geometric,damaged=True,quadrature=quadrature)
        report["timings"][name]=timing_row(solver,u,args.repeats)
    report["timings"]["short_displacement_control"] = {
        "selected_seconds": median_seconds(lambda: short_run(False), args.repeats),
        "scalar_assembly_seconds": median_seconds(lambda: short_run(False, scalar=True), args.repeats),
        "original_seconds":median_seconds(original_short_run,args.repeats),
    }
    large_workload_timings(report,args)
    if args.equivalence:
        report["equivalence"]=equivalence_report()
    text = json.dumps(report, indent=2)
    print(text, flush=True)
    if args.output:
        args.output.write_text(text+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
