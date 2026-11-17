"""Offscreen reference-import workflow and ordinary project persistence checks."""

import ast
import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from app.commands import CmdEditPushoverParamSets
from app.dialogs.pushover_curve_dialog import PushoverCurveDialog
from app.dialogs.pushover_parameters_dialog import PushoverParametersDialog
from app.dialogs.reference_curve_import_dialog import ReferenceCurveImportDialog, ReferenceForceConversionDialog
from core.model import StructuralModel
from core.reference_curve import FORCE_UNITS, LENGTH_UNITS, make_reference_curve


REPOSITORY = Path(__file__).resolve().parents[1]
B7_DIR = REPOSITORY / "validation/peer/Sakai et al. 1990, B7 (Rectangular)"
B7_MODEL = B7_DIR / "model/MODEL_best_v2.mf"
RECORD_KEYS = ("p_delta_label", "axial_load_N", "Lmeas_m")


def main_method(name):
    """Exercise the real handler without constructing the application's OpenGL window."""
    tree = ast.parse((REPOSITORY / "app/main.py").read_text(encoding="utf-8"))
    window = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                  and node.name == "MainWindow")
    method = copy.deepcopy(next(node for node in window.body
                                if isinstance(node, ast.FunctionDef) and node.name == name))
    method.decorator_list = []
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), "app/main.py", "exec"), namespace)
    return namespace[name]


class ReferenceCorrectionDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, curve=None, **kwargs):
        dlg = ReferenceCurveImportDialog(None, [], curve=curve, **kwargs)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg

    def curve(self, **kwargs):
        fields = dict(p_delta_label="Feff provided", axial_load_N=2176000., Lmeas_m=.5)
        fields.update(kwargs)
        return make_reference_curve("Reference", [-5., 0., 5.], [-400., 0., 360.],
                                    "mm", "kN", **fields)

    def b7_model(self):
        model = StructuralModel("Test")
        with contextlib.redirect_stdout(io.StringIO()):
            model.load_from_file(str(B7_MODEL))
        model.file_path = str(B7_MODEL)
        return model

    def test_switch_visible_only_for_exact_record_label(self):
        for label in ("Feff provided", "Shear provided", "feff provided", ""):
            with self.subTest(label=label):
                dlg = self.dialog(self.curve(p_delta_label=label))
                self.assertEqual(dlg.chk_feff_to_fh.isHidden(), label != "Feff provided")
        self.assertTrue(self.dialog().chk_feff_to_fh.isHidden())

    def test_record_display_tracks_selected_units(self):
        dlg = self.dialog(self.curve())
        for xu, yu in (("mm", "kN"), ("m", "N"), ("in", "kip"), ("ft", "lbf")):
            with self.subTest(xu=xu, yu=yu):
                dlg.combo_xunit.setCurrentText(xu)
                dlg.combo_yunit.setCurrentText(yu)
                text = dlg.lbl_record.text()
                self.assertIn(f"P = {2176000 / FORCE_UNITS[yu]:.8g} {yu}", text)
                self.assertIn(f"Lmeas = {.5 / LENGTH_UNITS[xu]:.8g} {xu}", text)
                self.assertIn("compression positive", text)

    def test_equivalent_source_units_produce_same_physical_corrected_curve(self):
        x_m = np.array([-.005, 0., .005])
        y_N = np.array([-400000., 0., 360000.])
        expected = self.curve(feff_to_fh=True)
        for xu, yu in (("mm", "kN"), ("m", "N"), ("in", "kip"), ("ft", "lbf")):
            with self.subTest(xu=xu, yu=yu):
                dlg = self.dialog(self.curve())
                dlg._table["data"] = np.column_stack(
                    [x_m / LENGTH_UNITS[xu], y_N / FORCE_UNITS[yu]])
                dlg.combo_xunit.setCurrentText(xu)
                dlg.combo_yunit.setCurrentText(yu)
                dlg.chk_feff_to_fh.setChecked(True)
                actual = dlg._build_curve()
                np.testing.assert_allclose(actual["x"], expected["x"], atol=1e-15)
                np.testing.assert_allclose(actual["y"], expected["y"], atol=1e-9)

    def test_modify_reopen_toggle_preserves_raw_data_and_record_without_compounding(self):
        original = self.curve(feff_to_fh=True, flip_x=True, scale_x=2., scale_y=.5)
        protected = copy.deepcopy(original)
        dlg = self.dialog(original)
        self.assertTrue(dlg.chk_feff_to_fh.isChecked())
        self.assertEqual(dlg._build_curve()["y"], original["y"])
        dlg.chk_feff_to_fh.setChecked(False)
        off = dlg._build_curve()
        np.testing.assert_allclose(off["y"], [-200000., 0., 180000.])
        for key in RECORD_KEYS + ("raw_x", "raw_y"):
            self.assertEqual(off[key], original[key])
        reopened = self.dialog(off)
        reopened.chk_feff_to_fh.setChecked(True)
        reopened._on_accept()
        self.assertEqual(reopened.result(), QDialog.DialogCode.Accepted)
        again = reopened.result_curve()
        for key in RECORD_KEYS + ("raw_x", "raw_y", "x", "y", "feff_to_fh"):
            self.assertEqual(again[key], original[key])
        self.assertEqual(original, protected)

    def test_import_links_sibling_record_using_its_declared_units(self):
        with tempfile.TemporaryDirectory() as folder:
            data_path = Path(folder) / "experiment.txt"
            data_path.write_text("-1 -2\n0 0\n1 3\n", encoding="utf-8")
            (Path(folder) / "metadata.txt").write_text(
                "P-D: Feff provided\nAxial Load: 12 (kip)\n"
                "Length: L-Measured: 20 (in)\n", encoding="utf-8")
            dlg = self.dialog(path=str(data_path))
            self.assertFalse(dlg.chk_feff_to_fh.isHidden())
            self.assertFalse(dlg.chk_feff_to_fh.isChecked())
            dlg.combo_xunit.setCurrentText("in")
            dlg.combo_yunit.setCurrentText("kip")
            self.assertIn("P = 12 kip", dlg.lbl_record.text())
            self.assertIn("Lmeas = 20 in", dlg.lbl_record.text())
            dlg.chk_feff_to_fh.setChecked(True)
            dlg._on_accept()
            curve = dlg.result_curve()
            self.assertEqual(curve["p_delta_label"], "Feff provided")
            self.assertAlmostEqual(curve["axial_load_N"], 12 * FORCE_UNITS["kip"])
            self.assertAlmostEqual(curve["Lmeas_m"], 20 * LENGTH_UNITS["in"])
            np.testing.assert_allclose(np.array(curve["y"]) / FORCE_UNITS["kip"],
                                       [-1.4, 0., 2.4])

    def test_import_name_removes_paired_triple_quote_wrapper_only(self):
        source = REPOSITORY / "validation/peer/Mo and Wang 2000,C1-1 (Rectangular)/force_displacement.txt"
        source_bytes = source.read_bytes()
        dlg = self.dialog(path=str(source))
        self.assertEqual(dlg.edit_name.text(), "Mo and Wang, 2000 Test C1-1")
        curve = dlg._build_curve()
        self.assertEqual(curve["name"], "Mo and Wang, 2000 Test C1-1")
        self.assertEqual(len(curve["raw_x"]), 1163)
        self.assertEqual(source.read_bytes(), source_bytes)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reference.txt"
            for header, expected in (
                ('"""  O\'Brien "C1"  """', 'O\'Brien "C1"'),
                ('O\'Brien "C1"', 'O\'Brien "C1"'),
                ('"""Unpaired', '"""Unpaired'),
                ('""""""', "reference"),
            ):
                with self.subTest(header=header):
                    path.write_text(header + "\n0 0\n1 2\n", encoding="utf-8")
                    dlg = self.dialog(path=str(path))
                    self.assertEqual(dlg.edit_name.text(), expected)

        edited = self.dialog(self.curve())
        edited.edit_name.setText('O\'Brien "Chosen name"')
        edited._load_file(str(source))
        self.assertEqual(edited.edit_name.text(), 'O\'Brien "Chosen name"')

    def test_replace_from_file_clears_previous_specimen_and_active_switch(self):
        dlg = self.dialog(self.curve(feff_to_fh=True))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "unrelated.txt"
            path.write_text("-2 -3\n0 0\n2 4\n", encoding="utf-8")
            dlg._load_file(str(path))
            self.assertEqual(dlg._record, {})
            self.assertTrue(dlg.chk_feff_to_fh.isHidden())
            self.assertFalse(dlg.chk_feff_to_fh.isChecked())
            curve = dlg._build_curve()
            self.assertFalse(curve["feff_to_fh"])
            self.assertEqual(curve["p_delta_label"], "")
            self.assertIsNone(curve["axial_load_N"])
            self.assertIsNone(curve["Lmeas_m"])
            np.testing.assert_allclose(curve["y"], [-3000., 0., 4000.])

    def test_active_missing_measured_length_warns_and_does_not_accept(self):
        dlg = self.dialog(self.curve(Lmeas_m=None))
        dlg.chk_feff_to_fh.setChecked(True)
        with patch.object(QMessageBox, "warning") as warning:
            dlg._on_accept()
        warning.assert_called_once()
        self.assertIn("measured length", warning.call_args.args[2])
        self.assertEqual(dlg.result(), QDialog.DialogCode.Rejected)
        self.assertIsNone(dlg.result_curve())

    def test_manual_effective_force_conversion_roundtrip_without_peer_record(self):
        raw = make_reference_curve("Generic", [-5., 0., 5.], [-400., 0., 360.], "mm", "kN")
        dlg = self.dialog(raw)
        tool = ReferenceForceConversionDialog(dlg, dlg._record)
        self.addCleanup(tool.deleteLater)
        tool.combo_convention.setCurrentIndex(tool.combo_convention.findData("Feff provided"))
        tool.chk_apply.setChecked(True)
        tool.edit_axial_load.setText("2176")
        tool.edits["Lmeas_m"].setText("500")
        tool._on_accept()
        self.assertEqual(tool.result(), QDialog.DialogCode.Accepted)
        with patch("app.dialogs.reference_curve_import_dialog.ReferenceForceConversionDialog", return_value=tool), \
                patch.object(tool, "exec", return_value=QDialog.DialogCode.Accepted):
            dlg._on_force_conversion()
        dlg._on_accept()
        corrected = dlg.result_curve()
        expected = self.curve(feff_to_fh=True)
        for key in ("raw_x", "raw_y", "x", "y", "p_delta_label", "axial_load_N", "Lmeas_m", "feff_to_fh"):
            self.assertEqual(corrected[key], expected[key], key)
        reopened = self.dialog(corrected)
        self.assertEqual(reopened._build_curve(), corrected)
        self.assertEqual(raw["p_delta_label"], "")

    def test_manual_ram_conversion_uses_declared_units_and_existing_geometry_validation(self):
        raw = make_reference_curve("Generic ram", [-5., 0., 5.], [-40., 0., 40.], "mm", "kN")
        dlg = self.dialog(raw)
        tool = ReferenceForceConversionDialog(dlg, dlg._record)
        self.addCleanup(tool.deleteLater)
        label = "P Ram rotation increases V"
        tool.combo_convention.setCurrentIndex(tool.combo_convention.findData(label))
        tool.chk_apply.setChecked(True)
        tool.edit_axial_load.setText("180")
        tool.edits["Lmeas_m"].setText("800")
        tool.edits["L_inflection_m"].setText("750")
        tool.edits["L_top"].setText("200")
        tool.edits["L_bottom"].setText("0")
        tool._on_accept()
        self.assertEqual(tool.result(), QDialog.DialogCode.Rejected)
        self.assertIn("lateral-load height", tool.lbl_error.text())
        tool.edits["L_inflection_m"].setText("800")
        tool.combo_geometry_unit.setCurrentText("m")
        tool.combo_force_unit.setCurrentText("N")
        tool.combo_arm_unit.setCurrentText("in")
        tool._on_accept()
        self.assertEqual(tool.result(), QDialog.DialogCode.Accepted)
        record, active = tool.result_conversion()
        self.assertTrue(active)
        actual = make_reference_curve("Generic ram", raw["raw_x"], raw["raw_y"], "mm", "kN",
                                      **record, ram_to_fh=True)
        expected = make_reference_curve("Generic ram", raw["raw_x"], raw["raw_y"], "mm", "kN",
                                        p_delta_label=label, axial_load_N=180000., Lmeas_m=.8,
                                        L_inflection_m=.8, L_top=200., L_bottom=0., arm_unit="mm", ram_to_fh=True)
        np.testing.assert_allclose(actual["x"], expected["x"], atol=1e-15)
        np.testing.assert_allclose(actual["y"], expected["y"], atol=1e-9)
        self.assertEqual(actual["raw_x"], raw["raw_x"])
        self.assertEqual(actual["raw_y"], raw["raw_y"])

    def test_conversion_cancel_preserves_input_curve_and_record(self):
        original = self.curve(feff_to_fh=True)
        dlg = self.dialog(original)
        record_before = copy.deepcopy(dlg._record)
        with patch("app.dialogs.reference_curve_import_dialog.ReferenceForceConversionDialog") as tool_type:
            tool_type.return_value.exec.return_value = QDialog.DialogCode.Rejected
            dlg._on_force_conversion()
        self.assertEqual(dlg._record, record_before)
        self.assertEqual(dlg._build_curve(), original)

    def test_conversion_does_not_guess_units_for_imported_unlabelled_arms(self):
        record = dict(p_delta_label="P Ram rotation increases V", axial_load_N=180000.,
                      Lmeas_m=.8, L_inflection_m=.8, L_top=200., L_bottom=0.)
        tool = ReferenceForceConversionDialog(None, record, active=True)
        self.addCleanup(tool.deleteLater)
        self.assertEqual(tool.combo_arm_unit.currentData(), "")
        tool._on_accept()
        self.assertEqual(tool.result(), QDialog.DialogCode.Rejected)
        self.assertIn("Choose the unit", tool.lbl_error.text())
        tool.combo_arm_unit.setCurrentText("mm")
        tool._on_accept()
        self.assertEqual(tool.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(tool.result_conversion()[0]["L_top"], 200.)

    def test_conversion_editor_no_change_preserves_exact_record_values(self):
        record = dict(p_delta_label="P Ram rotation increases V", axial_load_N=180000.123456789,
                      Lmeas_m=.81234567890123, L_inflection_m=.81234567890123,
                      L_top=200.123456789, L_bottom=0., arm_unit="mm", configuration="Original test")
        tool = ReferenceForceConversionDialog(None, record, active=True, length_unit="in", force_unit="kip")
        self.addCleanup(tool.deleteLater)
        tool._on_accept()
        self.assertEqual(tool.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(tool.result_conversion(), (record, True))

    def test_conversion_can_remain_off_with_incomplete_metadata(self):
        record = dict(p_delta_label="Feff provided", axial_load_N=123., Lmeas_m=None)
        tool = ReferenceForceConversionDialog(None, record, active=False)
        self.addCleanup(tool.deleteLater)
        tool._on_accept()
        self.assertEqual(tool.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(tool.result_conversion(), (record, False))

    def test_old_b7_curve_links_only_unchanged_original_source(self):
        model = self.b7_model()
        original = copy.deepcopy(model.reference_curves[0])
        parent = PushoverParametersDialog(model)
        self.addCleanup(parent.deleteLater)
        self.addCleanup(parent.close)
        resolved = parent._reference_data_path(original)
        self.assertEqual(Path(resolved), B7_DIR / "force_displacement.txt")
        dlg = self.dialog(original, reference_data_path=resolved)
        self.assertEqual(dlg._record, dict(p_delta_label="Feff provided",
                                          axial_load_N=2176000., Lmeas_m=.5, L_top=0., L_bottom=0.,
                                          configuration="Double Cantilever", L_inflection_m=.5))
        altered = copy.deepcopy(original)
        altered["raw_y"][1] += .01
        self.assertIsNone(parent._reference_data_path(altered))
        model.file_path = None
        self.assertIsNone(parent._reference_data_path(original))
        self.assertEqual(model.reference_curves[0], original)

    def test_ordinary_project_save_load_preserves_correction_and_analysis_inputs(self):
        source_hash = hashlib.sha256(B7_MODEL.read_bytes()).hexdigest()
        model = self.b7_model()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            baseline_path = Path(folder) / "baseline.mf"
            corrected_path = Path(folder) / "corrected.mf"
            roundtrip_path = Path(folder) / "roundtrip.mf"
            model.save_to_file(str(baseline_path))
            baseline = json.loads(baseline_path.read_text())
            curve = model.reference_curves[0]
            dlg = self.dialog(curve, reference_data_path=str(B7_DIR / "force_displacement.txt"))
            dlg.chk_feff_to_fh.setChecked(True)
            dlg._on_accept()
            corrected = dlg.result_curve()
            model.reference_curves[0] = corrected
            model.save_to_file(str(corrected_path))
            reloaded = StructuralModel("Reloaded")
            reloaded.load_from_file(str(corrected_path))
            stored = reloaded.reference_curves[0]
            for key in RECORD_KEYS + ("feff_to_fh", "raw_x", "raw_y", "x", "y"):
                self.assertEqual(stored[key], corrected[key])
            self.assertEqual(stored["raw_x"], curve["raw_x"])
            self.assertEqual(stored["raw_y"], curve["raw_y"])
            reloaded.save_to_file(str(roundtrip_path))
            roundtrip = json.loads(roundtrip_path.read_text())
            for key in ("materials", "sections", "elements", "nodes", "load_cases", "loads",
                        "load_patterns", "frame_hinges", "hinge_properties", "rebar_sizes"):
                self.assertEqual(roundtrip[key], baseline[key], key)
        self.assertEqual(hashlib.sha256(B7_MODEL.read_bytes()).hexdigest(), source_hash)

    def test_reference_only_command_marks_dirty_undoes_redoes_and_refreshes_viewer(self):
        off, on = self.curve(), self.curve(feff_to_fh=True)
        model = SimpleNamespace(pushover_param_sets=[{"name": "PO1"}], reference_curves=[off])
        viewer = SimpleNamespace(isVisible=lambda: True, reload_sets=Mock())
        window = SimpleNamespace(_pushover_dlg=viewer)
        stack = QUndoStack()
        stack.setClean()
        stack.push(CmdEditPushoverParamSets(model, window, model.pushover_param_sets,
                                           new_curves=[on]))
        self.assertFalse(stack.isClean())
        self.assertEqual(model.reference_curves, [on])
        self.assertEqual(model.pushover_param_sets, [{"name": "PO1"}])
        stack.undo()
        self.assertTrue(stack.isClean())
        self.assertEqual(model.reference_curves, [off])
        stack.redo()
        self.assertFalse(stack.isClean())
        self.assertEqual(model.reference_curves, [on])
        self.assertEqual(viewer.reload_sets.call_count, 3)

    def test_main_handler_reference_only_accept_creates_reversible_command(self):
        off, on = self.curve(), self.curve(feff_to_fh=True)
        model = SimpleNamespace(pushover_param_sets=[{"name": "PO1"}], reference_curves=[off])
        stack = QUndoStack()
        stack.setClean()
        window = SimpleNamespace(model=model, is_locked=False, status=Mock(),
                                 add_command=stack.push)

        class EditedDialog:
            DialogCode = QDialog.DialogCode

            def __init__(self, edited_model, parent):
                self.model = edited_model

            def exec(self):
                # The actual parameter dialog writes accepted reference data itself.
                self.model.reference_curves = [copy.deepcopy(on)]
                return self.DialogCode.Accepted

            def result_sets(self):
                return copy.deepcopy(self.model.pushover_param_sets)

            def result_curves(self):
                return [copy.deepcopy(on)]

        with patch("app.dialogs.pushover_parameters_dialog.PushoverParametersDialog", EditedDialog):
            main_method("on_define_pushover_params")(window)
        self.assertEqual(stack.count(), 1)
        self.assertFalse(stack.isClean())
        self.assertEqual(model.reference_curves, [on])
        stack.undo()
        self.assertTrue(stack.isClean())
        self.assertEqual(model.reference_curves, [off])
        stack.redo()
        self.assertEqual(model.reference_curves, [on])
        window.status.showMessage.assert_called_once()

    def test_main_handler_cancel_leaves_reference_and_undo_stack_unchanged(self):
        original = self.curve()
        model = SimpleNamespace(pushover_param_sets=[{"name": "PO1"}],
                                reference_curves=[original])
        stack = QUndoStack()
        window = SimpleNamespace(model=model, is_locked=False, status=Mock(), add_command=stack.push)
        dialog = Mock()
        dialog.DialogCode = QDialog.DialogCode
        dialog.exec.return_value = QDialog.DialogCode.Rejected
        with patch("app.dialogs.pushover_parameters_dialog.PushoverParametersDialog",
                   return_value=dialog):
            main_method("on_define_pushover_params")(window)
        self.assertEqual(model.reference_curves, [original])
        self.assertEqual(stack.count(), 0)
        self.assertTrue(stack.isClean())
        dialog.result_curves.assert_not_called()

    def test_viewer_reload_invalidates_metrics_and_converted_series(self):
        model = StructuralModel("Reference reload")
        model.pushover_param_sets = [model.make_pushover_param_set("PO1")]
        viewer = PushoverCurveDialog(None, "", {}, model)
        self.addCleanup(viewer.deleteLater)
        self.addCleanup(viewer.close)
        viewer._metrics_key = ("cached old reference",)
        viewer._series_cache["old"] = [1., 2.]
        viewer._conv_cache["old"] = [3., 4.]
        with patch.object(viewer, "_redraw") as redraw:
            viewer.reload_sets()
        self.assertIsNone(viewer._metrics_key)
        self.assertEqual(viewer._series_cache, {})
        self.assertEqual(viewer._conv_cache, {})
        self.assertEqual(viewer.combo_sets.currentText(), "PO1")
        redraw.assert_called_once()


if __name__ == "__main__":
    unittest.main()
