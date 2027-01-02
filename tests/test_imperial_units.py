"""Step 1 tests: Imperial display units (kip, in, ft, ksi, in/s^2) with strict SI storage."""
import json
import os
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.model import LoadCase, StructuralModel
from core.properties import Material, RectangularSection, ReinforcementData
from core.units import (
    FORCE_SCALES,
    LENGTH_SCALES,
    UNIT_SYSTEMS,
    make_unit_converter,
    stress_unit_label,
    unit_registry,
)

KIP_TO_N = 4448.2216152605
IN_TO_M = 0.0254
FT_TO_M = 0.3048
KSI_TO_PA = KIP_TO_N / (IN_TO_M ** 2)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def restore_unit_registry():
    prev = unit_registry.current_unit_label
    try:
        yield
    finally:
        unit_registry.set_unit_system(prev)


def test_exact_imperial_conversions_and_labels():
    assert "kip, ft, F" in UNIT_SYSTEMS
    assert "kip, in, F" in UNIT_SYSTEMS

    conv_in = make_unit_converter("kip, in, F")
    assert conv_in.force_unit_name == "kip"
    assert conv_in.length_unit_name == "in"
    assert conv_in.pressure_unit == "ksi"
    assert conv_in.acceleration_unit == "in/s\u00b2"
    assert conv_in.distributed_load_unit == "kip/in"

    assert conv_in.from_display_length(1.0) == pytest.approx(IN_TO_M, rel=1e-15)
    assert conv_in.to_display_length(IN_TO_M) == pytest.approx(1.0, rel=1e-15)
    assert conv_in.from_display_force(1.0) == pytest.approx(KIP_TO_N, rel=1e-15)
    assert conv_in.to_display_force(KIP_TO_N) == pytest.approx(1.0, rel=1e-15)
    assert conv_in.from_display_pressure(1.0) == pytest.approx(KSI_TO_PA, rel=1e-15)
    assert conv_in.to_display_pressure(KSI_TO_PA) == pytest.approx(1.0, rel=1e-15)
    assert conv_in.from_display_acceleration(9.80665 / IN_TO_M) == pytest.approx(9.80665, rel=1e-15)
    assert conv_in.to_display_acceleration(9.80665) == pytest.approx(9.80665 / IN_TO_M, rel=1e-15)

    conv_ft = make_unit_converter("kip, ft, F")
    assert conv_ft.pressure_unit == "kip/ft\u00b2"
    assert conv_ft.acceleration_unit == "ft/s\u00b2"
    assert conv_ft.from_display_length(1.0) == pytest.approx(FT_TO_M, rel=1e-15)
    assert conv_ft.to_display_length(FT_TO_M) == pytest.approx(1.0, rel=1e-15)

    assert stress_unit_label("kN", "m") == "kN/m\u00b2"
    assert stress_unit_label("N", "mm") == "N/mm\u00b2"
    assert stress_unit_label("kip", "in") == "ksi"
    assert stress_unit_label("lb", "in") == "psi"
    assert set(FORCE_SCALES) == {"N", "kN", "kgf", "Tonf", "kip"}
    assert set(LENGTH_SCALES) == {"m", "cm", "mm", "ft", "in"}


def test_mf_roundtrip_keeps_strict_si_under_kip_in(tmp_path):
    unit_registry.set_unit_system("kip, in, F")
    model = StructuralModel("ImperialFrame")
    mat = Material("C4", E=3605.0 * KSI_TO_PA, nu=0.2, density=0.150 * KIP_TO_N / (FT_TO_M ** 3), mat_type="concrete", fy=4.0 * KSI_TO_PA)
    model.add_material(mat)
    sec = RectangularSection("C12x12", mat, b=12.0 * IN_TO_M, h=12.0 * IN_TO_M)
    model.add_section(sec)
    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(0.0, 0.0, 120.0 * IN_TO_M)
    model.add_element(n1, n2, sec)
    model.assign_joint_load(n2.id, "DEAD", fx=10.0 * KIP_TO_N)

    mf = tmp_path / "imp.mf"
    model.save_to_file(str(mf))
    raw = json.loads(mf.read_text(encoding="utf-8"))
    assert raw["info"]["units"] == "kip, in, F"
    assert raw["nodes"][1]["z"] == pytest.approx(120.0 * IN_TO_M, rel=1e-15)
    assert raw["sections"][0]["b"] == pytest.approx(12.0 * IN_TO_M, rel=1e-15)
    assert raw["materials"][0]["fy"] == pytest.approx(4.0 * KSI_TO_PA, rel=1e-15)
    assert raw["loads"][0]["fx"] == pytest.approx(10.0 * KIP_TO_N, rel=1e-15)

    unit_registry.set_unit_system("kN, m, C")
    reloaded = StructuralModel()
    reloaded.load_from_file(str(mf))
    assert reloaded.saved_unit_system == "kip, in, F"
    assert reloaded.nodes[2].z == pytest.approx(120.0 * IN_TO_M, rel=1e-15)


