"""Deterministic scalar oracles and workloads for the solid performance refactor.

Fixture generation is deliberately separate from tests. Production ``evaluate``
methods are the scalar reference, even when ``assemble`` selects an optimized path.
"""

from copy import deepcopy
from dataclasses import asdict
import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace

import numpy as np
from scipy.sparse import coo_matrix

from core.solver.solid_elements.materials import ConcreteDamage3D, UniaxialSteel
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, NewtonOptions
from core.solver.solid_elements.solid_result_io import _json_value
from core.solver.solid_elements.tet10 import shape_functions
from solid_test_support import block_mesh
from test_solid_nonlinear import make_dm, straight_tet


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "solid_performance"
ORIGINAL_REVISION = "ab4567432a7b4ebab83052c32eeba4da01768c00"
ORIGINAL_SOURCES = (
    "core/solver/solid_elements/materials.py",
    "core/solver/solid_elements/nonlinear_element.py",
    "core/solver/solid_elements/total_lagrangian.py",
    "core/solver/solid_elements/embedded_reinforcement.py",
    "core/solver/solid_elements/nonlinear_solver.py",
    "core/solver/solid_elements/tet10.py",
)
ORIGINAL_METHODS = {
    "ConcreteDamage3D.integrate": ORIGINAL_SOURCES[0],
    "J2Steel3D.integrate": ORIGINAL_SOURCES[0],
    "NonlinearTet10.evaluate": ORIGINAL_SOURCES[1],
    "TotalLagrangianTet10.evaluate": ORIGINAL_SOURCES[2],
    "EmbeddedBarSegment.evaluate": ORIGINAL_SOURCES[3],
}
CONCRETE = dict(E=32e9, nu=.2, solid_model="concrete_damage",
                ft=3e6, fc=30e6, Gf=100., Gc=15000.)


def git_executable():
    executable = shutil.which("git")
    if executable is not None:
        return executable
    # Escalated Windows Python may receive a smaller PATH than PowerShell.
    candidate = Path(os.environ.get("ProgramFiles", "C:/Program Files"))/"Git"/"cmd"/"git.exe"
    if candidate.is_file():
        return str(candidate)
    raise FileNotFoundError("Git executable is required to read the frozen original solver revision")


def concrete_material():
    return ConcreteDamage3D(32e9, .2, 3e6, 30e6, 100., 15000.)


def curved_map(position):
    x, y, z = position
    return np.array([x + .09*y*z, y + .08*x*z, z + .10*x*y])


def contained_bars(dm, count=2):
    bars = []
    for number, element in enumerate(dm.elements[:count]):
        # Natural coordinates are comfortably inside affine and curved hosts.
        start = shape_functions(np.array([.17, .18, .16])) @ element["coords"]
        end = shape_functions(np.array([.43, .18, .16])) @ element["coords"]
        bars.append(dict(id=f"oracle-{number}", host_element_id=element["id"],
                         start=start, end=end, area=2e-4,
                         material=UniaxialSteel(200e9, 400e6, 2e9)))
    return bars


def scalar_assemble(solver, displacement):
    """Original assembly algorithm, explicitly invoking preserved scalar APIs."""
    u = np.asarray(displacement, dtype=float)
    if u.shape != (solver.total_dofs,) or not np.all(np.isfinite(u)):
        raise ValueError("Solid displacement must be a finite global DOF vector")
    responses = [element.evaluate(u[dofs])
                 for element, dofs in zip(solver.elements, solver.dofs)]
    local_stiffness = np.stack([response.stiffness for response in responses])
    force = np.zeros(solver.total_dofs)
    for dofs, response in zip(solver.dofs, responses):
        np.add.at(force, dofs, response.internal_force)
    bar_responses = []
    for index, bar in solver.bars:
        response = bar.evaluate(u[solver.dofs[index]])
        local_stiffness[index] += response.stiffness
        np.add.at(force, solver.dofs[index], response.internal_force)
        bar_responses.append(response)
    stiffness = coo_matrix((local_stiffness.ravel(), (solver.rows, solver.cols)),
                           shape=(solver.total_dofs, solver.total_dofs)).tocsc() + solver.penalty
    force += solver.penalty @ u
    return stiffness, force, responses, bar_responses


def assembly_case(curved=False, geometric=False, damaged=False, quadrature="keast14"):
    dm = block_mesh((1, 1, 1), (.3, .25, .2), material=CONCRETE,
                    coordinate_map=curved_map if curved else None)
    solver = NonlinearSolidSolver(dm, quadrature=quadrature,
                                  reinforcement=contained_bars(dm),
                                  geometric_nonlinearity=geometric)
    rng = np.random.default_rng(6871)
    u = rng.normal(0., 1.4e-5, solver.total_dofs)
    if damaged:
        preload = 1.8*u
        _, _, responses, bars = scalar_assemble(solver, preload)
        for element, response in zip(solver.elements, responses):
            element.commit(response)
        for (_, bar), response in zip(solver.bars, bars):
            bar.commit(response)
        u = .65*u + rng.normal(0., 2e-6, solver.total_dofs)
    return solver, u


