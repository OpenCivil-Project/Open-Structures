"""Comprehensive verification tests for:
1. Area Local Axes (per-element local_axis_angle + reverse_local_3 across Native,
   OpenSees, shell post-processing, .mf persistence, Undo/Redo, meshing/joining/
   replication, dialog styling, and 3D triad rendering).
2. One-Way vs. Two-Way Tributary Area slabs (100% vertical load conservation,
   zero load on parallel beams, skewed angles, LOCAL 3 sign, heatmap, .mf
   roundtrip, and dialog styling).
3. Joint Local Axes (SAP2000 Z-Y'-X'' convention, 30-deg inclined roller parity
   between Native & OpenSees across Linear Static, Nonlinear Static, Modal, and
   Linear Time History; 3D compound rotation with LOCAL joint loads, LOCAL joint
   springs, and LOCAL/GLOBAL imposed displacements; .mf roundtrip, Undo/Redo,
   zero-inline-CSS dialogs, and rotated support/triad visuals).
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
LS_DIR = ROOT / "core" / "solver" / "linear_static"
MODAL_DIR = ROOT / "core" / "solver" / "modal"
LTHA_DIR = ROOT / "core" / "solver" / "LTHA"
for _p in (ROOT, LS_DIR, MODAL_DIR, LTHA_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core.joint_axes import (
    is_joint_rotated,
    joint_rotation_matrix,
    joint_transform_6x6,
    normalize_joint_angles,
)
from core.model import StructuralModel
from core.properties import Material, RectangularSection, ShellSection
from core.shell_postprocess import (
    build_shells_from_model,
    build_shells_from_raw,
    shell_recovery_matrix,
)
from app.graphic.area_load_axes import area_load_axes, area_load_components


# ---------------------------------------------------------------------------
# Helpers to run Native and OpenSees solvers on a saved .mf file
# ---------------------------------------------------------------------------

def _run_native_linear(mf_path: Path, case_name: str):
    from data_manager import DataManager
    from assembler import GlobalAssembler
    from solver_kernel import LinearSolver

    dm = DataManager(str(mf_path))
    dm.process_all(case_name=case_name)
    asm = GlobalAssembler(dm)
    K, P = asm.assemble_system()
    solver = LinearSolver(K, P, dm, T=asm.T, kept_dofs=asm.kept_dofs)
    solver.solve()
    return solver.get_results_dict()


def _run_opensees_linear(mf_path: Path, case_name: str):
    from core.opensees_port.OS_OP import OpenCivilToOpenSees

    raw = json.loads(mf_path.read_text(encoding="utf-8"))
    conv = OpenCivilToOpenSees(raw)
    conv.build_model(case_name)
    ok = conv.run_linear_static(case_name)
    assert ok == 0, f"OpenSees linear static failed with status {ok}"
    return conv.get_results_dict()


def _run_native_nonlinear(mf_path: Path, out_path: Path, case_name: str):
    from nonlinear_engine import run_nonlinear_analysis

    raw = json.loads(mf_path.read_text(encoding="utf-8"))
    raw.setdefault("info", {})["analysis_engine"] = "native"
    mf_native = out_path.with_suffix(".mf")
    mf_native.write_text(json.dumps(raw), encoding="utf-8")
    ok = run_nonlinear_analysis(str(mf_native), str(out_path), case_name)
    assert ok
    res = json.loads(out_path.read_text(encoding="utf-8"))
    assert res.get("status") == "SUCCESS", res
    return res


def _run_opensees_nonlinear(mf_path: Path, out_path: Path, case_name: str):
    from core.opensees_port.OS_OP import run_opensees_nonlinear_static

    raw = json.loads(mf_path.read_text(encoding="utf-8"))
    ok = run_opensees_nonlinear_static(raw, str(out_path), case_name)
    assert ok
    res = json.loads(out_path.read_text(encoding="utf-8"))
    assert res.get("status") == "SUCCESS", res
    return res


def _run_modal(mf_path: Path, out_path: Path, case_name: str, engine: str):
    from modal_engine import run_modal_analysis

    raw = json.loads(mf_path.read_text(encoding="utf-8"))
    raw.setdefault("info", {})["analysis_engine"] = engine
    mf_run = out_path.with_suffix(".mf")
    mf_run.write_text(json.dumps(raw), encoding="utf-8")
    ok = run_modal_analysis(str(mf_run), str(out_path), target_case_name=case_name)
    assert ok
    res = json.loads(out_path.read_text(encoding="utf-8"))
    assert res.get("status") == "SUCCESS", res
    return res


def _run_time_history(mf_path: Path, out_path: Path, case_name: str, engine: str):
    raw = json.loads(mf_path.read_text(encoding="utf-8"))
    raw.setdefault("info", {})["analysis_engine"] = engine
    mf_run = out_path.with_suffix(".mf")
    mf_run.write_text(json.dumps(raw), encoding="utf-8")
    if engine == "native":
        from native_th_engine import run_native_time_history

        ok = run_native_time_history(str(mf_run), str(out_path), case_name)
        assert ok
    else:
        from core.opensees_port.os_time_history import run_opensees_time_history

        ok = run_opensees_time_history(raw, str(out_path), case_name)
        assert ok
    res = json.loads(out_path.read_text(encoding="utf-8"))
    assert res.get("status") == "SUCCESS", res
    return res


def _get_vec(mapping: dict, nid: int) -> np.ndarray:
    v = mapping.get(nid)
    if v is None:
        v = mapping.get(str(nid))
    assert v is not None, f"Missing node {nid} in {list(mapping.keys())[:10]}"
    return np.asarray(v, dtype=float)


def _assert_no_inline_css_in_source(py_file: Path):
    text = py_file.read_text(encoding="utf-8")
    assert "setStyleSheet(" not in text, f"Inline setStyleSheet found in {py_file.name}"


# ---------------------------------------------------------------------------
# DELIVERABLE 1: Area Local Axes
# ---------------------------------------------------------------------------

def _build_plate_model(
    *,
    shell_type: str = "Shell - Thin",
    thin_formulation: str = "DKQ",
    local_axis_angle: float = 0.0,
    reverse_local_3: bool = False,
    load_direction: str = "Gravity",
    pressure: float = 10_000.0,
    nx: int = 4,
    ny: int = 4,
    lx: float = 4.0,
    ly: float = 3.0,
):
    model = StructuralModel()
    mat = Material("Conc", E=30e9, nu=0.2, density=0.0, mat_type="Concrete")
    model.add_material(mat)
    sec = ShellSection(
        "S1", mat, shell_type=shell_type,
        membrane_thickness=0.20, bending_thickness=0.20,
        material_angle=0.0,
    )
    sec.thin_formulation = thin_formulation
    model.add_area_section(sec)
    model.add_load_pattern("LIVE", "LIVE", 0.0)

    grid = {}
    for i in range(nx + 1):
        for j in range(ny + 1):
            n = model.add_node(lx * i / nx, ly * j / ny, 0.0)
            if i in (0, nx) or j in (0, ny):
                n.restraints = [True, True, True, False, False, False]
            grid[(i, j)] = n

    for i in range(nx):
        for j in range(ny):
            ae = model.add_area_element(
                [grid[(i, j)], grid[(i + 1, j)], grid[(i + 1, j + 1)], grid[(i, j + 1)]],
                sec,
                local_axis_angle=local_axis_angle,
                reverse_local_3=reverse_local_3,
            )
            model.assign_area_uniform_load(
                ae.id, "LIVE", pressure, load_direction=load_direction, coord_system="GLOBAL", mode="add"
            )

    center_node = grid[(nx // 2, ny // 2)]
    return model, center_node.id


@pytest.mark.parametrize(
    "shell_type,thin_formulation",
    [("Shell - Thin", "DKQ"), ("Shell - Thick", "MITC4")],
)
def test_area_local_axes_invariance_rotation_reverse3_and_parity(tmp_path, shell_type, thin_formulation):
    configs = [
        (0.0, False),
        (30.0, False),
        (90.0, False),
        (0.0, True),
        (45.0, True),
    ]
    base_uz_native = None
    base_m11 = None
    base_m22 = None

    for idx, (ang, rev3) in enumerate(configs):
        model, center_nid = _build_plate_model(
            shell_type=shell_type,
            thin_formulation=thin_formulation,
            local_axis_angle=ang,
            reverse_local_3=rev3,
            load_direction="Gravity",
            pressure=10_000.0,
        )
        # Verify geometry/nodes were never moved and axes are right-handed
        coords_before = {nid: (n.x, n.y, n.z) for nid, n in model.nodes.items()}
        for ae in model.area_elements.values():
            R = ae.get_local_axes(model.nodes)
            assert np.isclose(np.linalg.det(R), 1.0, atol=1e-12)
            assert np.isclose(R[2, 2], -1.0 if rev3 else 1.0, atol=1e-12)
        coords_after = {nid: (n.x, n.y, n.z) for nid, n in model.nodes.items()}
        assert coords_before == coords_after

        mf = tmp_path / f"plate_{thin_formulation}_{idx}.mf"
        model.save_to_file(str(mf))

        nat = _run_native_linear(mf, "LIVE")
        osr = _run_opensees_linear(mf, "LIVE")

        uz_nat = float(_get_vec(nat["displacements"], center_nid)[2])
        uz_os = float(_get_vec(osr["displacements"], center_nid)[2])
        assert uz_nat < -1e-6
        assert np.isclose(uz_nat, uz_os, rtol=2e-3), f"{shell_type} ({ang}, {rev3}): nat={uz_nat}, os={uz_os}"

        if base_uz_native is None:
            base_uz_native = uz_nat
        else:
            assert np.isclose(uz_nat, base_uz_native, rtol=1e-6), (
                f"Isotropic gravity deflection must be invariant under local axis rotation/reversal: "
                f"{uz_nat} vs {base_uz_native}"
            )

        # Verify shell_recovery_matrix matches sh.recover to machine precision on every shell
        shells = list(build_shells_from_model(model).values())
        assert len(shells) == len(model.area_elements)
        for sh in shells[:4]:
            u24 = np.concatenate([_get_vec(nat["displacements"], nid) for nid in sh.node_ids])
            rec_direct = sh.recover(u24)
            R_mat, xyz_mat = shell_recovery_matrix(sh)
            rec_batch = np.einsum("gkj,j->gk", R_mat, u24)
            for g in range(4):
                assert np.allclose(xyz_mat[g], rec_direct[g]["xyz"], atol=1e-12)
                for k_i, k_name in enumerate(("F11", "F22", "F12", "M11", "M22", "M12", "V13", "V23")):
                    assert np.isclose(rec_batch[g, k_i], rec_direct[g][k_name], rtol=1e-8, atol=1e-8)

        # Average bending moments across all Gauss points of all shells
        all_m11 = [gp["M11"] for gps in nat["shell_forces"].values() for gp in gps]
        all_m22 = [gp["M22"] for gps in nat["shell_forces"].values() for gp in gps]
        mean_m11 = float(np.mean(all_m11))
        mean_m22 = float(np.mean(all_m22))
        os_m11 = float(np.mean([gp["M11"] for gps in osr["shell_forces"].values() for gp in gps]))
        os_m22 = float(np.mean([gp["M22"] for gps in osr["shell_forces"].values() for gp in gps]))
        assert np.isclose(mean_m11, os_m11, rtol=5e-3)
        assert np.isclose(mean_m22, os_m22, rtol=5e-3)

        if (ang, rev3) == (0.0, False):
            base_m11, base_m22 = mean_m11, mean_m22
            assert abs(base_m11 - base_m22) > 10.0  # rectangular 4m x 3m => M11 != M22
        elif (ang, rev3) == (90.0, False):
            # 90-degree rotation swaps M11 <-> M22 cleanly
            assert np.isclose(mean_m11, base_m22, rtol=1e-5)
            assert np.isclose(mean_m22, base_m11, rtol=1e-5)
        elif (ang, rev3) == (0.0, True):
            # Reversing +Local 3 flips normal (+Z -> -Z), inverting bending moment signs
            assert np.isclose(mean_m11, -base_m11, rtol=1e-5)
            assert np.isclose(mean_m22, -base_m22, rtol=1e-5)


def test_area_local3_load_flips_when_reversed(tmp_path):
    m_pos, c_pos = _build_plate_model(
        local_axis_angle=0.0, reverse_local_3=False,
        load_direction="Local 3", pressure=10_000.0, nx=2, ny=2,
    )
    m_neg, c_neg = _build_plate_model(
        local_axis_angle=0.0, reverse_local_3=True,
        load_direction="Local 3", pressure=10_000.0, nx=2, ny=2,
    )
    f_pos = tmp_path / "l3_pos.mf"
    f_neg = tmp_path / "l3_neg.mf"
    m_pos.save_to_file(str(f_pos))
    m_neg.save_to_file(str(f_neg))

    nat_pos = _run_native_linear(f_pos, "LIVE")
    nat_neg = _run_native_linear(f_neg, "LIVE")
    os_pos = _run_opensees_linear(f_pos, "LIVE")
    os_neg = _run_opensees_linear(f_neg, "LIVE")

    uz_nat_pos = float(_get_vec(nat_pos["displacements"], c_pos)[2])
    uz_nat_neg = float(_get_vec(nat_neg["displacements"], c_neg)[2])
    uz_os_pos = float(_get_vec(os_pos["displacements"], c_pos)[2])
    uz_os_neg = float(_get_vec(os_neg["displacements"], c_neg)[2])

    assert uz_nat_pos > 1e-6
    assert np.isclose(uz_nat_neg, -uz_nat_pos, rtol=1e-6)
    assert np.isclose(uz_os_pos, uz_nat_pos, rtol=2e-3)
    assert np.isclose(uz_os_neg, -uz_os_pos, rtol=1e-6)


def test_area_local_axes_persistence_undo_mesh_join_and_dialog(tmp_path):
    from PyQt6.QtWidgets import QApplication
    from app.commands import CmdAssignAreaLocalAxes
    from app.dialogs.assign_area_local_axis_dialog import AssignAreaLocalAxisDialog

    app = QApplication.instance() or QApplication([])
    _assert_no_inline_css_in_source(ROOT / "app" / "dialogs" / "assign_area_local_axis_dialog.py")

    model = StructuralModel()
    mat = Material("Conc", E=30e9, nu=0.2, density=24000.0, mat_type="Concrete")
    model.add_material(mat)
    sec = ShellSection("S1", mat, "Shell - Thin", 0.2, 0.2, 10.0)
    model.add_area_section(sec)
    n1 = model.add_node(0, 0, 0)
    n2 = model.add_node(4, 0, 0)
    n3 = model.add_node(4, 3, 0)
    n4 = model.add_node(0, 3, 0)
    ae = model.add_area_element([n1, n2, n3, n4], sec)

    # Undo/Redo absolute and relative
    cmd1 = CmdAssignAreaLocalAxes(model, [ae.id], 25.0, True, relative=False)
    cmd1.redo()
    assert ae.local_axis_angle == pytest.approx(25.0)
    assert ae.reverse_local_3 is True

    cmd2 = CmdAssignAreaLocalAxes(model, [ae.id], 15.0, False, relative=True)
    cmd2.redo()
    assert ae.local_axis_angle == pytest.approx(40.0)
    assert ae.reverse_local_3 is False
    cmd2.undo()
    assert ae.local_axis_angle == pytest.approx(25.0)
    assert ae.reverse_local_3 is True

    # .mf save/load roundtrip
    mf = tmp_path / "area_roundtrip.mf"
    model.save_to_file(str(mf))
    loaded = StructuralModel()
    loaded.load_from_file(str(mf))
    ae_l = loaded.area_elements[ae.id]
    assert ae_l.local_axis_angle == pytest.approx(25.0)
    assert ae_l.reverse_local_3 is True

    # Meshing & Joining propagate local_axis_angle and reverse_local_3
    meshed_n = loaded.mesh_area_elements([ae_l.id], mode="divisions", n=2, m=2)
    assert meshed_n == 1
    assert len(loaded.area_elements) == 4
    for sub_ae in loaded.area_elements.values():
        assert sub_ae.local_axis_angle == pytest.approx(25.0)
        assert sub_ae.reverse_local_3 is True

    joined = loaded.join_area_elements(list(loaded.area_elements.keys()))
    joined_ae = loaded.area_elements[joined["created_area_id"]]
    assert joined_ae.local_axis_angle == pytest.approx(25.0)
    assert joined_ae.reverse_local_3 is True

    # Dialog check (zero inline CSS, proper values)
    dlg = AssignAreaLocalAxisDialog(initial_angle=35.0, initial_reverse_local_3=True)
    assert dlg.get_values() == (35.0, True, False)
    dlg.rb_relative.setChecked(True)
    assert dlg.get_values() == (35.0, True, True)
    dlg.close()


# ---------------------------------------------------------------------------
# DELIVERABLE 2: One-Way vs. Two-Way Tributary Area Slabs
# ---------------------------------------------------------------------------

def _run_tributary_sync(model: StructuralModel):
    """Run TributaryLoadGenerator synchronously (bypassing QThreadPool asynchronicity)."""
    from core.tributary_loads import TributaryLoadGenerator
    from core.tributary_worker import TributaryWorker

    gen = TributaryLoadGenerator(model)
    gen.grid_density = 160
    gen.num_bins = 40

    class _SyncPool:
        def start(self, runnable: TributaryWorker):
            runnable.run()

        def clear(self):
            pass

    gen.thread_pool = _SyncPool()
    gen.distribute_loads_to_frames()
    return gen


def _beam_vertical_load_total(model: StructuralModel, elem_id: int, pattern_name: str) -> float:
    el = model.elements[elem_id]
    L = el.length()
    total = 0.0
    for ld in model.loads:
        if (
            getattr(ld, "is_tributary_generated", False)
            and getattr(ld, "element_id", None) == elem_id
            and getattr(ld, "pattern_name", None) == pattern_name
        ):
            total += float(np.trapz(ld.magnitudes, ld.distances)) * L
    return total


def _build_tributary_bay(
    *,
    lx: float = 6.0,
    ly: float = 4.0,
    load_distribution: str = "One-Way",
    local_axis_angle: float = 0.0,
    reverse_local_3: bool = False,
    load_direction: str = "Gravity",
    pressure: float = 10_000.0,
    include_top_beam: bool = True,
    include_right_beam: bool = True,
):
    model = StructuralModel()
    mat = Material("Conc", E=30e9, nu=0.2, density=0.0, mat_type="Concrete")
    model.add_material(mat)
    bsec = RectangularSection("B30x50", mat, b=0.3, h=0.5)
    model.add_section(bsec)
    ssec = ShellSection(
        "SLAB1", mat, shell_type="Membrane",
        membrane_thickness=0.15, bending_thickness=0.15,
        load_distribution=load_distribution,
    )
    ssec.modeling_type = "Tributary Area"
    model.add_area_section(ssec)
    model.add_load_pattern("LIVE", "LIVE", 0.0)

    n1 = model.add_node(0.0, 0.0, 3.0)
    n2 = model.add_node(lx, 0.0, 3.0)
    n3 = model.add_node(lx, ly, 3.0)
    n4 = model.add_node(0.0, ly, 3.0)

    b_bot = model.add_element(n1, n2, bsec)
    b_right = model.add_element(n2, n3, bsec) if include_right_beam else None
    b_top = model.add_element(n3, n4, bsec) if include_top_beam else None
    b_left = model.add_element(n4, n1, bsec)

    ae = model.add_area_element(
        [n1, n2, n3, n4], ssec,
        local_axis_angle=local_axis_angle,
        reverse_local_3=reverse_local_3,
    )
    model.assign_area_uniform_load(ae.id, "LIVE", pressure, load_direction=load_direction, mode="add")
    return model, ae, {"bot": b_bot, "right": b_right, "top": b_top, "left": b_left}


def test_tributary_one_way_vs_two_way_conservation_and_angles(tmp_path):
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.area_section_dialog import TributarySlabSectionDialog

    app = QApplication.instance() or QApplication([])

    # 1) One-Way at 0 deg (Local 1 = +X): beams parallel to X (bot/top) get 0; left/right split 50/50
    m0, ae0, b0 = _build_tributary_bay(lx=6.0, ly=4.0, load_distribution="One-Way", local_axis_angle=0.0, pressure=10_000.0)
    _run_tributary_sync(m0)
    expected_total = -10_000.0 * 6.0 * 4.0  # -240,000 N (downward Global Z)

    f_bot = _beam_vertical_load_total(m0, b0["bot"].id, "LIVE")
    f_top = _beam_vertical_load_total(m0, b0["top"].id, "LIVE")
    f_left = _beam_vertical_load_total(m0, b0["left"].id, "LIVE")
    f_right = _beam_vertical_load_total(m0, b0["right"].id, "LIVE")

    assert abs(f_bot) == 0.0
    assert abs(f_top) == 0.0
    assert np.isclose(f_left, expected_total / 2.0, rtol=1e-10)
    assert np.isclose(f_right, expected_total / 2.0, rtol=1e-10)
    assert np.isclose(f_bot + f_top + f_left + f_right, expected_total, rtol=1e-10)
    assert ae0.id in m0.tributary_visuals["heatmap"]
    assert len(m0.tributary_visuals["heatmap"][ae0.id]["faces"]) > 0

    # 2) One-Way at 90 deg (Local 1 = +Y): left/right get 0; bot/top split 50/50
    m90, _, b90 = _build_tributary_bay(lx=6.0, ly=4.0, load_distribution="One-Way", local_axis_angle=90.0, pressure=10_000.0)
    _run_tributary_sync(m90)
    assert abs(_beam_vertical_load_total(m90, b90["left"].id, "LIVE")) == 0.0
    assert abs(_beam_vertical_load_total(m90, b90["right"].id, "LIVE")) == 0.0
    assert np.isclose(_beam_vertical_load_total(m90, b90["bot"].id, "LIVE"), expected_total / 2.0, rtol=1e-10)
    assert np.isclose(_beam_vertical_load_total(m90, b90["top"].id, "LIVE"), expected_total / 2.0, rtol=1e-10)

    # 3) One-Way at oblique 35 deg: 100% total vertical load conserved across perimeter beams
    m35, _, b35 = _build_tributary_bay(lx=6.0, ly=4.0, load_distribution="One-Way", local_axis_angle=35.0, pressure=10_000.0)
    _run_tributary_sync(m35)
    tot_35 = sum(_beam_vertical_load_total(m35, b.id, "LIVE") for b in b35.values())
    assert np.isclose(tot_35, expected_total, rtol=1e-10)

    # 4) Cantilevered 3-edge panel (missing right beam, One-Way along X): 100% goes to left beam
    mc, _, bc = _build_tributary_bay(
        lx=6.0, ly=4.0, load_distribution="One-Way", local_axis_angle=0.0,
        pressure=10_000.0, include_right_beam=False,
    )
    _run_tributary_sync(mc)
    assert abs(_beam_vertical_load_total(mc, bc["bot"].id, "LIVE")) == 0.0
    assert abs(_beam_vertical_load_total(mc, bc["top"].id, "LIVE")) == 0.0
    assert np.isclose(_beam_vertical_load_total(mc, bc["left"].id, "LIVE"), expected_total, rtol=1e-10)

    # 5) LOCAL 3 load direction respects reverse_local_3
    ml3_pos, _, bl3p = _build_tributary_bay(
        lx=6.0, ly=4.0, load_distribution="One-Way", reverse_local_3=False,
        load_direction="Local 3", pressure=10_000.0,
    )
    ml3_neg, _, bl3n = _build_tributary_bay(
        lx=6.0, ly=4.0, load_distribution="One-Way", reverse_local_3=True,
        load_direction="Local 3", pressure=10_000.0,
    )
    _run_tributary_sync(ml3_pos)
    _run_tributary_sync(ml3_neg)
    tot_pos = sum(_beam_vertical_load_total(ml3_pos, b.id, "LIVE") for b in bl3p.values())
    tot_neg = sum(_beam_vertical_load_total(ml3_neg, b.id, "LIVE") for b in bl3n.values())
    assert np.isclose(tot_pos, +240_000.0, rtol=1e-10)
    assert np.isclose(tot_neg, -240_000.0, rtol=1e-10)

    # 6) Two-Way backwards compatibility + 100% conservation
    m2, _, b2 = _build_tributary_bay(lx=6.0, ly=4.0, load_distribution="Two-Way", pressure=10_000.0)
    _run_tributary_sync(m2)
    per_beam = [_beam_vertical_load_total(m2, b.id, "LIVE") for b in b2.values()]
    assert all(val < -1e3 for val in per_beam)
    assert np.isclose(sum(per_beam), expected_total, rtol=1e-10)

    # 7) .mf roundtrip of ShellSection.load_distribution + TributarySlabSectionDialog
    mf = tmp_path / "trib_one_way.mf"
    m0.save_to_file(str(mf))
    reloaded = StructuralModel()
    reloaded.load_from_file(str(mf))
    assert reloaded.area_sections["SLAB1"].load_distribution == "One-Way"
    assert reloaded.area_sections["SLAB1"].modeling_type == "Tributary Area"

    dlg = TributarySlabSectionDialog(reloaded, reloaded.area_sections["SLAB1"])
    assert dlg.load_dist_combo.currentData() == "One-Way"
    assert dlg.load_dist_combo.count() == 2
    dlg.close()


# ---------------------------------------------------------------------------
# DELIVERABLE 3: Joint Local Axes (Native vs. OpenSees Parity + UI)
# ---------------------------------------------------------------------------

def _build_inclined_roller_model(
    *,
    angle_b_deg: float = 30.0,
    active_dofs=None,
    load_z: float = -100_000.0,
    include_mass: bool = False,
):
    """Simply supported 2-segment beam (0 -> 2 -> 4 m) with pin at Node 1
    and an inclined roller (U3_local restrained, U1_local free) at Node 3."""
    model = StructuralModel()
    if active_dofs is not None:
        model.active_dofs = list(active_dofs)
    mat = Material("Steel", E=200e9, nu=0.3, density=7850.0 * 9.80665 if include_mass else 0.0, mat_type="Steel")
    model.add_material(mat)
    sec = RectangularSection("B20x40", mat, b=0.20, h=0.40)
    model.add_section(sec)

    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(2.0, 0.0, 0.0)
    n3 = model.add_node(4.0, 0.0, 0.0)

    n1.restraints = [True, True, True, True, False, True]
    # Inclined roller at Node 3: restrained normal to incline (Local 3) and out-of-plane (Local 2)
    n3.local_axes_angles = (0.0, angle_b_deg, 0.0)
    n3.restraints = [False, True, True, False, False, False]

    if include_mass:
        n2.mass = [5000.0, 5000.0, 5000.0, 0.0, 0.0, 0.0]
        n3.mass = [2500.0, 2500.0, 2500.0, 0.0, 0.0, 0.0]

    model.add_element(n1, n2, sec)
    model.add_element(n2, n3, sec)

    model.add_load_pattern("P", "LIVE", 0.0)
    model.assign_joint_load(n2.id, "P", fz=load_z, mode="replace", coord_system="GLOBAL")
    return model, (n1.id, n2.id, n3.id)


@pytest.mark.parametrize(
    "active_dofs",
    [
        [True, True, True, True, True, True],
        [True, False, True, False, True, False],
    ],
)
def test_inclined_roller_30deg_linear_static_parity(tmp_path, active_dofs):
    angle_b = 30.0
    model, (n1, n2, n3) = _build_inclined_roller_model(angle_b_deg=angle_b, active_dofs=active_dofs)
    mf = tmp_path / f"roller30_{sum(active_dofs)}.mf"
    model.save_to_file(str(mf))

    nat = _run_native_linear(mf, "P")
    osr = _run_opensees_linear(mf, "P")

    R3 = joint_rotation_matrix((0.0, angle_b, 0.0))
    e1, _e2, e3 = R3[0], R3[1], R3[2]

    for label, res in (("Native", nat), ("OpenSees", osr)):
        u3 = _get_vec(res["displacements"], n3)[:3]
        r3 = _get_vec(res["reactions"], n3)[:3]
        r1 = _get_vec(res["reactions"], n1)[:3]

        # Kinematic constraint: zero motion normal to incline, nonzero along incline
        assert abs(float(np.dot(u3, e3))) < 1e-8, f"{label}: u3·e3={np.dot(u3, e3)}"
        assert abs(float(np.dot(u3, e1))) > 1e-6, f"{label}: roller failed to slide along e1"

        # Reaction must be purely along e3 (zero tangential reaction along e1)
        assert abs(float(np.dot(r3, e1))) < 1e-3, f"{label}: r3·e1={np.dot(r3, e1)}"
        assert np.isclose(r3[0] / r3[2], math.tan(math.radians(angle_b)), rtol=1e-5)

        # Global equilibrium: sum(R) + P = 0
        assert np.isclose(r1[0] + r3[0], 0.0, atol=1e-3)
        assert np.isclose(r1[2] + r3[2], +100_000.0, rtol=1e-5)

    # Strict Native vs OpenSees parity
    for nid in (n1, n2, n3):
        assert np.allclose(_get_vec(nat["displacements"], nid), _get_vec(osr["displacements"], nid), rtol=1e-4, atol=1e-9)
        assert np.allclose(_get_vec(nat["reactions"], nid), _get_vec(osr["reactions"], nid), rtol=1e-4, atol=1e-2)


def test_inclined_roller_30deg_nonlinear_modal_and_time_history_parity(tmp_path):
    from core.model import LoadCase, MassSource

    angle_b = 30.0
    model, (n1, n2, n3) = _build_inclined_roller_model(
        angle_b_deg=angle_b, load_z=-200_000.0, include_mass=True
    )

    # Mass source
    ms = MassSource("MS1")
    ms.include_self_mass = False
    ms.include_patterns = False
    ms.include_nodal_mass = True
    model.mass_sources["MS1"] = ms

    # Nonlinear Static P-Delta case
    nl_pd = LoadCase("NL_PD", "Nonlinear Static")
    nl_pd.loads = [("P", 1.0)]
    nl_pd.geom_nonlin = "P-Delta"
    nl_pd.max_total_steps = 5
    model.add_load_case(nl_pd)

    # Nonlinear Static Large Displacements case
    nl_ld = LoadCase("NL_LD", "Nonlinear Static")
    nl_ld.loads = [("P", 1.0)]
    nl_ld.geom_nonlin = "Large Displacements"
    nl_ld.max_total_steps = 5
    model.add_load_case(nl_ld)

    # Modal case
    mod = LoadCase("MOD", "Modal")
    mod.mass_source = "MS1"
    mod.num_modes = 3
    model.add_load_case(mod)

    # Linear Time History case (sine pulse on pattern P)
    t_vals = np.linspace(0.0, 0.20, 41)
    f_vals = np.sin(2.0 * np.pi * 5.0 * t_vals)
    model.th_functions["SINE"] = {
        "name": "SINE",
        "times": t_vals.tolist(),
        "values": f_vals.tolist(),
    }
    th = LoadCase("TH1", "Time History")
    th.th_subtype = "Linear"
    th.mass_source = "MS1"
    th.th_dt = 0.005
    th.th_duration = 0.20
    th.th_damping_mode = "Rayleigh"
    th.th_zeta = 0.0
    th.th_pattern_loads = [("P", "SINE", 1.0, 0.0)]
    model.add_load_case(th)

    mf = tmp_path / "roller30_multi.mf"
    model.save_to_file(str(mf))

    R3 = joint_rotation_matrix((0.0, angle_b, 0.0))
    e1, e3 = R3[0], R3[2]

    # 1) Nonlinear P-Delta parity
    nat_pd = _run_native_nonlinear(mf, tmp_path / "nat_pd_results.json", "NL_PD")
    os_pd = _run_opensees_nonlinear(mf, tmp_path / "os_pd_results.json", "NL_PD")
    assert os_pd["info"]["opensees_equilibrium"]["status"] == "balanced"
    assert np.allclose(_get_vec(nat_pd["displacements"], n2), _get_vec(os_pd["displacements"], n2), rtol=2e-3, atol=1e-7)
    assert np.allclose(_get_vec(nat_pd["reactions"], n3), _get_vec(os_pd["reactions"], n3), rtol=2e-3, atol=1.0)
    assert abs(float(np.dot(_get_vec(nat_pd["displacements"], n3)[:3], e3))) < 1e-8
    assert abs(float(np.dot(_get_vec(os_pd["displacements"], n3)[:3], e3))) < 1e-7

    # 2) Nonlinear Large Displacements parity
    nat_ld = _run_native_nonlinear(mf, tmp_path / "nat_ld_results.json", "NL_LD")
    os_ld = _run_opensees_nonlinear(mf, tmp_path / "os_ld_results.json", "NL_LD")
    assert os_ld["info"]["opensees_equilibrium"]["status"] == "balanced"
    assert np.allclose(_get_vec(nat_ld["displacements"], n2)[:3], _get_vec(os_ld["displacements"], n2)[:3], rtol=5e-3, atol=1e-6)
    assert np.allclose(_get_vec(nat_ld["reactions"], n3)[:3], _get_vec(os_ld["reactions"], n3)[:3], rtol=5e-3, atol=5.0)

    # 3) Modal parity
    nat_mod = _run_modal(mf, tmp_path / "nat_mod_results.json", "MOD", "native")
    os_mod = _run_modal(mf, tmp_path / "os_mod_results.json", "MOD", "opensees")
    T_nat = [row["T"] for row in nat_mod["tables"]["periods"]]
    T_os = [row["T"] for row in os_mod["tables"]["periods"]]
    assert np.allclose(T_nat, T_os, rtol=2e-3), f"Modal periods mismatch: {T_nat} vs {T_os}"
    # Mode 1 shape & reaction respect inclined roller constraint
    for res_m in (nat_mod, os_mod):
        phi3 = _get_vec(res_m["mode_shapes"]["Mode 1"], n3)[:3]
        assert abs(float(np.dot(phi3, e3))) < 1e-6 * max(1.0, float(np.linalg.norm(phi3)))
        mr3 = _get_vec(res_m["mode_reactions"]["Mode 1"], n3)[:3]
        assert abs(float(np.dot(mr3, e1))) < 1e-3 * max(1.0, float(np.linalg.norm(mr3)))

    # 4) Linear Time History parity
    nat_th = _run_time_history(mf, tmp_path / "nat_th_results.json", "TH1", "native")
    os_th = _run_time_history(mf, tmp_path / "os_th_results.json", "TH1", "opensees")
    assert os_th["info"]["opensees_dynamic_equilibrium"]["status"] == "balanced"

    nat_hist_path = Path(nat_th["info"].get("history_file") or nat_th["info"].get("history_npz") or (tmp_path / "nat_th_TH_history.npz"))
    os_hist_path = Path(os_th["info"].get("history_file") or os_th["info"].get("history_npz") or next(tmp_path.glob("os_th*history*.npz")))
    nat_hist = np.load(nat_hist_path)
    os_hist = np.load(os_hist_path)
    u2_nat_t = nat_hist[f"node_{n2}"][:, 2]
    u2_os_t = os_hist[f"node_{n2}"][:, 2]
    assert np.max(np.abs(u2_nat_t)) > 1e-5
    assert np.allclose(u2_nat_t, u2_os_t, rtol=1e-2, atol=1e-6)
    # Normal displacement at inclined roller stays ~0 at every time step
    u3_nat_norm = nat_hist[f"node_{n3}"][:, :3] @ e3
    u3_os_norm = os_hist[f"node_{n3}"][:, :3] @ e3
    assert float(np.max(np.abs(u3_nat_norm))) < 1e-9
    assert float(np.max(np.abs(u3_os_norm))) < 1e-7
    # Base reaction X/Z parity
    assert np.allclose(
        nat_hist["base_reaction_history"][:, :3],
        os_hist["base_reaction_history"][:, :3],
        rtol=2e-2,
        atol=50.0,
    )


def test_joint_local_axes_3d_compound_loads_springs_and_imposed_displacements_parity(tmp_path):
    angles = (35.0, -20.0, 15.0)
    R = joint_rotation_matrix(angles)
    T6 = joint_transform_6x6(angles)
    assert np.allclose(R @ R.T, np.eye(3), atol=1e-14)
    assert np.isclose(np.linalg.det(R), 1.0, atol=1e-14)

    # Part A: 3D Cantilever with rotated tip node carrying LOCAL load + anisotropic LOCAL spring
    def _make_cantilever(use_local_definition: bool):
        model = StructuralModel()
        mat = Material("Steel", E=200e9, nu=0.3, density=0.0, mat_type="Steel")
        model.add_material(mat)
        sec = RectangularSection("B15x30", mat, b=0.15, h=0.30)
        model.add_section(sec)
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(3.0, 0.0, 0.0)
        n1.restraints = [True] * 6
        n2.local_axes_angles = angles if use_local_definition else (0.0, 0.0, 0.0)
        model.add_element(n1, n2, sec)
        model.add_load_pattern("L1", "LIVE", 0.0)

        f_local = np.array([15_000.0, -8_000.0, -25_000.0, 2_000.0, -3_000.0, 1_500.0])
        k_local = np.diag([5e6, 2e6, 9e6, 4e5, 8e5, 3e5])

        if use_local_definition:
            n2.spring_matrix = k_local.copy()
            n2.spring_coord_system = "LOCAL"
            model.assign_joint_load(n2.id, "L1", *f_local.tolist(), mode="replace", coord_system="LOCAL")
        else:
            n2.spring_matrix = T6.T @ k_local @ T6
            n2.spring_coord_system = "GLOBAL"
            f_glob = T6.T @ f_local
            model.assign_joint_load(n2.id, "L1", *f_glob.tolist(), mode="replace", coord_system="GLOBAL")
        return model, n1.id, n2.id

    m_loc, n1_l, n2_l = _make_cantilever(True)
    m_glo, n1_g, n2_g = _make_cantilever(False)
    f_loc = tmp_path / "cant_loc.mf"
    f_glo = tmp_path / "cant_glo.mf"
    m_loc.save_to_file(str(f_loc))
    m_glo.save_to_file(str(f_glo))

    nat_loc = _run_native_linear(f_loc, "L1")
    nat_glo = _run_native_linear(f_glo, "L1")
    os_loc = _run_opensees_linear(f_loc, "L1")
    os_glo = _run_opensees_linear(f_glo, "L1")

    for res_a, res_b in ((nat_loc, nat_glo), (nat_loc, os_loc), (os_loc, os_glo)):
        assert np.allclose(_get_vec(res_a["displacements"], n2_l), _get_vec(res_b["displacements"], n2_g), rtol=1e-5, atol=1e-10)
        assert np.allclose(_get_vec(res_a["reactions"], n1_l), _get_vec(res_b["reactions"], n1_g), rtol=1e-5, atol=1e-2)
        assert np.allclose(_get_vec(res_a["reactions"], n2_l), _get_vec(res_b["reactions"], n2_g), rtol=1e-5, atol=1e-2)

    # Part B: Imposed Displacements (LOCAL and GLOBAL) on a 30-deg inclined roller (propped cantilever -> real reaction)
    for cs in ("LOCAL", "GLOBAL"):
        m_imp, (i1, i2, i3) = _build_inclined_roller_model(angle_b_deg=30.0, load_z=0.0)
        m_imp.nodes[i1].restraints = [True] * 6
        m_imp.assign_joint_load(i2, "P", mode="delete")
        m_imp.assign_ground_displacement(i3, "P", uz=0.015, mode="replace", coord_system=cs)
        f_imp = tmp_path / f"imp_{cs}.mf"
        m_imp.save_to_file(str(f_imp))

        nat_i = _run_native_linear(f_imp, "P")
        os_i = _run_opensees_linear(f_imp, "P")

        e3_30 = joint_rotation_matrix((0.0, 30.0, 0.0))[2]
        expected_u3_dot_e3 = 0.015 if cs == "LOCAL" else 0.015 * float(e3_30[2])
        assert np.isclose(float(np.dot(_get_vec(nat_i["displacements"], i3)[:3], e3_30)), expected_u3_dot_e3, rtol=1e-6)
        assert np.linalg.norm(_get_vec(nat_i["reactions"], i3)[:3]) > 1e4
        assert np.allclose(_get_vec(nat_i["displacements"], i2), _get_vec(os_i["displacements"], i2), rtol=1e-4, atol=1e-9)
        assert np.allclose(_get_vec(nat_i["displacements"], i3), _get_vec(os_i["displacements"], i3), rtol=1e-4, atol=1e-9)
        assert np.allclose(_get_vec(nat_i["reactions"], i3), _get_vec(os_i["reactions"], i3), rtol=1e-4, atol=1.0)


def test_joint_local_axes_persistence_undo_dialogs_and_rotated_visuals(tmp_path):
    from PyQt6.QtWidgets import QApplication
    from app.commands import (
        CmdAssignJointDisplacement,
        CmdAssignJointLoad,
        CmdAssignJointLocalAxes,
        CmdAssignJointSpring,
    )
    from app.dialogs.assign_displacement_dialog import AssignJointDisplacementDialog
    from app.dialogs.assign_joint_local_axis_dialog import AssignJointLocalAxisDialog
    from app.dialogs.assign_load_dialog import AssignJointLoadDialog
    from app.dialogs.assign_spring_dialog import AssignJointSpringDialog
    from app.graphic._vbo_supports import build_boundary_visuals

    app = QApplication.instance() or QApplication([])
    for dlg_file in (
        "assign_joint_local_axis_dialog.py",
        "assign_load_dialog.py",
        "assign_displacement_dialog.py",
        "assign_spring_dialog.py",
    ):
        _assert_no_inline_css_in_source(ROOT / "app" / "dialogs" / dlg_file)

    model = StructuralModel()
    model.add_load_pattern("DEAD", "DEAD", 1.0)
    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(4.0, 0.0, 0.0)
    n1.restraints = [False, False, True, False, False, False]
    n2.restraints = [False, False, True, False, False, False]

    # Undo/Redo joint local axes
    cmd_ax = CmdAssignJointLocalAxes(model, [n2.id], (10.0, 30.0, -5.0))
    cmd_ax.redo()
    assert n2.local_axes_angles == pytest.approx((10.0, 30.0, -5.0))
    assert n2.is_rotated is True
    cmd_ax.undo()
    assert n2.local_axes_angles == pytest.approx((0.0, 0.0, 0.0))
    assert n2.is_rotated is False
    cmd_ax.redo()

    # Undo/Redo LOCAL joint load, displacement, and spring
    cmd_ld = CmdAssignJointLoad(model, None, [n2.id], "DEAD", 1000.0, 0, 0, 0, 0, 0, "replace", coord_system="LOCAL")
    cmd_ld.redo()
    assert model.loads[-1].coord_system == "LOCAL"
    cmd_ld.undo()
    assert len(model.loads) == 0
    cmd_ld.redo()

    cmd_dp = CmdAssignJointDisplacement(model, None, [n2.id], "DEAD", 0, 0, 0.01, 0, 0, 0, "replace", coord_system="LOCAL")
    cmd_dp.redo()
    assert model.loads[-1].coord_system == "LOCAL"

    cmd_sp = CmdAssignJointSpring(model, None, [n2.id], np.diag([1e5, 0, 0, 0, 0, 0]), "replace", spring_coord_system="GLOBAL")
    cmd_sp.redo()
    assert n2.spring_coord_system == "GLOBAL"
    cmd_sp.undo()
    assert n2.spring_coord_system == "LOCAL"
    cmd_sp.redo()

    # .mf save/load roundtrip
    mf = tmp_path / "joint_roundtrip.mf"
    model.save_to_file(str(mf))
    loaded = StructuralModel()
    loaded.load_from_file(str(mf))
    assert loaded.nodes[n2.id].local_axes_angles == pytest.approx((10.0, 30.0, -5.0))
    assert loaded.nodes[n2.id].spring_coord_system == "GLOBAL"
    assert [ld.coord_system for ld in loaded.loads] == ["LOCAL", "LOCAL"]

    # Rotated support visuals differ cleanly from unrotated roller visuals
    n2.spring_matrix = None
    n2.local_axes_angles = (0.0, 30.0, 0.0)
    mesh_unrot, _ = build_boundary_visuals({n1.id: n1}, scale=0.1)
    mesh_rot, _ = build_boundary_visuals({n2.id: n2}, scale=0.1)
    assert mesh_unrot is not None and mesh_rot is not None
    v_unrot = mesh_unrot.opts["meshdata"].vertexes() - np.array([n1.x, n1.y, n1.z])
    v_rot = mesh_rot.opts["meshdata"].vertexes() - np.array([n2.x, n2.y, n2.z])
    R30 = joint_rotation_matrix((0.0, 30.0, 0.0))
    assert np.allclose(v_rot, v_unrot @ R30, atol=1e-5)

    # Dialogs instantiate cleanly & switch labels between GLOBAL and LOCAL
    from PyQt6.QtWidgets import QWidget

    fake_mw = QWidget()
    fake_mw.model = model
    fake_mw.selected_node_ids = [n2.id]
    fake_mw.selected_ids = []
    dlg_ax = AssignJointLocalAxisDialog(initial_angles=(0.0, 30.0, 0.0))
    assert dlg_ax.get_angles() == (0.0, 30.0, 0.0)
    assert "+0.5000" in dlg_ax.lbl_axis3.text()
    dlg_ax.reset_to_global()
    assert dlg_ax.get_angles() == (0.0, 0.0, 0.0)
    dlg_ax.close()

    dlg_ld = AssignJointLoadDialog(fake_mw)
    assert dlg_ld.coord_combo.currentText() == "GLOBAL"
    dlg_ld.coord_combo.setCurrentText("LOCAL")
    assert "Local 1" in dlg_ld.lbl_fx.text()
    dlg_ld.close()

    dlg_dp = AssignJointDisplacementDialog(fake_mw)
    assert dlg_dp.coord_combo.currentText() == "GLOBAL"
    dlg_dp.coord_combo.setCurrentText("LOCAL")
    assert "Local 3" in dlg_dp.lbl_uz.text()
    dlg_dp.close()

    dlg_sp = AssignJointSpringDialog(fake_mw)
    assert dlg_sp.coord_combo.currentText() == "LOCAL"
    assert "Local 1" in dlg_sp.lbl_k[0].text()
    dlg_sp.coord_combo.setCurrentText("GLOBAL")
    assert "Global X" in dlg_sp.lbl_k[0].text()
    dlg_sp.close()


def test_canvas_draw_local_axes_and_cmd_replicate_propagation():
    """Verify _draw_local_axes honors separate Frame / Area / Joint Local Axes toggles
    (with Joint Local Axes showing ALL visible joints, both unrotated and rotated),
    ViewOptionsDialog round-trips all 3 toggles, and CmdReplicate propagates local axes."""
    import ast
    from PyQt6.QtWidgets import QApplication, QWidget
    from app.commands import CmdReplicate
    from app.dialogs.view_options_dialog import ViewOptionsDialog

    app = QApplication.instance() or QApplication([])

    model = StructuralModel()
    mat = Material("Conc", E=30e9, nu=0.2, density=0.0, mat_type="Concrete")
    model.add_material(mat)
    fsec = RectangularSection("B30x50", mat, b=0.3, h=0.5)
    model.add_section(fsec)
    sec = ShellSection("S1", mat, "Shell - Thin", 0.2, 0.2)
    model.add_area_section(sec)

    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(4.0, 0.0, 0.0)
    n3 = model.add_node(4.0, 3.0, 0.0)
    n4 = model.add_node(0.0, 3.0, 0.0)
    n2.local_axes_angles = (0.0, 30.0, 0.0)
    model.add_element(n1, n2, fsec)
    ae = model.add_area_element([n1, n2, n3, n4], sec, local_axis_angle=45.0, reverse_local_3=True)

    # Extract MCanvas3D._draw_local_axes and _get_consistent_axes
    canvas_src = (ROOT / "app" / "canvas.py").read_text(encoding="utf-8")
    tree = ast.parse(canvas_src)
    extracted = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in ("_draw_local_axes", "_get_consistent_axes"):
            extracted[node.name] = ast.get_source_segment(canvas_src, node)
    assert "_draw_local_axes" in extracted and "_get_consistent_axes" in extracted

    import pyqtgraph.opengl as gl
    from OpenGL.GL import GL_BLEND, GL_DEPTH_TEST, GL_ONE_MINUS_SRC_ALPHA, GL_SRC_ALPHA
    ns = {
        "np": np,
        "gl": gl,
        "GL_BLEND": GL_BLEND,
        "GL_SRC_ALPHA": GL_SRC_ALPHA,
        "GL_ONE_MINUS_SRC_ALPHA": GL_ONE_MINUS_SRC_ALPHA,
        "GL_DEPTH_TEST": GL_DEPTH_TEST,
    }
    import app.graphic.opensees_section_overlay as _oso
    sys.modules.setdefault("graphic.opensees_section_overlay", _oso)
    exec(extracted["_get_consistent_axes"], ns)
    exec(extracted["_draw_local_axes"], ns)

    class _StubCanvas:
        def __init__(self, show_frames=False, show_areas=False, show_joints=False):
            self.added = []
            self.show_local_axes = show_frames
            self.show_area_local_axes = show_areas
            self.show_joint_local_axes = show_joints

        _get_consistent_axes = ns["_get_consistent_axes"]

        def _vo_state(self, kind, oid):
            return 2

        def _is_visible(self, x, y, z):
            return True

        def _node_vis(self, node):
            return 2

        def addItem(self, item):
            self.added.append(item)

    # 1) Frame only -> 1 frame * 3 labels = 3
    s_frame = _StubCanvas(show_frames=True)
    ns["_draw_local_axes"](s_frame, model)
    assert len(s_frame._local_axis_labels) == 3

    # 2) Area only -> 1 area * 3 labels = 3
    s_area = _StubCanvas(show_areas=True)
    ns["_draw_local_axes"](s_area, model)
    assert len(s_area._local_axis_labels) == 3

    # 3) Joint only -> ALL 4 visible nodes (3 unrotated + 1 rotated) * 3 labels = 12
    s_joint = _StubCanvas(show_joints=True)
    ns["_draw_local_axes"](s_joint, model)
    assert len(s_joint._local_axis_labels) == 12

    # 4) All 3 enabled -> 3 + 3 + 12 = 18 labels
    s_all = _StubCanvas(show_frames=True, show_areas=True, show_joints=True)
    ns["_draw_local_axes"](s_all, model)
    assert len(s_all._local_axis_labels) == 18
    assert len(s_all.added) == 1

    # 5) ViewOptionsDialog exposes and round-trips all 3 local-axis toggles
    class _FakeMain(QWidget):
        def __init__(self):
            super().__init__()
            self.model = model
            self.canvas = SimpleNamespace(
                view_extruded=False, show_slabs=True, show_grid=True,
                show_ghost_structure=True, show_joints=True, show_supports=True,
                show_constraints=True, show_releases=True, show_hinges=True,
                show_loads=True, show_tributary_loads=False, show_tributary_heatmap=False,
                show_local_axes=True, show_joint_local_axes=True, show_area_local_axes=False,
                show_opensees_sections=False, opensees_section_case=None,
                load_type_filter="both", visible_load_patterns=[],
            )
            self.active_canvas = self.canvas

    fake_win = _FakeMain()
    dlg_vo = ViewOptionsDialog(fake_win)
    assert dlg_vo.chk_axes.isChecked() is True
    assert dlg_vo.chk_joint_axes.isChecked() is True
    assert dlg_vo.chk_area_axes.isChecked() is False
    dlg_vo.chk_area_axes.setChecked(True)
    dlg_vo.chk_axes.setChecked(False)
    data = dlg_vo.get_data()
    assert data["axes"] is False
    assert data["joint_axes"] is True
    assert data["area_axes"] is True
    dlg_vo.close()
    fake_win.close()

    # Verify CmdReplicate copies area local axes + joint local axes
    fake_mw = SimpleNamespace(draw_both_canvases=lambda: None)
    cmd_rep = CmdReplicate(
        model, fake_mw,
        node_ids=[n2.id], elem_ids=[], area_elem_ids=[ae.id], link_ids=[],
        dx=0.0, dy=0.0, dz=3.0, num=1,
    )
    cmd_rep.redo()
    assert len(cmd_rep.created_area_elem_ids) == 1
    rep_ae = model.area_elements[cmd_rep.created_area_elem_ids[0]]
    assert rep_ae.local_axis_angle == pytest.approx(45.0)
    assert rep_ae.reverse_local_3 is True
    rep_nodes_at_4_0_3 = [
        n for n in model.nodes.values()
        if abs(n.x - 4.0) < 1e-6 and abs(n.y) < 1e-6 and abs(n.z - 3.0) < 1e-6
    ]
    assert len(rep_nodes_at_4_0_3) == 1
    assert rep_nodes_at_4_0_3[0].local_axes_angles == pytest.approx((0.0, 30.0, 0.0))


# ---------------------------------------------------------------------------
# FRAME LOCAL AXIS LOADS: Render, Dialog, Native vs. OpenSees & Force Diagrams
# ---------------------------------------------------------------------------

def test_frame_local_point_loads_and_moments_parity_and_render(tmp_path):
    """Verify Frame Point Forces and Moments in Local 1 / 2 / 3 align with the drawn
    SAP2000 Frame Local Axes (v1, +v3, -v2) across 3D rendering, Native solver,
    OpenSees solver, and ForceDiagramBuilder (both horizontal and 3D rotated beams)."""
    import ast
    from core.force_diagram import ForceDiagramBuilder
    from core.solver.linear_static.main_engine import run_linear_static_analysis
    from core.opensees_port.OS_OP import run_opensees_linear_static

    def _run_both_with_forces(model: StructuralModel, case_name: str, tag: str):
        mf = tmp_path / f"{tag}.mf"
        model.save_to_file(str(mf))
        nat_out = tmp_path / f"{tag}_nat_results.json"
        os_out = tmp_path / f"{tag}_os_results.json"

        assert run_linear_static_analysis(str(mf), str(nat_out), target_case_name=case_name)
        nat_res = json.loads(nat_out.read_text(encoding="utf-8"))
        nat_mat = tmp_path / f"{tag}_nat_matrices.json"

        raw = json.loads(mf.read_text(encoding="utf-8"))
        raw.setdefault("info", {})["analysis_engine"] = "opensees"
        assert run_opensees_linear_static(raw, str(os_out), case_name)
        os_res = json.loads(os_out.read_text(encoding="utf-8"))

        # Recover force diagrams for both Native and OpenSees
        m_nat = StructuralModel()
        m_nat.load_from_file(str(mf))
        m_nat.results = nat_res
        m_nat.has_results = True
        fb_nat = ForceDiagramBuilder(m_nat, component="M2", n_stations=11, matrices_path=str(nat_mat))
        nvm_nat = fb_nat._batch_compute_nvm()

        m_os = StructuralModel()
        m_os.load_from_file(str(mf))
        m_os.results = os_res
        m_os.has_results = True
        fb_os = ForceDiagramBuilder(m_os, component="M2", n_stations=11)
        nvm_os = fb_os._batch_compute_nvm()
        return nat_res, os_res, nvm_nat, nvm_os

    def _make_cantilever(p2=(4.0, 0.0, 0.0), beta=0.0):
        model = StructuralModel()
        mat = Material("Steel", E=200e9, nu=0.3, density=0.0, mat_type="Steel")
        model.add_material(mat)
        # Asymmetric b=0.20, h=0.50 so Major I22 = b*h^3/12 != Minor I33 = h*b^3/12
        sec = RectangularSection("B20x50", mat, b=0.20, h=0.50)
        model.add_section(sec)
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(*p2)
        n1.restraints = [True] * 6
        el = model.add_element(n1, n2, sec, beta)
        model.add_load_pattern("P", "LIVE", 0.0)
        return model, el, n1, n2

    # 1) Local 2 Force (-10 kN) MUST match Global Gravity (+10 kN) identically
    m_grav, el_g, _, n2_g = _make_cantilever()
    m_grav.assign_member_point_load(el_g.id, "P", 10_000.0, 0.5, True, "Global", "Gravity", "Force")
    nat_g, os_g, nvm_nat_g, nvm_os_g = _run_both_with_forces(m_grav, "P", "pt_grav")

    m_loc2, el_2, _, n2_2 = _make_cantilever()
    m_loc2.assign_member_point_load(el_2.id, "P", -10_000.0, 0.5, True, "Local", "2 (Major)", "Force")
    nat_2, os_2, nvm_nat_2, nvm_os_2 = _run_both_with_forces(m_loc2, "P", "pt_loc2")

    u_nat_g = _get_vec(nat_g["displacements"], n2_g.id)
    u_nat_2 = _get_vec(nat_2["displacements"], n2_2.id)
    u_os_2 = _get_vec(os_2["displacements"], n2_2.id)
    assert u_nat_2[2] < -1e-6  # deflects downward in -Z (-Local 2)
    assert abs(u_nat_2[1]) < 1e-12  # zero Y deflection!
    assert np.allclose(u_nat_2, u_nat_g, rtol=1e-9, atol=1e-12)
    assert np.allclose(u_nat_2, u_os_2, rtol=1e-6, atol=1e-11)
    assert np.allclose(_get_vec(nat_2["reactions"], 1), _get_vec(os_2["reactions"], 1), rtol=1e-6, atol=1e-6)
    # Major bending moment M2 (displayed as Moment 3-3) & Shear V3 (Shear 2-2) match Native vs OpenSees
    for comp in ("V3", "M2"):
        assert np.allclose(nvm_nat_2[el_2.id][comp], nvm_nat_g[el_g.id][comp], rtol=1e-6, atol=1e-5)
        assert np.max(np.abs(nvm_nat_2[el_2.id][comp])) > 100.0
        assert np.isclose(nvm_nat_2[el_2.id][comp][0], nvm_os_2[el_2.id][comp][0], rtol=1e-5, atol=1e-4)

    # 2) Local 3 Force (+10 kN) deflects along -Y (+Local 3 = -vy) using Minor inertia
    m_loc3, el_3, _, n2_3 = _make_cantilever()
    m_loc3.assign_member_point_load(el_3.id, "P", 10_000.0, 0.5, True, "Local", "3 (Minor)", "Force")
    nat_3, os_3, nvm_nat_3, nvm_os_3 = _run_both_with_forces(m_loc3, "P", "pt_loc3")
    u_nat_3 = _get_vec(nat_3["displacements"], n2_3.id)
    u_os_3 = _get_vec(os_3["displacements"], n2_3.id)
    assert u_nat_3[1] < -1e-6  # deflects in -Y (+Local 3)
    assert abs(u_nat_3[2]) < 1e-12  # zero Z deflection!
    assert abs(u_nat_3[1]) > abs(u_nat_2[2]) * 4.0  # minor bending (b=0.2) is much softer than major (h=0.5)
    assert np.allclose(u_nat_3, u_os_3, rtol=1e-6, atol=1e-11)
    assert np.isclose(_get_vec(nat_3["reactions"], 1)[1], +10_000.0, rtol=1e-6)  # resists -10 kN in Y
    assert np.allclose(_get_vec(nat_3["reactions"], 1), _get_vec(os_3["reactions"], 1), rtol=1e-6, atol=1e-6)
    for comp in ("V2", "M3"):
        assert np.max(np.abs(nvm_nat_3[el_3.id][comp])) > 100.0
        assert np.isclose(nvm_nat_3[el_3.id][comp][0], nvm_os_3[el_3.id][comp][0], rtol=1e-5, atol=1e-4)

    # 3) Local 1 / 2 / 3 Concentrated Moments on 3D inclined & beta=35 deg beam: Native == OpenSees
    for d_lbl in ("1 (Axial)", "2 (Major)", "3 (Minor)"):
        m_mom, el_m, _, n2_m = _make_cantilever(p2=(3.0, 2.0, 1.5), beta=35.0)
        m_mom.assign_member_point_load(el_m.id, "P", 5_000.0, 0.6, True, "Local", d_lbl, "Moment")
        nat_m, os_m, nvm_nat_m, nvm_os_m = _run_both_with_forces(m_mom, "P", f"pt_mom_{d_lbl[0]}")
        assert np.allclose(_get_vec(nat_m["displacements"], n2_m.id), _get_vec(os_m["displacements"], n2_m.id), rtol=1e-5, atol=1e-11)
        assert np.allclose(_get_vec(nat_m["reactions"], 1), _get_vec(os_m["reactions"], 1), rtol=1e-5, atol=1e-5)

    # 4) Verify _draw_member_point_loads arrow direction matches drawn Frame 1-2-3 axes
    canvas_src = (ROOT / "app" / "canvas.py").read_text(encoding="utf-8")
    tree = ast.parse(canvas_src)
    methods = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in ("_draw_member_point_loads", "_get_consistent_axes"):
            methods[node.name] = ast.get_source_segment(canvas_src, node)
    ns = {"np": np}
    exec(methods["_get_consistent_axes"], ns)
    exec(methods["_draw_member_point_loads"], ns)

    m_vis, el_v, _, _ = _make_cantilever(p2=(3.0, 1.5, 1.0), beta=35.0)
    v1_ax, v2_ax, v3_ax = ns["_get_consistent_axes"](SimpleNamespace(), el_v)
    expected_drawn = {"1 (Axial)": v1_ax, "2 (Major)": v3_ax, "3 (Minor)": -v2_ax}

    for d_lbl, exp_vec in expected_drawn.items():
        m_vis.loads = []
        m_vis.assign_member_point_load(el_v.id, "P", 10_000.0, 0.5, True, "Local", d_lbl, "Force")
        stub = SimpleNamespace(
            show_loads=True,
            load_type_filter="both",
            selected_element_ids=[],
            visible_load_patterns=[],
            _pending_load_line_pos=[],
            _pending_load_line_colors=[],
            _load_glyph_unit=lambda: 1.0,
            _end_states=lambda kind, e: (2, 2),
            _theme_ink_color=lambda a=1.0: (0.0, 0.0, 0.0, a),
            _get_consistent_axes=lambda e: ns["_get_consistent_axes"](SimpleNamespace(), e),
        )
        ns["_draw_member_point_loads"](stub, m_vis)
        tail, tip = np.asarray(stub._pending_load_line_pos[0]), np.asarray(stub._pending_load_line_pos[1])
        arrow_dir = (tip - tail) / np.linalg.norm(tip - tail)
        assert np.allclose(arrow_dir, exp_vec, atol=1e-12), f"{d_lbl}: {arrow_dir} != {exp_vec}"


def test_frame_local_distributed_loads_dialog_render_and_parity(tmp_path):
    """Verify AssignFrameLoadDialog in Coord System='Local' (uniform & trapezoidal
    in Local 1, 2, 3) matches 3D FrameLoadDisplayMixin rendering AND Native vs. OpenSees parity."""
    from PyQt6.QtGui import QUndoStack
    from PyQt6.QtWidgets import QApplication, QWidget
    from app.dialogs.assign_member_load_dialog import AssignFrameLoadDialog
    from tests.test_frame_load_render import FrameCanvas, redraw

    app = QApplication.instance() or QApplication([])

    def _assign_via_dialog(model: StructuralModel, eid: int, direction_label: str,
                           uniform_str: str = "0", trap_vals=None):
        class _Host(QWidget):
            def __init__(self):
                super().__init__()
                self.model = model
                self.selected_ids = [eid]
                self.undo_stack = QUndoStack(self)
                self.status = SimpleNamespace(showMessage=lambda msg: None)
                self.canvas = SimpleNamespace(draw_model=lambda *a, **kw: None)
                self.canvas2 = SimpleNamespace(draw_model=lambda *a, **kw: None)
                self.canvas2_visible = False

            def add_command(self, cmd):
                self.undo_stack.push(cmd)

            def draw_both_canvases(self):
                pass

        host = _Host()
        dlg = AssignFrameLoadDialog(host)
        dlg.combo_coord.setCurrentText("Local")
        dlg.combo_dir.setCurrentText(direction_label)
        dlg.in_uniform.setText(uniform_str)
        if trap_vals is not None:
            for inp, v in zip(dlg.load_inputs, trap_vals):
                inp.setText(str(v))
        assert dlg.apply_loads()
        dlg.close()
        host.close()

    def _build_beam(p2=(4.0, 0.0, 0.0), beta=0.0):
        model = StructuralModel()
        mat = Material("Steel", E=200e9, nu=0.3, density=0.0, mat_type="Steel")
        model.add_material(mat)
        sec = RectangularSection("B20x50", mat, b=0.20, h=0.50)
        model.add_section(sec)
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(*p2)
        n1.restraints = [True] * 6
        el = model.add_element(n1, n2, sec, beta)
        model.add_load_pattern("DEAD", "DEAD", 0.0)
        return model, el, n2

    # 1) Uniform Local 2 (-5 kN/m) == Global Gravity (+5 kN/m) in Native & OpenSees
    m_g, el_g, n2_g = _build_beam()
    m_g.assign_member_load(el_g.id, "DEAD", wz=-5_000.0, coord_system="Global",
                           distances=[0.0, 0.25, 0.75, 1.0], magnitudes=[-5_000.0] * 4,
                           is_relative=True, load_direction="Gravity")
    f_g = tmp_path / "dist_g.mf"
    m_g.save_to_file(str(f_g))
    nat_g = _run_native_linear(f_g, "DEAD")

    m_l2, el_l2, n2_l2 = _build_beam()
    _assign_via_dialog(m_l2, el_l2.id, "2 (Major)", uniform_str="-5")
    f_l2 = tmp_path / "dist_l2.mf"
    m_l2.save_to_file(str(f_l2))
    nat_l2 = _run_native_linear(f_l2, "DEAD")
    os_l2 = _run_opensees_linear(f_l2, "DEAD")
    assert np.allclose(_get_vec(nat_l2["displacements"], n2_l2.id), _get_vec(nat_g["displacements"], n2_g.id), rtol=1e-9, atol=1e-12)
    assert np.allclose(_get_vec(nat_l2["displacements"], n2_l2.id), _get_vec(os_l2["displacements"], n2_l2.id), rtol=1e-6, atol=1e-11)
    assert np.isclose(_get_vec(nat_l2["reactions"], 1)[2], +20_000.0, rtol=1e-6)

    # 2) Trapezoidal Local 2 & Local 3 on rotated 3D beam (beta=35 deg): render + Native vs OpenSees parity
    for d_lbl, exp_idx, exp_sign in (("1 (Axial)", 0, 1.0), ("2 (Major)", 2, 1.0), ("3 (Minor)", 1, -1.0)):
        m_t, el_t, n2_t = _build_beam(p2=(3.0, 2.0, 1.0), beta=35.0)
        _assign_via_dialog(m_t, el_t.id, d_lbl, uniform_str="0", trap_vals=[2, 4, 6, 8])

        # Verify 3D smart renderer draws curtain along drawn Frame Local 1/2/3
        canvas = FrameCanvas(m_t)
        redraw(canvas)
        verts = np.asarray(canvas._pending_load_fill_verts)
        disp = verts[1::2] - verts[::2]
        # For positive load magnitude in direction D, curtain top = base - D * mag * coeff => disp aligns with -D
        unit_disp = disp / np.linalg.norm(disp, axis=1)[:, None]
        raw_axes = canvas._get_consistent_axes(el_t)
        expected_dir = raw_axes[exp_idx] * exp_sign
        assert np.allclose(unit_disp, np.repeat([-expected_dir], len(unit_disp), axis=0), atol=1e-12), d_lbl

        # Verify Native vs OpenSees parity
        f_t = tmp_path / f"dist_trap_{d_lbl[0]}.mf"
        m_t.save_to_file(str(f_t))
        nat_t = _run_native_linear(f_t, "DEAD")
        os_t = _run_opensees_linear(f_t, "DEAD")
        # Piecewise-constant trapezoidal approximation in OpenSees matches Native to < 1%
        assert np.allclose(_get_vec(nat_t["displacements"], n2_t.id), _get_vec(os_t["displacements"], n2_t.id), rtol=1e-2, atol=1e-9)
        assert np.allclose(_get_vec(nat_t["reactions"], 1), _get_vec(os_t["reactions"], 1), rtol=2e-2, atol=20.0)