def test_material_editor_ksi_labels_and_si_save(app):
    from app.dialogs.material_dialog import MaterialEditor

    unit_registry.set_unit_system("kip, in, F")
    model = StructuralModel("M")
    dlg = MaterialEditor(model)
    try:
        assert dlg.combo_force.currentText() == "kip"
        assert dlg.combo_length.currentText() == "in"
        dlg.type_combo.setCurrentText("Concrete")
        assert "[ksi]" in dlg.lbl_E.text()
        assert "[ksi]" in dlg.lbl_fy.text()
        dlg.name_edit.setText("Conc4ksi")
        dlg.input_E.setText("3605")
        dlg.input_fy.setText("4.0")
        dlg._save_data()
        assert dlg.material_data is not None
        assert dlg.material_data.E == pytest.approx(3605.0 * KSI_TO_PA, rel=1e-12)
        assert dlg.material_data.fy == pytest.approx(4.0 * KSI_TO_PA, rel=1e-12)
    finally:
        dlg.close()
        dlg.deleteLater()


def test_section_and_reinforcement_dialogs_in_inches(app):
    from app.dialogs.reinforcement_dialog import ReinforcementDialog
    from app.dialogs.section_dialog import AddSectionDialog

    unit_registry.set_unit_system("kip, in, F")
    model = StructuralModel("S")
    model.analysis_engine = "opensees"
    conc = Material("Conc", E=3605.0 * KSI_TO_PA, nu=0.2, density=24000.0, mat_type="concrete", fy=4.0 * KSI_TO_PA)
    reb = Material("Rebar", E=29000.0 * KSI_TO_PA, nu=0.3, density=78500.0, mat_type="rebar", fy=60.0 * KSI_TO_PA, fu=90.0 * KSI_TO_PA)
    model.add_material(conc)
    model.add_material(reb)

    sec_dlg = AddSectionDialog(model, preselected_index=0, preselected_category="concrete")
    try:
        assert sec_dlg.combo_length.currentText() == "in"
        sec_dlg.b_spin.setValue(12.0)
        sec_dlg.h_spin.setValue(18.0)

        seen_units = {}

        def fake_exec(reinf_dlg):
            seen_units["unit"] = reinf_dlg.combo_length.currentText()
            seen_units["cover_lbl"] = reinf_dlg.lbl_col_cover.text()
            reinf_dlg.col_cover.setText("1.5")
            reinf_dlg.col_tie_spacing.setText("4.0")
            reinf_dlg.col_n3.setText("4")
            reinf_dlg.col_bar_gaps[3].setText("4.0 4.875 4.0")
            reinf_dlg.combo_length.setCurrentText("mm")
            seen_units["cover_mm"] = float(reinf_dlg.col_cover.text())
            seen_units["tie_mm"] = float(reinf_dlg.col_tie_spacing.text())
            reinf_dlg.combo_length.setCurrentText("in")
            with patch("app.dialogs.reinforcement_dialog.QMessageBox.critical") as crit:
                reinf_dlg._save()
                assert not crit.called, f"Unexpected validation error: {crit.call_args}"
            return reinf_dlg.result()

        with patch.object(ReinforcementDialog, "exec", fake_exec):
            sec_dlg._open_reinforcement_dialog("rectangular")

        assert seen_units["unit"] == "in"
        assert "[in]" in seen_units["cover_lbl"]
        assert seen_units["cover_mm"] == pytest.approx(1.5 * 25.4, rel=1e-10)
        assert seen_units["tie_mm"] == pytest.approx(4.0 * 25.4, rel=1e-10)
        r = sec_dlg.pending_reinforcement
        assert r is not None
        assert r.clear_cover == pytest.approx(1.5 * IN_TO_M, rel=1e-12)
        assert r.tie_spacing == pytest.approx(4.0 * IN_TO_M, rel=1e-12)
        assert r.long_bar_gaps_local3 == pytest.approx([4.0 * IN_TO_M, 4.875 * IN_TO_M, 4.0 * IN_TO_M], rel=1e-12)
    finally:
        sec_dlg.close()
        sec_dlg.deleteLater()

    # Beam reinforcement in inches + hoop path scaling
    reinf_beam = ReinforcementDialog(model, "rectangular", length_unit="in")
    try:
        reinf_beam.radio_beam.setChecked(True)
        assert "[in]" in reinf_beam.lbl_beam_cover_top.text()
        assert "[in]" in reinf_beam.lbl_beam_tie_spacing.text()
        reinf_beam.beam_cover_top.setText("2.0")
        reinf_beam.beam_cover_bot.setText("2.5")
        reinf_beam.beam_cover_side.setText("1.5")
        reinf_beam.beam_tie_spacing.setText("6.0")
        reinf_beam._save()
        rb = reinf_beam.result_data
        assert rb.cover_top == pytest.approx(2.0 * IN_TO_M, rel=1e-12)
        assert rb.cover_bottom == pytest.approx(2.5 * IN_TO_M, rel=1e-12)
        assert rb.cover_side == pytest.approx(1.5 * IN_TO_M, rel=1e-12)
        assert rb.tie_spacing == pytest.approx(6.0 * IN_TO_M, rel=1e-12)
    finally:
        reinf_beam.close()
        reinf_beam.deleteLater()


