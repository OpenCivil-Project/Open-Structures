"""Offscreen checks for the OpenSees confinement selection and shared preview."""

import builtins
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox

from app.dialogs.material_dialog import (
    ManderDataDialog, NonlinearMaterialDialog, OsConcretePreviewDialog,
)
from core.opensees_port import os_materials as osm
from core.opensees_port import os_nonlinear as osn
from core.properties import ManderConfinementData, NonlinearMaterialData
from core.properties import ReinforcementData
from app.dialogs.reinforcement_dialog import (
    ReinforcementDialog, parse_tie_paths, parse_tie_supported,
    TieHoopGeometryDialog, AdvancedTieGeometryDialog,
)


class OpenSeesConfinementDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def model(self, engine="opensees"):
        return SimpleNamespace(
            analysis_engine=engine, materials={}, sections={},
            rebar_sizes=[{"id": "T", "area": 1e-4, "diameter": 0.011283791670955126}],
        )

    def dialog(self, data=None, engine="opensees", kind="Concrete"):
        dialog = NonlinearMaterialDialog(
            self.model(engine), "Test material", kind, 30e6, 30e9, 0.0, data,
            "MPa", 1e-6, "mm", 1000.0,
        )
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog

    def confined_data(self, calculator, concrete_model="Concrete01"):
        return NonlinearMaterialData(
            os_confinement_model=calculator, os_concrete_model=concrete_model,
            mander=ManderConfinementData(
                mander_type="Confined_Rect", x_leg_spacing=0.3, y_leg_spacing=0.3,
                num_x_legs=2, num_y_legs=2, num_long_x=2, num_long_y=2,
                long_bar_size_rect="T",
                bar_size_mode="area", bar_area=1e-4, tie_spacing=0.1,
                confinement_fyh=400e6,
            ),
        )

    def test_child_import_failure_stays_in_the_preview_dialog(self):
        dialog = self.dialog(self.confined_data("Mander"))
        from app.material_preview_runner import MaterialPreviewError
        with patch("app.dialogs.material_dialog.run_material_preview",
                   side_effect=MaterialPreviewError("OpenSees could not load.", "DLL load failed test")):
            preview = OsConcretePreviewDialog(dialog)
        self.addCleanup(preview.deleteLater)
        self.addCleanup(preview.close)
        self.assertIn("OpenSees could not load", preview.preview_status.text())
        self.assertIn("DLL load failed test", preview.preview_details.text())
        self.assertEqual(preview._res, {})

    def test_new_material_defaults_to_mander_and_has_three_calculators(self):
        dialog = self.dialog()
        self.assertEqual(
            [dialog.combo_os_confinement.itemData(i) for i in range(3)],
            ["Mander", "ModifiedKentPark", "SaatciogluRazvi"],
        )
        self.assertEqual(dialog.combo_os_confinement.currentData(), "Mander")
        self.assertTrue(dialog.combo_os_confinement.isEnabled())
        self.assertEqual(dialog.combo_core_epscu.itemText(0), "Automatic from confinement model")

    def test_calculator_selection_round_trips_without_changing_native_model(self):
        for selected in ("ModifiedKentPark", "SaatciogluRazvi"):
            with self.subTest(calculator=selected):
                dialog = self.dialog()
                dialog.combo_os_confinement.setCurrentIndex(dialog.combo_os_confinement.findData(selected))
                dialog._on_ok()
                data = NonlinearMaterialData.from_dict(dialog.get_data().to_dict())
                self.assertEqual(data.os_confinement_model, selected)
                self.assertEqual(data.parametric_model, "Mander (Exact)")
                self.assertEqual(data.core_eps_cu_mode, "Mander")
                reopened = self.dialog(data)
                self.assertEqual(reopened.combo_os_confinement.currentData(), selected)
                self.assertEqual(reopened.combo_core_epscu.itemText(0), "Automatic from confinement model")

    def test_opensees_concrete_exposes_one_parametric_calculator_picker(self):
        dialog = self.dialog()
        dialog.show()
        self.app.processEvents()
        self.assertTrue(dialog.combo_os_confinement.isVisible())
        self.assertTrue(dialog.combo_parametric_model.isHidden())
        self.assertTrue(dialog.radio_parametric.isChecked())
        self.assertFalse(dialog.radio_user_defined.isEnabled())
        self.assertFalse(dialog.btn_convert_to_user_defined.isEnabled())

    def test_automatic_endpoint_is_not_a_second_confinement_selection(self):
        dialog = self.dialog()
        for calculator in ("Mander", "ModifiedKentPark", "SaatciogluRazvi"):
            with self.subTest(calculator=calculator):
                dialog.combo_os_confinement.setCurrentIndex(dialog.combo_os_confinement.findData(calculator))
                self.assertEqual(
                    [dialog.combo_core_epscu.itemText(index) for index in range(dialog.combo_core_epscu.count())],
                    ["Automatic from confinement model", "User value"],
                )
                self.assertFalse(dialog.edit_core_epscu.isEnabled())
                self.assertEqual(dialog.combo_core_epscu.currentIndex(), 0)
                self.assertFalse(dialog.radio_user_defined.isEnabled())
                self.assertFalse(dialog.btn_convert_to_user_defined.isEnabled())
                tooltip = dialog.combo_core_epscu.toolTip()
                if calculator == "Mander":
                    self.assertIn("energy-balance", tooltip)
                else:
                    self.assertIn("20% residual strength", tooltip)

    def test_native_and_rebar_keep_their_existing_parametric_pickers(self):
        for engine, kind, expected in (
                ("native", "Concrete", ["Mander (Exact)"]),
                ("opensees", "Rebar", ["Park", "Simple"]),
                ("opensees", "Steel", ["Simple"])):
            with self.subTest(engine=engine, kind=kind):
                dialog = self.dialog(engine=engine, kind=kind)
                dialog.show()
                self.app.processEvents()
                self.assertTrue(dialog.combo_parametric_model.isVisible())
                self.assertTrue(dialog.combo_os_confinement.isHidden())
                self.assertEqual(
                    [dialog.combo_parametric_model.itemText(index)
                     for index in range(dialog.combo_parametric_model.count())], expected,
                )
                self.assertEqual(dialog.radio_user_defined.isEnabled(), engine == "native")
                self.assertEqual(dialog.btn_convert_to_user_defined.isEnabled(), engine == "native")

    def test_engine_transition_preserves_selected_calculator_and_restricts_user_mode(self):
        dialog = self.dialog(self.confined_data("SaatciogluRazvi"), engine="native")
        dialog.radio_user_defined.setChecked(True)
        dialog._pull_common_fields()
        self.assertEqual(dialog.nl_data.curve_mode, "User Defined")
        dialog.model.analysis_engine = "opensees"
        dialog._apply_opensees_restrictions()
        dialog.show()
        self.app.processEvents()
        self.assertTrue(dialog.radio_parametric.isChecked())
        self.assertFalse(dialog.radio_user_defined.isEnabled())
        self.assertFalse(dialog.btn_convert_to_user_defined.isEnabled())
        self.assertTrue(dialog.combo_os_confinement.isVisible())
        self.assertTrue(dialog.combo_parametric_model.isHidden())
        self.assertEqual(dialog.combo_os_confinement.currentData(), "SaatciogluRazvi")
        dialog._pull_common_fields()
        self.assertEqual(dialog.nl_data.curve_mode, "Parametric")
        self.assertEqual(dialog.nl_data.os_confinement_model, "SaatciogluRazvi")
        dialog.model.analysis_engine = "native"
        dialog._apply_opensees_restrictions()
        self.assertTrue(dialog.combo_parametric_model.isVisible())
        self.assertTrue(dialog.combo_os_confinement.isHidden())
        self.assertTrue(dialog.radio_user_defined.isEnabled())
        self.assertTrue(dialog.btn_convert_to_user_defined.isEnabled())

    def test_native_disables_selector_and_preserves_saved_opensees_choice(self):
        data = self.confined_data("SaatciogluRazvi")
        dialog = self.dialog(data, engine="native")
        self.assertFalse(dialog.combo_os_confinement.isEnabled())
        self.assertFalse(dialog.combo_core_epscu.isEnabled())
        self.assertEqual(dialog.combo_parametric_model.currentText(), "Mander (Exact)")
        dialog._on_ok()
        self.assertEqual(dialog.get_data().os_confinement_model, "SaatciogluRazvi")
        self.assertEqual(data.os_confinement_model, "SaatciogluRazvi")

    def test_steel_and_rebar_disable_the_confinement_selector(self):
        for kind in ("Steel", "Rebar"):
            with self.subTest(kind=kind):
                dialog = self.dialog(kind=kind)
                self.assertFalse(dialog.combo_os_confinement.isEnabled())

    def test_user_endpoint_and_explicit_material_overrides_are_preserved(self):
        data = self.confined_data("ModifiedKentPark")
        data.core_eps_cu_mode = "User"
        data.core_eps_cu_user = -0.031
        data.os_params = {"epsU": -0.025, "fpcu": -6e6}
        dialog = self.dialog(data)
        self.assertTrue(dialog.edit_core_epscu.isEnabled())
        dialog._on_ok()
        result = dialog.get_data()
        self.assertEqual(result.core_eps_cu_mode, "User")
        self.assertEqual(result.core_eps_cu_user, -0.031)
        self.assertEqual(result.os_params, data.os_params)
        dialog.os_conc_panel.set_state("ConcreteCM")
        dialog._sync_core_epscu()
        self.assertFalse(dialog.combo_core_epscu.isEnabled())
        self.assertFalse(dialog.edit_core_epscu.isEnabled())

    def test_cancel_keeps_original_selection_and_geometry(self):
        data = self.confined_data("Mander")
        before = data.to_dict()
        dialog = self.dialog(data)
        dialog.combo_os_confinement.setCurrentIndex(1)
        dialog.nl_data.mander.tie_spacing = 0.2
        dialog._pull_common_fields()
        dialog.reject()
        self.assertEqual(data.to_dict(), before)

    def test_preview_uses_production_context_and_reports_calculator_points(self):
        for calculator in ("ModifiedKentPark", "SaatciogluRazvi"):
            for concrete_model in ("Concrete01", "Concrete02", "Concrete04"):
                with self.subTest(calculator=calculator, concrete_model=concrete_model):
                    dialog = self.dialog(self.confined_data(calculator, concrete_model))
                    calls = []

                    def fake_run(preview, catalog, ctx, user, name):
                        calls.append((dict(ctx), dict(user), name))
                        return {"cyc": [[(0.0, 0.0), (ctx["epsc0"], ctx["fpc"] * 1e-6)]],
                                "env": [(0.0, 0.0)], "ok": True}

                    with patch.object(OsConcretePreviewDialog, "_run", fake_run), \
                            patch.object(osn, "concrete04_params", wraps=osn.concrete04_params) as params:
                        preview = OsConcretePreviewDialog(dialog)
                    self.addCleanup(preview.deleteLater)
                    self.addCleanup(preview.close)
                    self.assertNotIn("Preview failed", preview.lbl.text())
                    expected = osn.concrete04_params(
                        {"name": "preview", "fy": 30e6, "E": 30e9},
                        dialog.nl_data, dialog.nl_data.mander, {"T": 1e-4},
                        {"T": 0.011283791670955126},
                    )
                    self.assertEqual(params.call_count, 2)
                    for call in params.call_args_list:
                        self.assertEqual(call.args[4], {"T": 0.011283791670955126})
                    self.assertEqual(len(calls), 2)
                    actual, user, name = calls[1]
                    for key in ("fpc", "epsc0", "epscu", "Ec", "fct", "et", "eps20"):
                        if key in expected:
                            self.assertEqual(actual[key], expected[key])
                    self.assertEqual(user, expected["user"])
                    self.assertEqual(name, concrete_model)
                    self.assertIn("rho_s", preview.lbl.text())
                    self.assertIn("eps20", preview.lbl.text())
                    if calculator == "SaatciogluRazvi":
                        self.assertIn("eps85", preview.lbl.text())
                        self.assertIn("fle =", preview.lbl.text())
                    if concrete_model in ("Concrete01", "Concrete02"):
                        resolved = osm.resolve_params(osm.CONCRETE_MODELS[name], actual, user)
                        self.assertAlmostEqual(resolved["epsU"], expected["eps20"])
                        self.assertIn(f"epsU = {resolved['epsU']:.5f}", preview.lbl.text())
                    self.assertIn("Confinement Geometry", preview.mander_btn.text())

    def test_geometry_editor_title_is_contextual_and_native_title_is_preserved(self):
        for calculator, title in (
                ("Mander", "Mander Concrete Stress-Strain Data"),
                ("SaatciogluRazvi", "Confinement Geometry and Reinforcement")):
            with self.subTest(calculator=calculator):
                geometry = ManderDataDialog(
                    self.model(), ManderConfinementData(), 30e6,
                    "MPa", 1e-6, "mm", 1000.0, confinement_model=calculator,
                )
                self.addCleanup(geometry.deleteLater)
                self.addCleanup(geometry.close)
                self.assertEqual(geometry.windowTitle(), title)

    def test_invalid_confined_geometry_is_reported_without_a_substitute_preview(self):
        data = self.confined_data("SaatciogluRazvi")
        data.mander.tie_layout = "unrecognized_layout"
        dialog = self.dialog(data)
        with patch.object(OsConcretePreviewDialog, "_run") as run:
            preview = OsConcretePreviewDialog(dialog)
        self.addCleanup(preview.deleteLater)
        self.addCleanup(preview.close)
        self.assertIn("Preview failed:", preview.lbl.text())
        self.assertIn("unsupported tie layout", preview.lbl.text())
        run.assert_not_called()
        self.assertEqual(preview._res, {})

    def geometry_dialog(self, data, model=None, calculator="SaatciogluRazvi"):
        geometry = ManderDataDialog(
            model or self.model(), data, 30e6, "MPa", 1e-6, "mm", 1000,
            confinement_model=calculator,
        )
        self.addCleanup(geometry.deleteLater)
        self.addCleanup(geometry.close)
        return geometry

    def test_geometry_layout_is_visible_contextual_and_cancel_restores_inputs(self):
        data = self.confined_data("SaatciogluRazvi").mander
        before = data.to_dict()
        geometry = self.geometry_dialog(data)
        geometry.show()
        self.app.processEvents()
        self.assertTrue(geometry.tie_topology_group.isVisible())
        geometry.combo_tie_layout.setCurrentIndex(geometry.combo_tie_layout.findData("rect_octagonal"))
        self.assertIn("Supported Bars per Face", geometry.lbl_num_x_legs.text())
        geometry.edit_rho_scale.setText("1.25")
        geometry._pull_into_data()
        self.assertEqual(data.tie_layout, "rect_octagonal")
        self.assertEqual(data.rho_s_scale, 1.25)
        geometry._on_cancel()
        self.assertEqual(data.to_dict(), before)
        native = self.geometry_dialog(data, model=self.model("native"), calculator="Mander")
        native.show()
        self.app.processEvents()
        self.assertFalse(native.tie_topology_group.isVisible())
        self.assertEqual(native.lbl_num_x_legs.text(), "Number of X-Direction Tie Legs")
        legacy = self.geometry_dialog(data, calculator="Mander")
        self.assertFalse(legacy.btn_edit_hoop_geometry.isEnabled())
        self.assertFalse(legacy.edit_supported_x.isEnabled())
        self.assertTrue(legacy.combo_tie_layout.isEnabled())

    def test_geometry_paths_use_display_units_and_bar_numbers_roundtrip(self):
        data = self.confined_data("SaatciogluRazvi").mander
        data.num_long_x = data.num_long_y = 5
        geometry = self.geometry_dialog(data)
        geometry.combo_tie_layout.setCurrentIndex(geometry.combo_tie_layout.findData("rect_interlocking"))
        geometry.edit_tie_paths.setPlainText(
            "[[[0,0],[200,0],[200,300],[0,300]],[[100,0],[300,0],[300,300],[100,300]]]")
        geometry.edit_supported_x.setText("1, 3, 5")
        geometry.edit_supported_y.setText("1, 2, 5")
        geometry._pull_into_data()
        self.assertEqual(data.tie_paths[0], [[0,0],[.2,0],[.2,.3],[0,.3]])
        self.assertEqual(data.tie_supported_x, [0,2,4])
        self.assertEqual(data.tie_supported_y, [0,1,4])
        self.assertIn("Tie Legs Crossing Cut", geometry.lbl_num_x_legs.text())
        reopened = self.geometry_dialog(data)
        self.assertEqual(parse_tie_paths(reopened.edit_tie_paths.toPlainText(), 1000), data.tie_paths)
        self.assertEqual(reopened.edit_supported_x.text(), "1, 3, 5")

    def test_frame_to_manual_keeps_imported_topology_and_paths(self):
        model = self.model()
        model.materials["Tie"] = SimpleNamespace(mat_type="rebar", fy=400e6, fu=500e6,
                                                 E=200e9, nonlinear=None)
        reinforcement = ReinforcementData(
            long_bar_material="Tie", tie_bar_material="Tie", clear_cover=.03,
            long_bar_size="T", tie_bar_size="T", num_bars_3dir=5, num_bars_2dir=5,
            num_ties_3dir=4, num_ties_2dir=4, tie_spacing=.1,
            tie_layout="rect_interlocking", rho_s_scale=1.15,
            tie_paths=[[[0,0],[.2,0],[.2,.3],[0,.3]]],
            tie_supported_x=[0,2,4], tie_supported_y=[0,1,4],
        )
        section_type = type("RectangularSection", (), {})
        section = section_type()
        section.b = .4
        section.h = .5
        section.material = SimpleNamespace(mat_type="concrete")
        section.reinforcement = reinforcement
        model.sections["C1"] = section
        data = self.confined_data("SaatciogluRazvi").mander
        geometry = self.geometry_dialog(data, model=model)
        geometry.radio_frame.setChecked(True)
        geometry._on_frame_sec_changed()
        self.assertEqual(geometry.combo_tie_layout.currentData(), "rect_interlocking")
        self.assertFalse(geometry.geo_stack.isEnabled())
        self.assertEqual(data.tie_paths, reinforcement.tie_paths)
        geometry.radio_user.setChecked(True)
        self.assertTrue(geometry.geo_stack.isEnabled())
        geometry._pull_into_data()
        self.assertEqual(data.tie_layout, "rect_interlocking")
        self.assertEqual(data.rho_s_scale, 1.15)
        self.assertEqual(data.tie_paths, reinforcement.tie_paths)
        self.assertEqual(data.tie_supported_x, reinforcement.tie_supported_x)

    def test_invalid_geometry_text_does_not_replace_saved_data(self):
        data = self.confined_data("SaatciogluRazvi").mander
        before = data.to_dict()
        geometry = self.geometry_dialog(data)
        geometry.edit_tie_paths.setPlainText("[[[0,0],[1,1],[0,0]]]")
        with self.assertRaisesRegex(ValueError, "distinct corners"):
            geometry._pull_into_data()
        self.assertEqual(data.to_dict(), before)
        for text in ("2", "1,1,2", "1,3", "1.5,2"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_tie_supported(text, 2)
        with self.assertRaises(ValueError):
            parse_tie_paths("[[[0,0],[NaN,1],[1,0]]]")

    def test_reinforcement_editor_saves_same_path_schema_in_metres(self):
        model = self.model()
        model.materials["Tie"] = SimpleNamespace(mat_type="rebar")
        reinforcement = ReinforcementData(
            long_bar_material="Tie", tie_bar_material="Tie", long_bar_size="T",
            tie_bar_size="T", num_bars_3dir=5, num_bars_2dir=5,
            num_ties_3dir=4, num_ties_2dir=4, tie_layout="rect_interlocking",
            tie_paths=[[[0,0],[.2,0],[.2,.3],[0,.3]]],
            tie_supported_x=[0,2,4], tie_supported_y=[0,1,4],
        )
        editor = ReinforcementDialog(model, "rectangular", reinforcement)
        self.addCleanup(editor.deleteLater)
        self.addCleanup(editor.close)
        self.assertIn("Tie Legs Crossing Cut", editor.lbl_col_ties3.text())
        self.assertEqual(parse_tie_paths(editor.col_tie_paths.toPlainText()), reinforcement.tie_paths)
        editor._save()
        self.assertIsNotNone(editor.result_data)
        self.assertEqual(editor.result_data.tie_paths, reinforcement.tie_paths)
        self.assertEqual(editor.result_data.tie_supported_y, reinforcement.tie_supported_y)

    def test_hoop_table_templates_are_explicit_and_save_si_coordinates(self):
        editor = TieHoopGeometryDialog([], (.3, .4), 1000, "mm")
        self.addCleanup(editor.deleteLater)
        self.addCleanup(editor.close)
        self.assertEqual(editor.table.rowCount(), 0)
        editor.add_overlapping_template(1 / 3)
        self.assertEqual(editor.table.rowCount(), 8)
        self.assertAlmostEqual(float(editor.table.item(1,1).text()), 200)
        self.assertAlmostEqual(float(editor.table.item(2,2).text()), 400)
        editor._apply()
        self.assertEqual(len(editor.result_paths), 2)
        self.assertAlmostEqual(editor.result_paths[0][1][0], .2)
        self.assertAlmostEqual(editor.result_paths[1][0][0], .1)
        self.assertAlmostEqual(editor.result_paths[1][2][1], .4)

    def test_hoop_table_preserves_precision_and_allocates_sparse_numbers(self):
        paths = [[[0,0],[.12345678912345678,0],[.12345678912345678,.2],[0,.2]]]
        editor = TieHoopGeometryDialog(paths, (.3,.4), 1000, "mm")
        self.addCleanup(editor.deleteLater)
        self.addCleanup(editor.close)
        editor._apply()
        self.assertAlmostEqual(editor.result_paths[0][1][0], paths[0][1][0], delta=1e-17)
        for row in range(editor.table.rowCount()):
            editor.table.item(row,0).setText("3")
        editor._add_outer()
        self.assertEqual(editor.table.item(4,0).text(), "4")

    def test_geometry_button_uses_table_and_advanced_text_is_hidden(self):
        data = self.confined_data("SaatciogluRazvi").mander
        geometry = self.geometry_dialog(data)
        geometry.show()
        self.app.processEvents()
        self.assertFalse(geometry.edit_tie_paths.isVisible())
        self.assertFalse(geometry.chk_advanced_geometry.isChecked())

        def apply_outer(editor):
            editor._add_outer()
            editor._apply()
            return True

        with patch.object(TieHoopGeometryDialog, "exec", apply_outer):
            geometry._edit_hoop_geometry()
        self.assertEqual(parse_tie_paths(geometry.edit_tie_paths.toPlainText(), 1000),
                         [[[0,0],[.3,0],[.3,.3],[0,.3]]])
        geometry.chk_advanced_geometry.setChecked(True)
        self.assertTrue(geometry.edit_tie_paths.isVisible())

    def test_preview_history_extent_uses_the_resolved_residual_endpoint(self):
        dialog = self.dialog(self.confined_data("ModifiedKentPark"))
        ctx = osn.concrete04_params(
            {"name": "preview", "fy": 30e6, "E": 30e9},
            dialog.nl_data, dialog.nl_data.mander, {"T": 1e-4},
            {"T": 0.011283791670955126},
        )
        receiver = SimpleNamespace(_dlg=dialog)

        def run(kind, name, ctx, user, histories, **kwargs):
            return [(strains, [0.0] * len(strains), True) for strains in histories]

        user = {"epsU": -0.08}
        with patch("app.dialogs.material_dialog.run_material_preview", side_effect=run):
            result = OsConcretePreviewDialog._run(receiver, osm, ctx, user, "Concrete01")
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(min(point[0] for point in result["env"]), -0.1)

    def test_advanced_fields_live_in_modal_and_cancel_keeps_saved_geometry(self):
        data = self.confined_data("SaatciogluRazvi").mander
        geometry = self.geometry_dialog(data)
        geometry.show()
        self.app.processEvents()
        self.assertTrue(geometry.btn_advanced_tie_geometry.isVisible())
        for widget in (geometry.edit_rho_scale, geometry.edit_supported_x, geometry.edit_supported_y,
                       geometry.edit_tie_paths):
            self.assertFalse(widget.isVisible())
        before = data.to_dict()

        def cancel(editor):
            editor.scale_edit.setText("1.8")
            editor.supported_x.setText("1, 2")
            return False

        with patch.object(AdvancedTieGeometryDialog, "exec", cancel):
            geometry._open_advanced_tie_geometry()
        self.assertEqual(data.to_dict(), before)
        self.assertEqual(geometry.edit_rho_scale.text(), "1.0")

        def apply(editor):
            editor.scale_edit.setText("0")
            editor.supported_x.setText("1, 2")
            editor.supported_y.setText("1, 2")
            editor._apply()
            return True

        with patch.object(AdvancedTieGeometryDialog, "exec", apply):
            geometry._open_advanced_tie_geometry()
        geometry._pull_into_data()
        self.assertEqual(data.rho_s_scale, 0.)
        self.assertEqual(data.tie_supported_x, [0, 1])

    def test_section_modal_is_contextual_and_preserves_zero_scale(self):
        model = self.model()
        model.materials["Tie"] = SimpleNamespace(mat_type="rebar")
        r = ReinforcementData(long_bar_material="Tie", tie_bar_material="Tie",
                              long_bar_size="T", tie_bar_size="T", rho_s_scale=0.)
        editor = ReinforcementDialog(model, "rectangular", r, core_dims=(.3,.3),
                                     confinement_model="SaatciogluRazvi")
        self.addCleanup(editor.close)
        self.addCleanup(editor.deleteLater)
        editor.show()
        self.app.processEvents()
        self.assertTrue(editor.col_advanced_button.isVisible())
        self.assertFalse(editor.col_supported_x.isVisible())
        self.assertFalse(editor.col_rho_scale.isVisible())
        self.assertIn("SR uses", editor.col_geometry_details.text())
        editor._save()
        self.assertEqual(editor.result_data.rho_s_scale, 0.)

    def test_inactive_endpoints_have_visible_mapping_and_reference_preview_runs(self):
        for law in ("ConcreteCM", "Concrete06", "Concrete07", "ConcreteD", "ConfinementEnvelope"):
            with self.subTest(law=law):
                dialog = self.dialog(self.confined_data("SaatciogluRazvi", law))
                self.assertFalse(dialog.combo_core_epscu.isEnabled())
                self.assertIn("does not consume", dialog.combo_core_epscu.toolTip())
                self.assertTrue(dialog.lbl_confinement_compatibility.text())
                preview = OsConcretePreviewDialog(dialog)
                self.addCleanup(preview.close)
                self.addCleanup(preview.deleteLater)
                self.assertEqual(preview._res["u"]["ok"], True)
                self.assertEqual(preview._res["c"]["ok"], True)
                self.assertIn("Preview only", preview.lbl.text())
                if law == "ConfinementEnvelope":
                    self.assertIn("Calculated reference", preview.preview_status.text())

    def test_circular_mkp_is_explicitly_unavailable_and_mander_modal_ignores_paths(self):
        geometry = self.geometry_dialog(self.confined_data("ModifiedKentPark").mander,
                                        calculator="ModifiedKentPark")
        self.assertFalse(geometry.radio_circ_hoop.isEnabled())
        self.assertFalse(geometry.radio_circ_spiral.isEnabled())
        modal = AdvancedTieGeometryDialog([], [], [], 1., (.3,.4), (3,3), "Mander")
        self.addCleanup(modal.close)
        self.addCleanup(modal.deleteLater)
        self.assertIn("ignores explicit", modal.note.text())
        self.assertFalse(modal.geometry_button.isEnabled())
        self.assertFalse(modal.supported_x.isEnabled())

    def test_new_preview_tester_reproduces_committed_c01_reversals(self):
        import openseespy.opensees as ops
        history = [0., -.001, -.002, -.003, 0., .001, -.001, -.006, 0.]
        ctx = dict(fpc=-30e6, epsc0=-.002, epscu=-.01, Ec=30e9, fct=3e6, et=.001)
        emit = lambda ops, tag: osm.emit_material(ops, "concrete", "Concrete01", tag, ctx)
        # Existing DisplacementControl path, restricted to positive initial tangent.
        ops.wipe()
        ops.model("basic", "-ndm", 1, "-ndf", 1)
        ops.node(1,0.)
        ops.node(2,0.)
        ops.fix(1,1)
        emit(ops,1)
        ops.element("zeroLength",1,1,2,"-mat",1,"-dir",1)
        ops.timeSeries("Linear",1)
        ops.pattern("Plain",1,1)
        ops.load(2,1.)
        ops.system("BandGeneral")
        ops.numberer("Plain")
        ops.constraints("Plain")
        ops.test("NormDispIncr",1e-10,100)
        ops.algorithm("ModifiedNewton","-initial")
        expected = [0.]
        for target in history[1:]:
            ops.integrator("DisplacementControl",2,1,target-ops.nodeDisp(2,1))
            ops.analysis("Static")
            self.assertEqual(ops.analyze(1),0)
            ops.reactions()
            expected.append(-ops.nodeReaction(1,1))
        ops.wipe()
        es, stresses, ok = osm.run_uniaxial(emit, history)
        self.assertTrue(ok)
        for e, target, stress, reference in zip(es, history, stresses, expected):
            self.assertAlmostEqual(e,target,delta=1e-12)
            self.assertAlmostEqual(stress,reference,delta=30e6 * 1e-10)


if __name__ == "__main__":
    unittest.main()
