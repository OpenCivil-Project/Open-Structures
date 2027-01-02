"""Round-trip the representative sections, then compare the drawing with live fibers."""
import copy
import json
import math
import os
from pathlib import Path
import sys
import tempfile

import numpy as np

from validation.peerV3.prepare_specimen import HERE, _manifest_row, _folder
from validation.peerV3 import source_model
from validation.peerV3.campaign_mesh import configure
from validation.peerV3.runtime import require_runtime


def verify():
    require_runtime()
    # The ordinary OpenCivil runner imports its shared exception module by name.
    sys.path.insert(0, str(HERE.parents[1] / "core" / "solver" / "linear_static"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from app.dialogs.section_dialog import AddSectionDialog
    from app.dialogs.reinforcement_dialog import ReinforcementDialog
    from app.dialogs.material_dialog import ManderDataDialog
    from core.model import StructuralModel
    from core.properties import ManderConfinementData, compute_rebar_positions
    from core.opensees_port.OS_OP import OpenCivilToOpenSees
    from core.opensees_port.os_nonlinear import ConfinementError, NonlinearSectionBuilder
    import openseespy.opensees as ops
    app = QApplication.instance() or QApplication([])
    reports = {}
    for sid in (186, 175, 18, 260, 348):
        folder = _folder(_manifest_row(sid))
        path = folder / "baseline.mf"
        raw = json.loads(path.read_text(encoding="utf8"))
        sec = raw["sections"][0]
        case = raw["load_cases"][-1]["opensees"]
        mode = case["fiber_mesh_mode"]
        converter = OpenCivilToOpenSees(raw)
        converter.enable_nonlinear("Corotational", case["fiber_size_ratio"], case["n_int_pts"],
                                   hinge=case["integration"], fiber_mesh_mode=mode, bar_slip=case["bar_slip"])
        converter.build_model()
        axes = converter._element_geometry(1)["axes"]
        builder = converter._nl_builder
        preview = builder.preview_section(sec["name"], local_axes=axes)
        live = np.asarray(ops.eleResponse(1, "section", 1, "fiberData2")).reshape(-1, 6)[:, :3]
        planned = np.array([[f["y"], f["z"], f["area"]] for f in preview["fibers"]])
        np.testing.assert_allclose(live, planned, rtol=1e-12, atol=2e-15)
        expected = raw["peer_validation"]["planned_mesh"]["frames"][0]
        assert len(live) == expected["fiber_count"]
        ties = preview["reinforcement_geometry"]["ties"]
        row = reports[sid] = dict(shape=sec["type"], mesh=mode, dofs=raw["info"]["active_dofs"],
            live_fibers=len(live), bars=len(builder.plan_section(sec["name"]).bars),
            closed_paths=len(ties["paths"]), open_shanks=len(ties["segments"]), live_matches_preview=True)
        if sid in (260, 348):
            assert mode == "grid" and all(row["dofs"]) and all(p["kind"] == "circ" for p in expected["patches"])
            assert bool(getattr(builder.plan_section(sec["name"]), "cap_cells", [])) == (sid == 260)
            ops.wipe()
            continue
        model = StructuralModel("Round trip")
        model.load_from_file(str(path))
        section = model.sections[sec["name"]]
        reinf = section.reinforcement
        calc = raw["materials"][0]["nonlinear"]["os_confinement_model"]
        editor = ReinforcementDialog(model, "rectangular", reinf, confinement_model=calc)
        assert editor.directional_covers and editor.column_covers() == (reinf.clear_cover, reinf.clear_cover_local3)
        editor._save()
        assert editor.result_data.to_dict() == reinf.to_dict()
        section.reinforcement = editor.result_data
        drawing = AddSectionDialog(model, section_data=section)
        drawing.update_preview()
        shapes = drawing.preview_widget.params
        np.testing.assert_allclose(shapes["rebars"], preview["reinforcement_geometry"]["rebars"], atol=1e-14)
        assert shapes["tie_geometry"] == ties
        bounds = builder.plan_section(sec["name"]).patches[0]["geom"]
        core = np.array([bounds[2]-bounds[0], bounds[3]-bounds[1]])
        row["covers_local2_local3_mm"] = [v*1000 for v in editor.column_covers()]
        row["core_b_h_mm"] = (core*1000).tolist()
        row["positive_corner_local2_local3_mm"] = [max(abs(b[i])*1000 for b in shapes["rebars"]) for i in (0,1)]
        geometry = ManderDataDialog(model, ManderConfinementData(), raw["materials"][0]["fy"],
                                    "MPa", 1e-6, "mm", 1000., confinement_model=calc)
        geometry.combo_frame_sec.setCurrentText(sec["name"])
        geometry.radio_frame.setChecked(True)
        geometry._on_frame_sec_changed()
        np.testing.assert_allclose([float(w.text()) for w in (geometry.edit_x_spacing, geometry.edit_y_spacing)],
                                   core*1000, atol=1e-6)
        with tempfile.TemporaryDirectory() as temp:
            saved = Path(temp) / "saved.mf"
            model.save_to_file(str(saved))
            restored = StructuralModel("Reloaded")
            restored.load_from_file(str(saved))
            assert restored.sections[sec["name"]].reinforcement.to_dict() == reinf.to_dict()
        if sid == 186:
            old = copy.deepcopy(raw)
            del old["sections"][0]["reinforcement"]["clear_cover_local3"]
            old_builder = NonlinearSectionBuilder(old, fiber_mesh_mode=mode, fiber_size_ratio=case["fiber_size_ratio"])
            assert old_builder.preview_section(sec["name"], local_axes=axes) == preview
            from core.properties import ReinforcementData
            legacy = ReinforcementDialog(model, "rectangular", ReinforcementData.from_dict(old["sections"][0]["reinforcement"]))
            assert legacy.shared_cover.isChecked() and not legacy.col_cover3.isEnabled()
            legacy.col_cover.setText("0.03")
            assert legacy.column_covers() == (.03, .03)
            row["legacy_shared_cover_parity"] = True
        if sid == 175:
            np.testing.assert_allclose(row["core_b_h_mm"], [113.5,128.1])
            np.testing.assert_allclose(row["positive_corner_local2_local3_mm"], [44.05,51.35])
            # Independent native PEER coordinates use coord3 for width and coord2 for depth.
            sys.path.insert(0, str(source_model.PEER_ROOT))
            from validation.peer import build_peer_native as native
            src = source_model.PEER_ROOT / _manifest_row(sid)["folder"]
            nf, _, nd = native.fibers_from_metadata(native.load_rectangular_specimen(src),3)
            np.testing.assert_allclose(nd, core)
            np.testing.assert_allclose(sorted((f["coord3"],f["coord2"]) for f in nf if f["material"] == "PEER_corner"),
                                       sorted((y,z) for y,z,_ in shapes["rebars"]))
            before = compute_rebar_positions(section, model.rebar_sizes)
            model.analysis_engine = "native"
            native_editor = ReinforcementDialog(model, "rectangular", reinf)
            assert not native_editor.directional_covers and native_editor.col_tie_layout.findData("rect_j_hooks") < 0
            native_editor._save()
            assert native_editor.result_data.clear_cover_local3 == reinf.clear_cover_local3
            reinf.clear_cover_local3 = None
            assert compute_rebar_positions(section, model.rebar_sizes) == before
            model.analysis_engine = "opensees"
            row["native_parity"] = True
            tilted = copy.deepcopy(raw)
            tilted["info"]["active_dofs"] = [True]*6
            tilted["elements"][0]["beta"] = 45.
            fallback = configure(tilted, {"shape":"rectangular","comments":""})
            assert fallback["mode"] == "grid" and all(fallback["active_dofs"])
            row["oblique_fallback"] = fallback["fallback"]
        if sid == 18:
            assert row["closed_paths"] == 1 and row["open_shanks"] == 2
            assert editor.col_tie_layout.currentData() == geometry.combo_tie_layout.currentData() == "rect_j_hooks"
            geometry._pull_into_data()
            assert geometry.data.tie_supported_x == geometry.data.tie_supported_y == [0,1,2]
            for bad in ("Mander","SaatciogluRazvi"):
                other = copy.deepcopy(raw)
                other["materials"][0]["nonlinear"]["os_confinement_model"] = bad
                try:
                    NonlinearSectionBuilder(other).preflight_confinement()
                except ConfinementError:
                    pass
                else:
                    raise AssertionError("Incompatible RJ confinement was accepted")
            derived = builder.plan_section(sec["name"]).concrete["core"]["params"]["confinement"]
            assert math.isclose(derived["open_shank_length_m"], .616)
            assert math.isclose(derived["rho_s"], math.pi*.012**2/4 * 1.848/(.308**2*.08))
            model.analysis_engine = "native"
            native_editor = ReinforcementDialog(model, "rectangular", reinf)
            assert native_editor.col_tie_layout.findData("rect_j_hooks") < 0
            native_editor._save()
            assert native_editor.result_data.to_dict() == reinf.to_dict()
            native_editor.close()
            row["calculator"] = calc
            row["geometric_rho_s"] = derived["rho_s"]
        editor.close()
        drawing.close()
        geometry.close()
        ops.wipe()
    # Check the non-square geometry independently of the unresolved rig note.
    spec = source_model.load_specimen(source_model.PEER_ROOT / _manifest_row(229)["folder"])
    m = source_model.build_model(spec)
    patch = NonlinearSectionBuilder(m).plan_section("PEER_section").patches[0]["geom"]
    wh = [(patch[2]-patch[0])*1000, (patch[3]-patch[1])*1000]
    np.testing.assert_allclose(wh, [95.3, 241.3])
    assert (_folder(_manifest_row(229)) / "unsupported.json").is_file()
    reports[229] = {"geometry_only":True, "core_b_h_mm":wh, "gross_b_h_mm":[152.4,304.8],
                    "covers_local2_local3_mm":[25.4,28.6], "blocked_reason":spec["comments"]}
    return reports


if __name__ == "__main__":
    from validation.peerV3.artifacts import _write_json
    report = verify()
    _write_json(HERE / "reports" / "sections.json", report)
    print(json.dumps(report, indent=2))
