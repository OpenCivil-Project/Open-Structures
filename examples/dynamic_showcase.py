"""Build, solve, and cross-check 4 interactive dynamic showcase models.

Generates ready-to-open `.mf` projects (with solved Time History results and
`.npz` archives) in `examples/dynamic_models/` so you can open any of them in
OpenCivil, play the live 3D animation, and plot Applied Dynamic Load, Joint
Response, Base Damping Force, and Energy Balance right away:

  1. 01_bobbing_head.mf              — Flexible neck + head mass flicked into 3D bobbing
  2. 02_fixed_spring_bobbing_masses.mf — Two vertical masses on spring-damper links
                                         (Ramp -> Hold -> Sudden Release -> Upward Kick)
  3. 03_spring_mass_train.mf         — 4-car spring-mass train (0 frame elements!):
                                         Pluck end car + Locomotive shunt compression wave
  4. 04_three_story_shear_frame.mf   — 3-story 3D frame with viscous link dampers:
                                         Roof pluck release + Multi-stage lateral + Resonance

Run:
    python examples/dynamic_showcase.py
"""

from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.model import LoadCase, MassSource, StructuralModel
from core.properties import Material, CircularSection, RectangularSection
from core.time_history_functions import make_synthetic_function_dict
from core.solver.LTHA.native_th_engine import run_native_time_history
from core.opensees_port.os_time_history import run_opensees_time_history


def _diag6(values):
    mat = np.zeros((6, 6), dtype=float)
    for i, v in enumerate(values):
        mat[i, i] = float(v)
    return mat


def _ensure_mass_source(model, name="DynamicsMass", include_self_mass=True):
    ms = MassSource(name)
    ms.include_self_mass = include_self_mass
    ms.include_patterns = False
    ms.include_nodal_mass = True
    ms.consistent_mass = False
    model.mass_sources = {name: ms}
    return name


def build_bobbing_head() -> tuple[StructuralModel, list[str]]:
    """Slender flexible neck column + spring-damper collar + heavy bobbing head mass."""
    m = StructuralModel("01_bobbing_head")
    m.analysis_engine = "native"
    m.active_dofs = [True, True, True, True, True, True]
    ms = _ensure_mass_source(m, include_self_mass=True)

    steel = Material("SpringSteel", 200e9, 0.3, 7850.0 * 9.80665, "Steel")
    m.add_material(steel)
    neck_sec = CircularSection("NeckRod", steel, 0.06)
    m.add_section(neck_sec)

    n1 = m.add_node(0.0, 0.0, 0.0)
    n2 = m.add_node(0.0, 0.0, 0.6)
    n3 = m.add_node(0.0, 0.0, 1.2)
    n1.restraints = [True] * 6
    n2.mass = [2.0, 2.0, 2.0, 0.0, 0.0, 0.0]
    n3.mass = [45.0, 45.0, 45.0, 2.0, 2.0, 2.0]  # Heavy bobblehead mass

    # Light viscous rotational + translational spring collar at mid-neck
    n2.spring_matrix = _diag6([500.0, 500.0, 0.0, 0.0, 0.0, 0.0])
    n2.spring_damping_matrix = _diag6([18.0, 18.0, 0.0, 0.0, 0.0, 0.0])

    m.add_element(n1, n2, neck_sec)
    m.add_element(n2, n3, neck_sec)

    m.add_load_pattern("FLICK_X", "Other", 0.0)
    m.add_load_pattern("FLICK_Y", "Other", 0.0)
    m.assign_joint_load(n3.id, "FLICK_X", fx=2500.0)
    m.assign_joint_load(n3.id, "FLICK_Y", fy=1200.0)

    m.th_functions["FlickPulse"] = make_synthetic_function_dict(
        "FlickPulse", "Pulse",
        {"pulse_shape": "Half-Sine", "t_start": 0.1, "pulse_duration": 0.12, "amplitude": 1.0, "t_tail": 0.0, "dt": 0.005},
    )
    m.th_functions["SecondTap"] = make_synthetic_function_dict(
        "SecondTap", "Pulse",
        {"pulse_shape": "Triangular", "t_start": 0.0, "pulse_duration": 0.15, "amplitude": -0.7, "t_tail": 0.0, "dt": 0.005},
    )

    m.load_cases.clear()
    th = LoadCase("Bobble_Flick", "Time History")
    th.th_subtype = "Linear"
    th.mass_source = ms
    th.th_pattern_loads = [
        ("FLICK_X", "FlickPulse", 1.0, 0.0),
        ("FLICK_Y", "SecondTap", 1.0, 2.2),
    ]
    th.th_dt = 0.005
    th.th_duration = 5.0
    th.th_damping_mode = "Rayleigh"
    th.th_zeta = 0.02
    m.load_cases[th.name] = th
    return m, [th.name]