def short_run_solver(line_search=False):
    corners = np.array([[.01,.02,.03], [.24,.01,-.01],
                        [-.02,.23,.02], [.01,-.02,.21]])
    coords = straight_tet(corners)
    coords[4:] += np.random.default_rng(683).normal(0., .001, (6, 3))
    dm = make_dm(concrete_material(), coords, restrained=False)
    for node in dm.nodes:
        node["restraints"] = [True]*3
    dm.nodes[1]["restraints"] = [False, False, True]
    options = NewtonOptions(max_iterations=40, max_cutbacks=0, line_search=line_search)
    solver = NonlinearSolidSolver(dm, quadrature="keast14", options=options,
                                  reinforcement=contained_bars(dm, 1),
                                  geometric_nonlinearity=True)
    p = np.zeros(solver.total_dofs); p[[3, 4]] = [1., -.3]
    control = np.zeros(solver.total_dofs); control[3] = 1.
    return solver, p, control


def short_run(line_search=False, scalar=False):
    solver, p, control = short_run_solver(line_search)
    if scalar:
        solver.assemble = lambda u: scalar_assemble(solver, u)
    result = solver.solve_displacement_control(p, control, 2e-5,
                                              load_factors=[.2, .6, 1.])
    return solver, result


def assembly_payload(solver, assembled):
    stiffness, force, responses, bars = assembled
    return dict(stiffness=stiffness.toarray(), force=force,
                trial_states=[response.trial_states for response in responses],
                bar_trial_states=[response.trial_states for response in bars],
                element_records=[element.result_record(eid, response)
                                 for element, eid, response in
                                 zip(solver.elements, solver.element_ids, responses)],
                bar_records=[bar.result_record(solver.element_ids[index], response)
                             for (index, bar), response in zip(solver.bars, bars)])


def result_payload(solver, result):
    data = asdict(result)
    data.pop("state_signature")
    data["failed_attempts"] = deepcopy(solver.failed_attempts)
    return data


def source_provenance():
    return dict(original_revision=ORIGINAL_REVISION,
                source_hash_scope="current checkout; frozen original hashes remain in original_records.json",
                current_revision=subprocess.check_output([git_executable(), "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                sources_sha256={name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
                                for name in ORIGINAL_SOURCES},
                optimized_sources_sha256={name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
                    for name in ('core/solver/solid_elements/trial_response.py',
                                 'core/solver/solid_elements/result_snapshots.py',
                                 'core/solver/solid_elements/material_batch.py',
                                 'core/solver/solid_elements/material_trial.py',
                                 'core/solver/solid_elements/batch_assembler.py')
                    if (ROOT/name).is_file()},
                scalar_method_ast_sha256=scalar_method_digests(),
                numpy_version=np.__version__,
                seed_assembly=6871, seed_curved_single_tet=683)


def scalar_method_digests():
    digests = {}
    for qualified, filename in ORIGINAL_METHODS.items():
        class_name, method_name = qualified.split(".")
        tree = ast.parse((ROOT/filename).read_text(encoding="utf-8"))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == class_name)
        method = next(node for node in cls.body
                      if isinstance(node, ast.FunctionDef) and node.name == method_name)
        canonical = ast.dump(method, annotate_fields=True, include_attributes=False)
        digests[qualified] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return digests


def record_original_fixtures():
    """Explicit recording command; refuse to refresh after production changes."""
    revision = subprocess.check_output([git_executable(), "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != ORIGINAL_REVISION:
        raise RuntimeError("Original fixtures may only be recorded at the original revision")
    changed = subprocess.run([git_executable(), "diff", "--quiet", "--", *ORIGINAL_SOURCES], cwd=ROOT)
    if changed.returncode:
        raise RuntimeError("Original fixture sources have uncommitted changes")
    arrays, payload = {}, dict(provenance=source_provenance(), assemblies={}, runs={})
    for curved in (False, True):
        for geometric in (False, True):
            for damaged in (False, True):
                name = f"{'curved' if curved else 'straight'}_{'tl' if geometric else 'small'}_{'damaged' if damaged else 'virgin'}"
                print(f"Recording original {name}", flush=True)
                solver, u = assembly_case(curved, geometric, damaged)
                data = assembly_payload(solver, scalar_assemble(solver, u))
                arrays[name+"_stiffness"] = data.pop("stiffness")
                arrays[name+"_force"] = data.pop("force")
                arrays[name+"_displacement"] = u
                payload["assemblies"][name] = _json_value(data)
    for line_search in (False,):
        print(f"Recording original short run line_search={line_search}", flush=True)
        solver, result = short_run(line_search, scalar=True)
        payload["runs"][f"line_search_{line_search}"] = _json_value(result_payload(solver, result))
    payload["provenance"]["short_run"] = dict(target_displacement=2e-5,
        load_factors=[.2, .6, 1.], options=asdict(short_run_solver(False)[0].options),
        scope="Three-step curved total-Lagrangian ConcreteDamage3D/embedded-steel displacement control; virgin branch")
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(FIXTURE_DIR/"original_arrays.npz", **arrays)
    (FIXTURE_DIR/"original_records.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return {"assemblies": len(payload["assemblies"]),
            "runs": {name: [step["iterations"] for step in result["steps"]]
                     for name, result in payload["runs"].items()}}


def median_seconds(function, repeats=5, warmup=1):
    for _ in range(warmup):
        function()
    samples = []
    for _ in range(repeats):
        started = time.perf_counter(); function()
        samples.append(time.perf_counter()-started)
    return float(np.median(samples))
