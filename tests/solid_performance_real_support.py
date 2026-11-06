"""Actual editable-beam mesh snapshots and immutable original-solver oracle.

The original Newton/assembly module is read from the recorded Git revision.
Preserved scalar material/element method ASTs are checked against frozen fixture
digests before recording an additional original-run result after the baseline.
"""

from copy import deepcopy
from dataclasses import asdict
from functools import lru_cache
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace
import contextlib
import time

import numpy as np

from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, NewtonOptions
from core.solver.solid_elements.solid_result_io import _json_value
from solid_performance_support import (
    ROOT, FIXTURE_DIR, ORIGINAL_REVISION, CONCRETE, result_payload,
    scalar_method_digests, git_executable,
)


REAL_SOURCE = ROOT/"tests"/"fixtures"/"solid_existing_beam.mf"
REAL_MESH_SIZE = .6
REAL_TARGET = -1e-5
REAL_FACTORS = [.5, 1.]
CONFIGURATIONS = (("small_strain_four", False, "four"),
                  ("total_lagrangian_four", True, "four"),
                  ("total_lagrangian_keast14", True, "keast14"))


@lru_cache(maxsize=1)
def original_solver_module():
    name = "core.solver.solid_elements._performance_original_nonlinear_solver"
    source = subprocess.check_output(
        [git_executable(), "show", ORIGINAL_REVISION+":core/solver/solid_elements/nonlinear_solver.py"],
        cwd=ROOT)
    module = ModuleType(name)
    module.__package__ = "core.solver.solid_elements"
    module.__file__ = str(ROOT/"core"/"solver"/"solid_elements"/"nonlinear_solver.py")
    module.__original_source_sha256__ = hashlib.sha256(source).hexdigest()
    sys.modules[name] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def meshed_real_beam(mesh_size=REAL_MESH_SIZE):
    """Mesh the actual checked-in editable model; never modify its contents."""
    from core.solver.solid_elements.solid_data_manager import SolidDataManager
    from core.solver.solid_elements.solid_mesher import SolidMesher
    from core.solver.solid_elements.frame_case import plan_solid_case
    from core.solver.solid_elements.frame_reinforcement import frame_reinforcement_definitions
    source_hash = hashlib.sha256(REAL_SOURCE.read_bytes()).hexdigest()
    started = time.perf_counter()
    dm = SolidDataManager(str(REAL_SOURCE))
    with contextlib.redirect_stdout(io.StringIO()):
        dm.process_all("GRAV")
        SolidMesher(dm, mesh_size=mesh_size).mesh_all()
    plan = plan_solid_case(dm, "GRAV")
    reinforcement = frame_reinforcement_definitions(dm)
    # The workload explicitly selects the same local damage model as the dialog.
    # Existing geometry, E/nu, loads, supports and embedded reinforcement are used.
    for element in dm.elements:
        material = dict(element["material"])
        material.update(solid_model="concrete_damage", ft=3e6, fc=30e6,
                        Gf=100., Gc=15000.)
        element["material"] = material
    if hashlib.sha256(REAL_SOURCE.read_bytes()).hexdigest() != source_hash:
        raise AssertionError("Editable beam source changed while preparing performance workload")
    setup = dict(source=str(REAL_SOURCE.relative_to(ROOT)), source_sha256=source_hash,
                 mesh_size=mesh_size, mesh_seconds=time.perf_counter()-started,
                 raw=deepcopy(dm.raw), rigid_links=deepcopy(dm.rigid_links),
                 total_dofs=dm.total_dofs,
                 element_materials=[deepcopy(element["material"]) for element in dm.elements],
                 reinforcement=_json_value(reinforcement), options=asdict(plan.options),
                 original_saved_steps=len(plan.load_factors), original_saved_target=plan.target_displacement,
                 original_control_tolerance=plan.control_tolerance,
                 control_tolerance=plan.control_tolerance,
                 target_displacement=REAL_TARGET, load_factors=REAL_FACTORS,
                 override_note="Explicit performance-only SMALL STEP OVERRIDE: two requested steps [0.5,1], target -1e-5m; saved .mf controls remain unchanged.")
    for attr in ("prescribed_displacements", "cut_nodes", "cut_node_forces"):
        if hasattr(dm, attr):
            value = getattr(dm, attr)
            setup[attr] = list(value) if isinstance(value, set) else _json_value(value)
    arrays = dict(node_coords=np.array([node["coords"] for node in dm.nodes]),
                  node_ids=np.array([node["id"] for node in dm.nodes]),
                  node_restraints=np.array([node["restraints"][:3] for node in dm.nodes]),
                  element_indices=np.array([element["node_indices"] for element in dm.elements]),
                  element_ids=np.array([element["id"] for element in dm.elements]),
                  reference_load=plan.reference_load, control_vector=plan.control_vector)
    return dm, setup, arrays