def test_th_and_results_dialogs_include_kip_in_f(app):
    from app.dialogs.analysis_results_dialog import AnalysisResultsDialog
    from app.dialogs.new_model_dialog import NewModelDialog
    from app.dialogs.opensees_time_history_panel import TimeHistoryPanel
    from app.dialogs.plot_function_dialog import PlotFunctionDisplayDialog

    unit_registry.set_unit_system("kip, in, F")
    model = StructuralModel("TH")
    model.th_functions = {"EQ": {"dt": 0.01, "values": [0.0, 1.0]}}
    case = LoadCase("TH1", "Time History")
    case.th_loads = [("U1", "EQ", 9.80665)]

    panel = TimeHistoryPanel(model, case)
    try:
        hdr = panel.table.horizontalHeaderItem(2).text()
        assert "in/s\u00b2" in hdr
        assert float(panel.table.item(0, 2).text()) == pytest.approx(9.80665 / IN_TO_M, rel=1e-12)
        panel.table.item(0, 2).setText("386.08858267716536")
        panel.save(case)
        assert case.th_loads[0][2] == pytest.approx(9.80665, rel=1e-12)
    finally:
        panel.close()
        panel.deleteLater()

    new_dlg = NewModelDialog()
    with patch("app.dialogs.plot_function_dialog.QMessageBox.information"):
        plot_dlg = PlotFunctionDisplayDialog(None, model, None)
    res_dlg = AnalysisResultsDialog(
        model,
        {
            "status": "SUCCESS",
            "info": {"type": "Linear Static"},
            "displacements": {},
            "reactions": {},
            "base_reaction": {"Fx": 0.0, "Fy": 0.0, "Fz": 0.0, "Mx": 0.0, "My": 0.0, "Mz": 0.0},
        },
    )
    try:
        for combo in (new_dlg.unit_combo, plot_dlg.unit_combo, res_dlg.unit_combo):
            items = [combo.itemText(i) for i in range(combo.count())]
            assert "kip, in, F" in items
            assert "kip, ft, F" in items
    finally:
        new_dlg.close(); new_dlg.deleteLater()
        plot_dlg.close(); plot_dlg.deleteLater()
        res_dlg.close(); res_dlg.deleteLater()
