"""Future ordinary OpenSees baselines with explicit fiber-size ratio12.

Measured geometry/materials/history are unchanged. Supplied parameters retain
their chosen resolution; existing models/files are never rewritten here.
"""
from __future__ import annotations

import copy
from pathlib import Path
import sys
from types import FunctionType

sys.dont_write_bytecode = True
PEER_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER_ROOT))
import build_peer_models_v3 as base
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder

DEFAULT_FIBER_SIZE_RATIO = 12
load_specimen = base.load_specimen
read_signed_axial_load = base.read_signed_axial_load


def parameter_defaults(spec):
    params = copy.deepcopy(base.parameter_defaults(spec))
    params["fiber_size_ratio"] = DEFAULT_FIBER_SIZE_RATIO
    return params


_scope = dict(base._scope)
_scope["parameter_defaults"] = parameter_defaults
_build = FunctionType(base._build_signed.__code__, _scope, "build_model", base._build_signed.__defaults__)


def planned_fiber_count(model, ratio=None):
    """Exact count from existing converter patch subdivision rules; no domain."""
    params = model.get("peer_validation", {}).get("trial_parameters", {})
    resolution = int(ratio if ratio is not None else params.get("fiber_size_ratio", 16))
    if resolution < 1:
        raise ValueError("Fiber ratio must be positive")
    builder = NonlinearSectionBuilder(model, ops=None, fiber_size_ratio=resolution, n_int_pts=int(params.get("n_int_pts", 5)))
    section_name = model["elements"][0]["sec_name"]
    plan = builder.plan_section(section_name)
    if plan is None:
        raise ValueError("Existing converter cannot plan assigned nonlinear section")
    size = max(builder._extent(plan)) / resolution
    patches, count = [], len(plan.bars)
    for patch in plan.patches:
        if patch["kind"] == "rect":
            y0, z0, y1, z1 = patch["geom"]
            (ya, za), (yb, zb) = builder._to_os(y0, z0), builder._to_os(y1, z1)
            dy, dz = abs(yb - ya), abs(zb - za)
            thin = 2 if patch["role"] == "cover" and plan.design == "column" else 1
            ny = builder._ndiv(dy, size, thin if dy < dz else 1)
            nz = builder._ndiv(dz, size, thin if dz < dy else 1)
            n = ny * nz
            patches.append({"role": patch["role"], "kind": "rect", "ny": ny, "nz": nz, "fibers": n})
        else:
            rin, rout = patch["geom"]
            nr = builder._ndiv(rout - rin, size, 2 if patch["role"] == "cover" else 4)
            n = 32 * nr
            patches.append({"role": patch["role"], "kind": "circ", "sectors": 32, "radial": nr, "fibers": n})
        count += n
    cap_count = len(getattr(plan, "cap_cells", []))
    if cap_count:
        patches.append({"role": "cover", "kind": "octagonal_caps", "fibers": cap_count})
        count += cap_count
    return {"fiber_size_ratio": resolution, "target_cell_size_m": size, "total_fibers_per_section": count,
            "longitudinal_bar_fibers": len(plan.bars), "concrete_patches": patches,
            "count_source": "existing NonlinearSectionBuilder.build_section subdivision rules"}


def build_model(folder, parameters=None):
    model = _build(folder, parameters)
    validation = model["peer_validation"]
    validation.update(builder=Path(__file__).name, measured_signed_axial_P_N=read_signed_axial_load(folder),
                      planned_mesh=planned_fiber_count(model))
    validation["constitutive_assumptions"].append(
        "Future v4 baseline fiber_size_ratio12 is an explicit numerical resolution choice (previous default16). Higher ratio creates more concrete subdivisions; measured geometry, bar count/diameters/coordinates and material properties are unchanged.")
    if validation["measured_signed_axial_P_N"] < 0:
        validation["constitutive_assumptions"].append("Measured axial tension is preserved with positive nodal fz=-P; no source load is clamped or filled.")
    return model


change_parameter = base.change_parameter
write_new_json = base.write_new_json
SpecimenBuildError = base.SpecimenBuildError


def __getattr__(name):
    return getattr(base, name)