def save_real_mesh(dm, setup, arrays):
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(FIXTURE_DIR/"real_beam_mesh.npz", **arrays)
    (FIXTURE_DIR/"real_beam_mesh.json").write_text(
        json.dumps(_json_value(setup), separators=(",", ":")), encoding="utf-8")


def load_real_mesh():
    setup = json.loads((FIXTURE_DIR/"real_beam_mesh.json").read_text(encoding="utf-8"))
    with np.load(FIXTURE_DIR/"real_beam_mesh.npz", allow_pickle=False) as saved:
        arrays = {key: saved[key].copy() for key in saved.files}
    coords = arrays["node_coords"]
    nodes = [dict(id=int(eid), idx=i, coords=coords[i].copy(), restraints=restraints.tolist())
             for i, (eid, restraints) in enumerate(zip(arrays["node_ids"], arrays["node_restraints"]))]
    elements = [dict(id=int(eid), node_indices=indices.copy(), coords=coords[indices].copy(),
                     material=deepcopy(material))
                for eid, indices, material in zip(arrays["element_ids"], arrays["element_indices"],
                                                 setup["element_materials"])]
    dm = SimpleNamespace(nodes=nodes, elements=elements, raw=deepcopy(setup["raw"]),
                         rigid_links=deepcopy(setup["rigid_links"]), total_dofs=setup["total_dofs"])
    dm.build_load_vector = lambda: arrays["reference_load"].copy()
    for attr in ("prescribed_displacements", "cut_node_forces"):
        if attr in setup:
            setattr(dm, attr, {int(key): value for key, value in setup[attr].items()})
    if "cut_nodes" in setup:
        dm.cut_nodes = set(setup["cut_nodes"])
    return dm, setup, arrays


def make_real_solver(dm, setup, geometric=True, quadrature="keast14", original=False):
    if original:
        module = original_solver_module()
        solver_type, options_type = module.NonlinearSolidSolver, module.NewtonOptions
    else:
        solver_type, options_type = NonlinearSolidSolver, NewtonOptions
    return solver_type(dm, quadrature=quadrature, options=options_type(**setup["options"]),
                       reinforcement=deepcopy(setup["reinforcement"]),
                       geometric_nonlinearity=geometric)


def solve_real_snapshot(original=False, progress=None):
    dm, setup, arrays = load_real_mesh()
    solver = make_real_solver(dm, setup, original=original)
    result = solver.solve_displacement_control(
        arrays["reference_load"], arrays["control_vector"], setup["target_displacement"],
        load_factors=setup["load_factors"], control_tolerance=setup["control_tolerance"],
        progress_callback=progress)
    return solver, result


def record_real_original_fixture():
    saved = json.loads((FIXTURE_DIR/"original_records.json").read_text(encoding="utf-8"))
    if scalar_method_digests() != saved["provenance"]["scalar_method_ast_sha256"]:
        raise RuntimeError("Scalar oracle methods differ from the frozen original revision")
    if (FIXTURE_DIR/"real_beam_mesh.npz").is_file():
        print("Reusing actual Gmsh mesh snapshot for original short-run oracle", flush=True)
        dm,setup,arrays=load_real_mesh()
        if setup["source_sha256"] != hashlib.sha256(REAL_SOURCE.read_bytes()).hexdigest():
            raise RuntimeError("Actual editable beam differs from the recorded Gmsh mesh snapshot")
    else:
        print("Meshing checked-in editable beam for original short-run oracle", flush=True)
        dm, setup, arrays = meshed_real_beam()
        save_real_mesh(dm, setup, arrays)
    print(f"Original beam: {len(dm.elements)} Tet10/{len(dm.nodes)} nodes; explicit two small steps", flush=True)
    started = time.perf_counter()
    solver, result = solve_real_snapshot(original=True,
        progress=lambda message, percent: print(message, flush=True))
    payload = dict(provenance=dict(original_revision=ORIGINAL_REVISION,
                   original_solver_git_blob_sha256=original_solver_module().__original_source_sha256__,
                   scalar_method_ast_sha256=scalar_method_digests(),
                   source_sha256=setup["source_sha256"],
                   mesh_snapshot_sha256=hashlib.sha256((FIXTURE_DIR/"real_beam_mesh.npz").read_bytes()).hexdigest(),
                   elapsed_seconds=time.perf_counter()-started,
                   tet10_elements=len(dm.elements), nodes=len(dm.nodes), embedded_segments=len(solver.bars),
                   override_note=setup["override_note"]), result=_json_value(result_payload(solver, result)))
    content = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    (FIXTURE_DIR/"real_beam_original.json.gz").write_bytes(gzip.compress(content, mtime=0))
    return payload["provenance"] | dict(iterations=[step["iterations"] for step in result.steps],
                                       rejected_attempts=len(solver.failed_attempts))
