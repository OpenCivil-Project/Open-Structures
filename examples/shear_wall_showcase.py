"""Build, solve, and parity-verify a 3-story RC Shear-Wall + Floor-Slab + Frame showcase model.

Generates `examples/dynamic_models/05_shear_wall_slab_building.mf` together with
pre-solved results for Static, Modal, Nonlinear Static (P-Delta), Time History
(ground motion + dynamic shear-wall pressure pulse), and Load Combinations.

Highlights for testing in OpenCivil:
  - Both Shell - Thick (ShearWall_250 -> OpenSees ShellMITC4) and Shell - Thin
    (FloorSlab_180 -> OpenSees ShellDKGQ) in the same 3D building.
  - 90-degree wall-to-slab junctions so Smart Joint Averaging vs. Unaveraged
    contours and 1x1 / 2x2 / 4x4 visual sub-grid refinement can be inspected.
  - Multi-step Nonlinear Static (`NL_PUSH_X`) and Live 3D Shell Animation
    (`TH_QUAKE_XY`, `TH_WALL_BLAST`) ready to play and inspect immediately, or
    re-run under either Native or OpenSees!

Run:
    python examples/shear_wall_showcase.py
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.model import LoadCase, LoadCombination, MassSource, StructuralModel
from core.properties import Material, RectangularSection, ShellSection
from core.time_history_functions import make_synthetic_function_dict
from core.solver.linear_static.main_engine import run_linear_static_analysis
from core.solver.linear_static.nonlinear_engine import run_nonlinear_analysis
from core.solver.modal.modal_engine import run_modal_analysis
from core.solver.LTHA.native_th_engine import run_native_time_history
from core.solver.combo_engine import compute_load_combinations
from core.opensees_port.OS_OP import run_opensees_linear_static
from core.opensees_port.os_time_history import run_opensees_time_history


def build_shear_wall_slab_building() -> StructuralModel:
    """3-story RC dual system: vertical shear wall + floor slabs + perimeter RC frame."""
    m = StructuralModel("05_shear_wall_slab_building")
    m.analysis_engine = "native"
    m.active_dofs = [True, True, True, True, True, True]

    # Clean structural grids for plan (XY) & shear-wall elevation (XZ at Y=0) cuts
    m.grid.x_lines = [
        {"id": "A", "ord": 0.0, "visible": True, "bubble": "End"},
        {"id": "B", "ord": 3.0, "visible": True, "bubble": "End"},
        {"id": "C", "ord": 6.0, "visible": True, "bubble": "End"},
    ]
    m.grid.y_lines = [
        {"id": "1", "ord": 0.0, "visible": True, "bubble": "End"},
        {"id": "2", "ord": 2.0, "visible": True, "bubble": "End"},
        {"id": "3", "ord": 4.0, "visible": True, "bubble": "End"},
    ]
    m.grid.z_lines = [
        {"id": "BASE", "ord": 0.0, "visible": True, "bubble": "End"},
        {"id": "ST1", "ord": 3.2, "visible": True, "bubble": "End"},
        {"id": "ST2", "ord": 6.4, "visible": True, "bubble": "End"},
        {"id": "ROOF", "ord": 9.6, "visible": True, "bubble": "End"},
    ]

    # Mass source: self-mass + explicit nodal masses (no double-counting with self-weight pattern)
    ms = MassSource("BuildingMass")
    ms.include_self_mass = True
    ms.include_patterns = False
    ms.include_nodal_mass = True
    ms.consistent_mass = False
    m.mass_sources = {ms.name: ms}

    # Material & Sections
    c35 = Material("C35_Concrete", E=33.0e9, nu=0.2, density=24500.0, mat_type="Concrete")
    m.add_material(c35)

    col_sec = RectangularSection("Col_400x400", c35, 0.40, 0.40)
    col_sec.color = (0.35, 0.55, 0.40, 1.0)
    beam_sec = RectangularSection("Beam_300x500", c35, 0.30, 0.50)
    beam_sec.color = (0.25, 0.45, 0.70, 1.0)
    m.add_section(col_sec)
    m.add_section(beam_sec)

    wall_sec = ShellSection(
        "ShearWall_250",
        c35,
        membrane_thickness=0.25,
        bending_thickness=0.25,
        shell_type="Shell - Thick",
    )
    wall_sec.display_color = "#C95B4B"
    slab_sec = ShellSection(
        "FloorSlab_180",
        c35,
        membrane_thickness=0.18,
        bending_thickness=0.18,
        shell_type="Shell - Thin",
    )
    slab_sec.display_color = "#5B82B8"
    m.add_area_section(wall_sec)
    m.add_area_section(slab_sec)

    # Coordinate helper (deduplicated node registry)
    node_at = {}

    def get_node(x: float, y: float, z: float):
        key = (round(x, 4), round(y, 4), round(z, 4))
        if key not in node_at:
            n = m.add_node(key[0], key[1], key[2])
            if abs(key[2]) < 1e-6:
                n.restraints = [True, True, True, True, True, True]
            node_at[key] = n
        return node_at[key]

    xs = [0.0, 1.5, 3.0, 4.5, 6.0]
    ys = [0.0, 2.0, 4.0]
    zs_story = [0.0, 3.2, 6.4, 9.6]

    # 1. RC Shear Wall along Grid Y=0, X=0..3.0 m (2x2 mesh per story x 3 stories = 12 Shell-Thick quads)
    wall_ids = []
    wall_xs = [0.0, 1.5, 3.0]
    for s_idx in range(3):
        z0 = zs_story[s_idx]
        z1 = zs_story[s_idx + 1]
        z_mid = 0.5 * (z0 + z1)
        wall_zs = [z0, z_mid, z1]
        for k in range(2):
            for i in range(2):
                n1 = get_node(wall_xs[i], 0.0, wall_zs[k])
                n2 = get_node(wall_xs[i + 1], 0.0, wall_zs[k])
                n3 = get_node(wall_xs[i + 1], 0.0, wall_zs[k + 1])
                n4 = get_node(wall_xs[i], 0.0, wall_zs[k + 1])
                ae = m.add_area_element([n1, n2, n3, n4], wall_sec)
                wall_ids.append(ae.id)

    # 2. Floor & Roof Slabs at Z = 3.2, 6.4, 9.6 m (4x2 mesh per story x 3 stories = 24 Shell-Thin quads)
    slab_ids = []
    for z in zs_story[1:]:
        for j in range(len(ys) - 1):
            for i in range(len(xs) - 1):
                n1 = get_node(xs[i], ys[j], z)
                n2 = get_node(xs[i + 1], ys[j], z)
                n3 = get_node(xs[i + 1], ys[j + 1], z)
                n4 = get_node(xs[i], ys[j + 1], z)
                ae = m.add_area_element([n1, n2, n3, n4], slab_sec)
                slab_ids.append(ae.id)

    # 3. RC Columns at the 4 perimeter column lines outside the shear wall
    col_xy = [(6.0, 0.0), (0.0, 4.0), (3.0, 4.0), (6.0, 4.0)]
    for cx, cy in col_xy:
        for s_idx in range(3):
            nb = get_node(cx, cy, zs_story[s_idx])
            nt = get_node(cx, cy, zs_story[s_idx + 1])
            m.add_element(nb, nt, col_sec)

    # 4. Perimeter RC Beams (conforming with slab mesh nodes!)
    for z in zs_story[1:]:
        # Front edge Y=0 outside wall (X = 3.0 -> 4.5 -> 6.0)
        for i in (2, 3):
            m.add_element(get_node(xs[i], 0.0, z), get_node(xs[i + 1], 0.0, z), beam_sec)
        # Back edge Y=4.0 (X = 0.0 -> 1.5 -> 3.0 -> 4.5 -> 6.0)
        for i in range(len(xs) - 1):
            m.add_element(get_node(xs[i], 4.0, z), get_node(xs[i + 1], 4.0, z), beam_sec)
        # Left edge X=0.0 (Y = 0.0 -> 2.0 -> 4.0)
        for j in range(len(ys) - 1):
            m.add_element(get_node(0.0, ys[j], z), get_node(0.0, ys[j + 1], z), beam_sec)
        # Right edge X=6.0 (Y = 0.0 -> 2.0 -> 4.0)
        for j in range(len(ys) - 1):
            m.add_element(get_node(6.0, ys[j], z), get_node(6.0, ys[j + 1], z), beam_sec)

    # Load Patterns
    m.load_patterns.clear()
    m.load_cases.clear()
    m.add_load_pattern("DEAD", "Dead", 1.0)
    m.add_load_pattern("LIVE", "Live", 0.0)
    m.add_load_pattern("EQ_X", "Quake", 0.0)
    m.add_load_pattern("WIND_Y", "Wind", 0.0)

    # Gravity area pressures on floor & roof slabs (SI: Pa = N/m^2)
    m.assign_area_uniform_loads(slab_ids, "DEAD", uniform_load=1500.0, load_direction="Gravity")
    m.assign_area_uniform_loads(slab_ids, "LIVE", uniform_load=3000.0, load_direction="Gravity")

    # Out-of-plane uniform wind pressure directly on vertical shear wall (1.8 kN/m^2 in Global +Y)
    m.assign_area_uniform_loads(wall_ids, "WIND_Y", uniform_load=1800.0, load_direction="Global Y")

    # Triangular lateral seismic forces along +X distributed across floor perimeter/wall nodes
    story_fx = {3.2: 40_000.0, 6.4: 80_000.0, 9.6: 120_000.0}
    for z, total_fx in story_fx.items():
        floor_nodes = [get_node(x, y, z) for x in xs for y in ys]
        fx_each = total_fx / len(floor_nodes)
        for fn in floor_nodes:
            m.assign_joint_load(fn.id, "EQ_X", fx=fx_each)

    # Synthetic Time History Functions
    m.th_functions["QuakePulseX"] = make_synthetic_function_dict(
        "QuakePulseX",
        "Sine",
        {
            "wave": "Sine",
            "t_start": 0.0,
            "frequency_hz": 2.4,
            "cycles": 4.0,
            "amplitude": 2.5,
            "phase_deg": 0.0,
            "t_tail": 2.34,
            "dt": 0.01,
        },
    )
    m.th_functions["WallBlastPulse"] = make_synthetic_function_dict(
        "WallBlastPulse",
        "Pulse",
        {
            "pulse_shape": "Half-Sine",
            "t_start": 0.05,
            "pulse_duration": 0.25,
            "amplitude": 3.0,
            "t_tail": 2.7,
            "dt": 0.01,
        },
    )

    # Load Cases
    m.load_cases.clear()
    for name in ("DEAD", "LIVE", "EQ_X", "WIND_Y"):
        lc = LoadCase(name, "Linear Static")
        lc.loads = [(name, 1.0)]
        m.load_cases[name] = lc

    lc_modal = LoadCase("MODAL", "Modal")
    lc_modal.num_modes = 12
    lc_modal.mass_source = ms.name
    m.load_cases[lc_modal.name] = lc_modal

    lc_nl = LoadCase("NL_PUSH_X", "Nonlinear Static")
    lc_nl.loads = [("DEAD", 1.0), ("EQ_X", 2.0)]
    lc_nl.geom_nonlin = "P-Delta"
    lc_nl.nl_params = {
        "num_steps": 10,
        "load_application": "Full Load",
        "results_saved": "Multiple States",
        "max_saved_states": 10,
    }
    m.load_cases[lc_nl.name] = lc_nl

    lc_th_gm = LoadCase("TH_QUAKE_XY", "Time History")
    lc_th_gm.th_subtype = "Linear"
    lc_th_gm.mass_source = ms.name
    lc_th_gm.th_loads = [
        ("U1", "QuakePulseX", 1.0),
        ("U2", "QuakePulseX", 0.35),
    ]
    lc_th_gm.th_dt = 0.01
    lc_th_gm.th_duration = 4.0
    lc_th_gm.th_damping_mode = "Rayleigh"
    lc_th_gm.th_zeta = 0.03
    m.load_cases[lc_th_gm.name] = lc_th_gm

    lc_th_blast = LoadCase("TH_WALL_BLAST", "Time History")
    lc_th_blast.th_subtype = "Linear"
    lc_th_blast.mass_source = ms.name
    lc_th_blast.th_pattern_loads = [("WIND_Y", "WallBlastPulse", 1.0, 0.0)]
    lc_th_blast.th_dt = 0.01
    lc_th_blast.th_duration = 3.0
    lc_th_blast.th_damping_mode = "Rayleigh"
    lc_th_blast.th_zeta = 0.03
    m.load_cases[lc_th_blast.name] = lc_th_blast

    # Load Combinations
    c1 = LoadCombination("1.2D+1.6L", "Linear Add")
    c1.cases = [("DEAD", 1.2), ("LIVE", 1.6)]
    m.load_combos[c1.name] = c1

    c2 = LoadCombination("1.2D+1.0L+1.0EQX", "Linear Add")
    c2.cases = [("DEAD", 1.2), ("LIVE", 1.0), ("EQ_X", 1.0)]
    m.load_combos[c2.name] = c2

    return m


def generate_and_verify(output_dir: Path, verify_opensees: bool = True):
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = "05_shear_wall_slab_building"
    model = build_shear_wall_slab_building()
    mf_path = output_dir / f"{slug}.mf"
    model.save_to_file(str(mf_path))
    raw = json.loads(mf_path.read_text(encoding="utf-8"))

    print(
        f"\nBuilt {mf_path.name}: {len(model.nodes)} joints, "
        f"{len(model.elements)} frames, {len(model.area_elements)} shells "
        f"(12 thick shear-wall + 24 thin slab)."
    )

    # Pre-solve all cases in Native so the user can open and inspect right away
    for cname in ("DEAD", "LIVE", "EQ_X", "WIND_Y"):
        out_p = output_dir / f"{slug}_{cname}_results.json"
        ok = run_linear_static_analysis(str(mf_path), str(out_p), target_case_name=cname)
        if not ok:
            raise RuntimeError(f"Linear Static failed for {cname}")

    modal_out = output_dir / f"{slug}_MODAL_results.json"
    if not run_modal_analysis(str(mf_path), str(modal_out), target_case_name="MODAL"):
        raise RuntimeError("Modal failed")

    nl_out = output_dir / f"{slug}_NL_PUSH_X_results.json"
    if not run_nonlinear_analysis(str(mf_path), str(nl_out), target_case_name="NL_PUSH_X"):
        raise RuntimeError("Nonlinear Static failed")

    for cname in ("TH_QUAKE_XY", "TH_WALL_BLAST"):
        out_p = output_dir / f"{slug}_{cname}_results.json"
        if not run_native_time_history(str(mf_path), str(out_p), cname):
            raise RuntimeError(f"Native TH failed for {cname}")

    compute_load_combinations(model, str(mf_path))

    # Cross-verify OpenSees parity on Static EQ_X, Modal, TH_QUAKE_XY, and TH_WALL_BLAST
    if verify_opensees:
        os_raw = copy.deepcopy(raw)
        os_raw["info"]["analysis_engine"] = "opensees"
        os_mf = output_dir / f"_verify_os_{slug}.mf"
        os_mf.write_text(json.dumps(os_raw), encoding="utf-8")

        try:
            # 1. Static EQ_X parity
            os_eq_out = output_dir / f"_verify_os_{slug}_EQ_X_results.json"
            assert run_opensees_linear_static(os_raw, str(os_eq_out), "EQ_X")
            nat_eq = json.loads((output_dir / f"{slug}_EQ_X_results.json").read_text(encoding="utf-8"))
            os_eq = json.loads(os_eq_out.read_text(encoding="utf-8"))
            max_ux_n = max(abs(v[0]) for v in nat_eq["displacements"].values())
            max_ux_o = max(abs(v[0]) for v in os_eq["displacements"].values())
            print(
                f"[PARITY] Static EQ_X  | Roof Ux: Native={max_ux_n*1000:.4f} mm, "
                f"OpenSees={max_ux_o*1000:.4f} mm (diff={(max_ux_o-max_ux_n)/max_ux_n*100:+.2f}%) | "
                f"Base Fx: Native={nat_eq['base_reaction']['Fx']/1000:.2f} kN, "
                f"OpenSees={os_eq['base_reaction']['Fx']/1000:.2f} kN"
            )

            # 2. Modal parity
            os_mod_out = output_dir / f"_verify_os_{slug}_MODAL_results.json"
            assert run_modal_analysis(str(os_mf), str(os_mod_out), target_case_name="MODAL")
            nat_m = json.loads(modal_out.read_text(encoding="utf-8"))
            os_m = json.loads(os_mod_out.read_text(encoding="utf-8"))
            t_nat = [p["T"] for p in nat_m["tables"]["periods"][:3]]
            t_os = [p["T"] for p in os_m["tables"]["periods"][:3]]
            print(
                f"[PARITY] Modal T1..T3 | Native={[round(x, 4) for x in t_nat]} s | "
                f"OpenSees={[round(x, 4) for x in t_os]} s"
            )

            # 3. Time History parity + DynamicBalance
            for th_name in ("TH_QUAKE_XY", "TH_WALL_BLAST"):
                os_th_out = output_dir / f"_verify_os_{slug}_{th_name}_results.json"
                assert run_opensees_time_history(os_raw, os_th_out, th_name)
                nat_th = json.loads((output_dir / f"{slug}_{th_name}_results.json").read_text(encoding="utf-8"))
                os_th = json.loads(os_th_out.read_text(encoding="utf-8"))
                eq_rep = os_th["info"]["opensees_dynamic_equilibrium"]
                pk_n = max(max(abs(c) for c in v[:3]) for v in nat_th["displacements_abs"].values())
                pk_o = max(max(abs(c) for c in v[:3]) for v in os_th["displacements_abs"].values())
                print(
                    f"[PARITY] {th_name:<13} | Peak |u|: Native={pk_n*1000:.4f} mm, "
                    f"OpenSees={pk_o*1000:.4f} mm (diff={(pk_o-pk_n)/pk_n*100:+.2f}%) | "
                    f"OS DynamicBalance={eq_rep['status']} (max_res={max(eq_rep['max_residual_N']):.2e} N)"
                )
                os_th_hist = Path(os_th["history_path"])
                os_th_hist.unlink(missing_ok=True)
                os_th_out.unlink(missing_ok=True)

            os_eq_out.unlink(missing_ok=True)
            os_mod_out.unlink(missing_ok=True)
        finally:
            os_mf.unlink(missing_ok=True)

    return mf_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory",
        type=Path,
        default=ROOT / "examples" / "dynamic_models",
        help="Destination folder for generated .mf model and solved results.",
    )
    parser.add_argument("--no-opensees-check", action="store_true")
    args = parser.parse_args()
    generate_and_verify(args.directory, verify_opensees=not args.no_opensees_check)


if __name__ == "__main__":
    main()