def build_fixed_spring_bobbing_masses() -> tuple[StructuralModel, list[str]]:
    """Two vertical hanging masses on spring-damper links: Ramp -> Hold -> Release -> Kick."""
    m = StructuralModel("02_fixed_spring_bobbing_masses")
    m.analysis_engine = "native"
    m.active_dofs = [False, False, True, False, False, False]
    ms = _ensure_mass_source(m, include_self_mass=False)

    n1 = m.add_node(0.0, 0.0, 4.0)  # Fixed ceiling anchor
    n2 = m.add_node(0.0, 0.0, 2.0)  # Upper mass
    n3 = m.add_node(0.0, 0.0, 0.0)  # Lower mass
    n1.restraints = [True] * 6
    n2.restraints = [True, True, False, True, True, True]
    n3.restraints = [True, True, False, True, True, True]
    n2.mass = [0.0, 0.0, 80.0, 0.0, 0.0, 0.0]
    n3.mass = [0.0, 0.0, 60.0, 0.0, 0.0, 0.0]

    # Axial spring-damper link along local axis 1 (vertical Z along n1->n2->n3)
    m.link_properties["VertSpringUpper"] = {
        "mass": 0.0, "weight": 0.0, "r1": 0.0, "r2": 0.0, "r3": 0.0,
        "is_fixed": [False] * 6,
        "stiffness": _diag6([12000.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        "damping": _diag6([45.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
    }
    m.link_properties["VertSpringLower"] = {
        "mass": 0.0, "weight": 0.0, "r1": 0.0, "r2": 0.0, "r3": 0.0,
        "is_fixed": [False] * 6,
        "stiffness": _diag6([8000.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        "damping": _diag6([25.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
    }
    m.links[1] = {"id": 1, "prop_name": "VertSpringUpper", "nodes": [n1.id, n2.id], "beta": 0.0}
    m.links[2] = {"id": 2, "prop_name": "VertSpringLower", "nodes": [n2.id, n3.id], "beta": 0.0}

    m.add_load_pattern("PULL_DOWN", "Other", 0.0)
    m.assign_joint_load(n3.id, "PULL_DOWN", fz=-1500.0)

    # Multi-stage: Ramp down 0->0.6s, hold 0.6->1.2s, sudden release at 1.2s -> free bobbing,
    # then a sharp upward kick at t=3.5s -> free decay to 6.5s.
    m.th_functions["RampHoldRelease"] = make_synthetic_function_dict(
        "RampHoldRelease", "RampHold",
        {"t_start": 0.0, "t_rise": 0.6, "t_hold": 0.6, "t_fall": 0.0, "t_tail": 0.0, "amplitude": 1.0, "dt": 0.005},
    )
    m.th_functions["UpwardKick"] = make_synthetic_function_dict(
        "UpwardKick", "Pulse",
        {"pulse_shape": "Half-Sine", "t_start": 0.0, "pulse_duration": 0.2, "amplitude": -1.4, "t_tail": 0.0, "dt": 0.005},
    )

    m.load_cases.clear()
    th = LoadCase("Pull_Release_Kick", "Time History")
    th.th_subtype = "Linear"
    th.mass_source = ms
    th.th_pattern_loads = [
        ("PULL_DOWN", "RampHoldRelease", 1.0, 0.0),
        ("PULL_DOWN", "UpwardKick", 1.0, 3.5),
    ]
    th.th_dt = 0.005
    th.th_duration = 6.5
    th.th_damping_mode = "Rayleigh"
    th.th_zeta = 0.0  # Pure discrete link dashpot damping!
    m.load_cases[th.name] = th
    return m, [th.name]


def build_spring_mass_train() -> tuple[StructuralModel, list[str]]:
    """4-Car Spring-Mass Train (0 frame elements): end-car pluck + locomotive shunt wave."""
    m = StructuralModel("03_spring_mass_train")
    m.analysis_engine = "native"
    m.active_dofs = [True, False, False, False, False, False]
    ms = _ensure_mass_source(m, include_self_mass=False)

    wall = m.add_node(0.0, 0.0, 0.0)
    wall.restraints = [True] * 6
    cars = []
    for k in range(1, 5):
        n = m.add_node(2.5 * k, 0.0, 0.0)
        n.restraints = [False, True, True, True, True, True]
        n.mass = [50.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        cars.append(n)

    # Coupler spring + viscous shock absorber between cars
    m.link_properties["TrainCoupler"] = {
        "mass": 0.0, "weight": 0.0, "r1": 0.0, "r2": 0.0, "r3": 0.0,
        "is_fixed": [False] * 6,
        "stiffness": _diag6([4000.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        "damping": _diag6([14.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
    }
    chain_nodes = [wall, *cars]
    for i in range(len(chain_nodes) - 1):
        m.links[i + 1] = {
            "id": i + 1, "prop_name": "TrainCoupler",
            "nodes": [chain_nodes[i].id, chain_nodes[i + 1].id], "beta": 0.0,
        }

    m.add_load_pattern("SHUNT", "Other", 0.0)
    m.assign_joint_load(cars[-1].id, "SHUNT", fx=-3000.0)
    m.th_functions["ShuntImpact"] = make_synthetic_function_dict(
        "ShuntImpact", "Pulse",
        {"pulse_shape": "Rectangular", "t_start": 0.05, "pulse_duration": 0.18, "amplitude": 1.0, "t_tail": 0.0, "dt": 0.005},
    )

    m.load_cases.clear()

    pluck = LoadCase("Pluck_End_Car", "Time History")
    pluck.th_subtype = "Linear"
    pluck.mass_source = ms
    pluck.th_initial_conditions = [(cars[-1].id, "U1", 0.15, 0.0)]
    pluck.th_dt = 0.005
    pluck.th_duration = 5.0
    pluck.th_damping_mode = "Rayleigh"
    pluck.th_zeta = 0.0
    m.load_cases[pluck.name] = pluck

    shunt = LoadCase("Locomotive_Shunt", "Time History")
    shunt.th_subtype = "Linear"
    shunt.mass_source = ms
    shunt.th_pattern_loads = [("SHUNT", "ShuntImpact", 1.0, 0.0)]
    shunt.th_dt = 0.005
    shunt.th_duration = 5.0
    shunt.th_damping_mode = "Rayleigh"
    shunt.th_zeta = 0.0
    m.load_cases[shunt.name] = shunt

    return m, [pluck.name, shunt.name]


def build_three_story_shear_frame() -> tuple[StructuralModel, list[str]]:
    """3-story portal frame with story masses, diagonal viscous link dampers, and 3 dynamic cases."""
    m = StructuralModel("04_three_story_shear_frame")
    m.analysis_engine = "native"
    m.active_dofs = [True, False, True, False, True, False]
    ms = _ensure_mass_source(m, include_self_mass=True)

    conc = Material("C30", 30e9, 0.2, 24000.0, "Concrete")
    m.add_material(conc)
    col_sec = RectangularSection("Col35x35", conc, 0.35, 0.35)
    beam_sec = RectangularSection("Beam30x50", conc, 0.30, 0.50)
    m.add_section(col_sec)
    m.add_section(beam_sec)

    left_nodes, right_nodes = [], []
    for story in range(4):
        z = story * 3.2
        nl = m.add_node(0.0, 0.0, z)
        nr = m.add_node(6.0, 0.0, z)
        if story == 0:
            nl.restraints = [True] * 6
            nr.restraints = [True] * 6
        else:
            nl.mass = [12000.0, 0.0, 12000.0, 0.0, 0.0, 0.0]
            nr.mass = [12000.0, 0.0, 12000.0, 0.0, 0.0, 0.0]
        left_nodes.append(nl)
        right_nodes.append(nr)

    for story in range(3):
        m.add_element(left_nodes[story], left_nodes[story + 1], col_sec)
        m.add_element(right_nodes[story], right_nodes[story + 1], col_sec)
        m.add_element(left_nodes[story + 1], right_nodes[story + 1], beam_sec)

    # Diagonal viscous link dampers in every story!
    m.link_properties["StoryDamper"] = {
        "mass": 0.0, "weight": 0.0, "r1": 0.0, "r2": 0.0, "r3": 0.0,
        "is_fixed": [False] * 6,
        "stiffness": _diag6([5.0e5, 0.0, 0.0, 0.0, 0.0, 0.0]),
        "damping": _diag6([4.5e4, 0.0, 0.0, 0.0, 0.0, 0.0]),
    }
    for story in range(3):
        m.links[story + 1] = {
            "id": story + 1, "prop_name": "StoryDamper",
            "nodes": [left_nodes[story].id, right_nodes[story + 1].id], "beta": 0.0,
        }

    m.add_load_pattern("ROOF_PUSH", "Other", 0.0)
    m.assign_joint_load(left_nodes[-1].id, "ROOF_PUSH", fx=80_000.0)

    # Multi-stage UserPoints: ramp -> hold -> drop to 0 (free vibration) -> reverse kick -> decay
    m.th_functions["MultiStage"] = make_synthetic_function_dict(
        "MultiStage", "UserPoints",
        {
            "points": [
                [0.0, 0.0], [0.4, 1.0], [0.9, 1.0], [0.9, 0.0],
                [2.8, 0.0], [2.9, -1.2], [3.15, -1.2], [3.15, 0.0], [5.5, 0.0],
            ],
            "dt": 0.005,
        },
    )
    m.th_functions["HarmonicWave"] = make_synthetic_function_dict(
        "HarmonicWave", "Sine",
        {"wave": "Sine", "t_start": 0.0, "frequency_hz": 2.2, "cycles": 6.0, "amplitude": 0.5, "phase_deg": 0.0, "t_tail": 2.0, "dt": 0.005},
    )

    m.load_cases.clear()
    pull = LoadCase("Static_Roof_Pull", "Linear Static")
    pull.loads = [("ROOF_PUSH", 1.0)]
    m.load_cases[pull.name] = pull

    pluck = LoadCase("Roof_Pluck_Free_Vib", "Time History")
    pluck.th_subtype = "Linear"
    pluck.mass_source = ms
    pluck.continue_from_case = "Static_Roof_Pull"
    pluck.th_initial_load_mode = "Release"
    pluck.th_dt = 0.005
    pluck.th_duration = 4.0
    pluck.th_damping_mode = "Rayleigh"
    pluck.th_zeta = 0.02
    m.load_cases[pluck.name] = pluck

    multi = LoadCase("Multi_Stage_Lateral", "Time History")
    multi.th_subtype = "Linear"
    multi.mass_source = ms
    multi.th_pattern_loads = [("ROOF_PUSH", "MultiStage", 1.0, 0.0)]
    multi.th_dt = 0.005
    multi.th_duration = 5.5
    multi.th_damping_mode = "Rayleigh"
    multi.th_zeta = 0.02
    m.load_cases[multi.name] = multi

    harm = LoadCase("Harmonic_Excitation", "Time History")
    harm.th_subtype = "Linear"
    harm.mass_source = ms
    harm.th_pattern_loads = [("ROOF_PUSH", "HarmonicWave", 1.0, 0.0)]
    harm.th_dt = 0.005
    harm.th_duration = 5.0
    harm.th_damping_mode = "Rayleigh"
    harm.th_zeta = 0.02
    m.load_cases[harm.name] = harm

    return m, [pluck.name, multi.name, harm.name]


def generate_all(output_dir: Path, verify_opensees: bool = True):
    output_dir.mkdir(parents=True, exist_ok=True)
    builders = [
        ("01_bobbing_head", build_bobbing_head),
        ("02_fixed_spring_bobbing_masses", build_fixed_spring_bobbing_masses),
        ("03_spring_mass_train", build_spring_mass_train),
        ("04_three_story_shear_frame", build_three_story_shear_frame),
    ]
    summary = []
    for slug, fn in builders:
        model, th_cases = fn()
        mf_path = output_dir / f"{slug}.mf"
        model.save_to_file(str(mf_path))
        raw = json.loads(mf_path.read_text(encoding="utf-8"))

        for cname in th_cases:
            native_out = output_dir / f"{slug}_{cname}_results.json"
            ok_n = run_native_time_history(str(mf_path), str(native_out), cname)
            if not ok_n:
                raise RuntimeError(f"Native TH failed for {slug}/{cname}: {native_out.read_text()}")
            res_n = json.loads(native_out.read_text(encoding="utf-8"))
            t1 = res_n["info"]["periods"][0] if res_n["info"].get("periods") else 0.0

            rel_diff = None
            os_eq = None
            if verify_opensees:
                os_raw = copy.deepcopy(raw)
                os_raw["info"]["analysis_engine"] = "opensees"
                os_tmp = output_dir / f"_verify_os_{slug}_{cname}_results.json"
                ok_o = run_opensees_time_history(os_raw, os_tmp, cname)
                if not ok_o:
                    raise RuntimeError(f"OpenSees TH failed for {slug}/{cname}: {os_tmp.read_text()}")
                res_o = json.loads(os_tmp.read_text(encoding="utf-8"))
                os_eq = res_o["info"]["opensees_dynamic_equilibrium"]["status"]
                with np.load(res_n["history_path"]) as hn, np.load(res_o["history_path"]) as ho:
                    keys = [k for k in hn.files if k.startswith("node_")]
                    num = max(float(np.max(np.abs(hn[k] - ho[k]))) for k in keys)
                    den = max(max(float(np.max(np.abs(hn[k]))) for k in keys), 1e-12)
                    rel_diff = num / den
                os_hist = Path(res_o["history_path"])
                os_tmp.unlink(missing_ok=True)
                os_hist.unlink(missing_ok=True)

            entry = {
                "model": slug,
                "case": cname,
                "T1_s": round(t1, 4),
                "n_steps": res_n["info"]["n_steps"],
                "native_vs_opensees_rel_diff": None if rel_diff is None else round(rel_diff, 6),
                "opensees_equilibrium": os_eq,
            }
            summary.append(entry)
            print(
                f"[OK] {slug} :: {cname}  T1={t1:.4f}s  steps={entry['n_steps']}"
                + (f"  |Native-OS|/|u|={rel_diff:.2e}  eq={os_eq}" if rel_diff is not None else "")
            )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory",
        type=Path,
        default=ROOT / "examples" / "dynamic_models",
        help="Destination folder for generated showcase .mf models and solved results.",
    )
    parser.add_argument("--no-opensees-check", action="store_true")
    args = parser.parse_args()
    generate_all(args.directory, verify_opensees=not args.no_opensees_check)


if __name__ == "__main__":
    main()
