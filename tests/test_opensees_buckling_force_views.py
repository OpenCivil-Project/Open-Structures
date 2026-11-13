"""Buckling force views use physical reference loads, independently of mode scale."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication, QLabel, QTableWidget, QTabWidget

from app.dialogs.display_forces_dialog import DisplayForcesDialog
from app.dialogs.spy_dialogs import (
    FBDViewerDialog, ForceStateSelector, MatrixSpyDialog, MemberAnalyzer,
    _force_state_label,
)
from core.model import StructuralModel
from core.opensees_port.os_buckling import run_opensees_buckling
from core.opensees_port.os_force_recovery import (
    is_opensees_buckling_result, opensees_force_state_label,
    select_opensees_force_state,
)
from core.units import unit_registry
from test_opensees_buckling import column_model


REFERENCE_LABEL = "Buckling reference loads (factor 1.0)"


class OpenSeesBucklingForceViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        data = column_model(load=10.0)
        data["grid"] = {"x": [0.0], "y": [0.0], "z": [0.0, 3.0]}
        # Simultaneous compression and lateral bending exercise all force views.
        data["loads"][0]["fx"] = 0.05
        data["load_cases"].append({"name": "Gravity", "type": "Linear Static",
                                  "loads": [["Compression", 1.0]]})
        data["load_cases"].append({"name": "Modal", "type": "Modal", "num_modes": 2})
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "column_BUCKLING_results.json"
            run_opensees_buckling(data, str(output), "BUCKLING")
            cls.reference_result = json.loads(output.read_text(encoding="utf-8"))
        cls.model_data = data

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.base = self.folder / "column"
        self.model_path = self.base.with_suffix(".mf")
        self.model_path.write_text(json.dumps(self.model_data), encoding="utf-8")
        self.model = StructuralModel("Force-view test")
        self.model.load_from_file(str(self.model_path))
        self.model.file_path = str(self.model_path)
        self.result = copy.deepcopy(self.reference_result)
        self.model.results = self.result
        self.result_path = self.save_result("BUCKLING", self.result)
        static = copy.deepcopy(self.result)
        static["info"].update(type="Linear Static", case_name="Gravity")
        self.save_result("Gravity", static)
        self.save_result("Modal", {"info": {"engine": "opensees", "type": "Modal",
                                            "case_name": "Modal"}})
        self.model.valid_result_paths = [str(path) for path in self.folder.glob("*_results.json")]
        self.matrix_path = str(self.base) + "_BUCKLING_matrices.json"
        # A leftover native file must never supply buckling force amplitudes.
        Path(self.matrix_path).write_text(json.dumps({"53": {"fef": [999.0] * 12}}),
                                         encoding="utf-8")
        self.addCleanup(self.app.processEvents)

    def save_result(self, name, result):
        path = Path(str(self.base) + f"_{name}_results.json")
        path.write_text(json.dumps(result), encoding="utf-8")
        return str(path)

    def close_dialog(self, dialog):
        dialog.close()
        dialog.deleteLater()
        self.app.processEvents()

    def test_canonical_reference_selection_survives_mode_displacement_mutation(self):
        reference = self.result["buckling_reference_displacements"]
        self.result["displacements"] = self.result["mode_shapes"]["Mode 2"]
        before = json.dumps(self.result, sort_keys=True)
        state = select_opensees_force_state(self.result)
        self.assertIs(state["displacements"], reference)
        self.assertIs(state["opensees_forces"], self.result["opensees_forces"])
        self.assertEqual(json.dumps(self.result, sort_keys=True), before)
        self.assertEqual(opensees_force_state_label(self.result), REFERENCE_LABEL)

    def test_member_analyzer_uses_reference_forces_for_every_mode_scale(self):
        expected = np.asarray(self.result["opensees_forces"]["53"]["end_forces"])
        self.assertAlmostEqual(abs(expected[0]), 10.0, places=10)
        self.assertGreater(np.linalg.norm(expected[[1, 2, 4, 5]]), 0.05)
        for mode in self.result["mode_shapes"].values():
            for scale in (0.0, 0.1, 100.0):
                self.result["displacements"] = {
                    nid: (np.asarray(vector) * scale).tolist() for nid, vector in mode.items()
                }
                with patch("app.dialogs.spy_dialogs.get_cached_matrices",
                           side_effect=AssertionError("No native force reconstruction")):
                    analyzer = MemberAnalyzer(self.model.elements[53], self.model,
                                              results_dict=self.result,
                                              matrices_path=self.matrix_path)
                self.assertTrue(analyzer.forces_loaded, analyzer.force_recovery_error)
                np.testing.assert_array_equal(analyzer.end_forces, expected)
                np.testing.assert_allclose(abs(analyzer.P), 10.0, atol=1e-10)
                self.assertTrue(np.isnan(analyzer.Defl_2_Abs).all())

    def test_matrix_spy_shows_reference_end_forces_and_explicit_semantics(self):
        self.result["displacements"] = self.result["mode_shapes"]["Mode 2"]
        self.save_result("BUCKLING", self.result)
        dialog = MatrixSpyDialog(53, self.model, self.matrix_path, step_number=12)
        self.addCleanup(self.close_dialog, dialog)
        self.assertIsNone(dialog.step_number)
        self.assertIn(REFERENCE_LABEL, dialog.force_source_label.text())
        self.assertEqual(dialog.force_state_combo.itemText(0), REFERENCE_LABEL)
        self.assertEqual(dialog.force_state_combo.count(), 1)
        self.assertEqual(dialog.findChild(QTabWidget).tabText(0), "OpenSees Forces")
        notes = " ".join(label.text() for label in dialog.findChildren(QLabel))
        self.assertIn("arbitrary amplitude", notes)
        table = dialog.findChild(QTableWidget)
        self.assertEqual(table.rowCount(), 12)
        expected = self.result["opensees_forces"]["53"]["end_forces"]
        for row, force in enumerate(expected):
            value = unit_registry.to_display_force(force)
            if row % 6 >= 3:
                value *= unit_registry.length_scale
            self.assertEqual(table.item(row, 1).text(), f"{value:.6g}")

    def test_fbd_keeps_buckling_case_and_recovers_physical_reference(self):
        dialog = FBDViewerDialog(53, self.model, self.result_path,
                                 self.matrix_path, step_number=12)
        self.addCleanup(self.close_dialog, dialog)
        self.assertIsNone(dialog.step_number)
        self.assertIn(REFERENCE_LABEL, dialog.force_source_label.text())
        self.assertGreaterEqual(dialog.case_combo.findData("BUCKLING"), 0)
        self.assertGreaterEqual(dialog.case_combo.findData("Gravity"), 0)
        self.assertEqual(dialog.case_combo.findData("Modal"), -1)
        self.assertIsNone(dialog.force_recovery_error)
        np.testing.assert_array_equal(dialog.forces_base,
                                      self.result["opensees_forces"]["53"]["end_forces"])
        self.assertEqual(dialog.force_state_combo.count(), 1)
        dialog.case_combo.setCurrentIndex(dialog.case_combo.findData("Gravity"))
        self.assertIn("Final state", dialog.force_source_label.text())
        self.assertNotIn("Buckling reference", dialog.force_source_label.text())
        dialog.case_combo.setCurrentIndex(dialog.case_combo.findData("BUCKLING"))
        self.assertIn(REFERENCE_LABEL, dialog.force_source_label.text())
        self.assertIsNone(dialog.step_number)
        np.testing.assert_array_equal(dialog.forces_base,
                                      self.result["opensees_forces"]["53"]["end_forces"])

    def test_display_force_dialog_offers_buckling_with_reference_label(self):
        with patch("app.dialogs.display_forces_dialog.get_cached_json",
                   return_value=self.result):
            dialog = DisplayForcesDialog(self.model, available_cases=["BUCKLING", "Gravity"],
                                          base_path=str(self.base))
        self.addCleanup(self.close_dialog, dialog)
        self.assertGreaterEqual(dialog.cb_case.findText("BUCKLING"), 0)
        self.assertEqual(dialog.cb_case.findText("Modal"), -1)
        self.assertIn(REFERENCE_LABEL, dialog.force_source_label.text())
        self.assertIn("arbitrary", dialog.force_source_label.toolTip())
        settings = dialog.get_current_settings()
        self.assertEqual(settings["load_case"], "BUCKLING")
        self.assertIsNone(settings["step_number"])
        self.assertTrue(dialog.gb_multi.isHidden())

    def test_native_buckling_remains_excluded(self):
        self.model.analysis_engine = "native"
        self.model.results = {"info": {"engine": "native", "type": "Buckling Analysis",
                                       "case_name": "BUCKLING"}}
        self.assertFalse(is_opensees_buckling_result(self.model.results, self.model))
        with patch("app.dialogs.display_forces_dialog.get_cached_json",
                   return_value={"info": {"engine": "native", "case_name": "Gravity"}}):
            dialog = DisplayForcesDialog(self.model, base_path=str(self.base))
        self.addCleanup(self.close_dialog, dialog)
        self.assertEqual(dialog.cb_case.findText("BUCKLING"), -1)
        self.assertGreaterEqual(dialog.cb_case.findText("Gravity"), 0)

    def test_older_buckling_result_reports_missing_force_data(self):
        del self.result["opensees_forces"]
        analyzer = MemberAnalyzer(self.model.elements[53], self.model,
                                  results_dict=self.result, matrices_path=self.matrix_path)
        self.assertFalse(analyzer.forces_loaded)
        self.assertIn("Rerun", analyzer.force_recovery_error)
        self.save_result("BUCKLING", self.result)
        dialog = MatrixSpyDialog(53, self.model, self.matrix_path)
        self.addCleanup(self.close_dialog, dialog)
        self.assertIsNone(dialog.findChild(QTableWidget))
        notes = " ".join(label.text() for label in dialog.findChildren(QLabel))
        self.assertIn("Rerun", notes)

    def test_static_final_and_saved_state_selection_stays_unchanged(self):
        saved = {"step": 9, "opensees_forces": {}, "displacements": {"1": [0.0] * 6}}
        result = {"info": {"engine": "opensees", "type": "Nonlinear Static"},
                  "opensees_forces": {}, "saved_states": [saved]}
        self.assertIs(select_opensees_force_state(result), result)
        self.assertIs(select_opensees_force_state(result, 1), saved)
        self.assertEqual(_force_state_label(result, None), "Final state")
        self.assertIn("step 9", _force_state_label(result, 1))
        selector = ForceStateSelector()
        self.addCleanup(selector.deleteLater)
        selector.populate(result, 1)
        self.assertEqual(selector.combo.count(), 2)
        self.assertEqual(selector.current_step(), 1)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            select_opensees_force_state(result, 2)


if __name__ == "__main__":
    unittest.main()
