"""Case persistence and user controls for elastic OpenSees buckling."""
import json
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication
from app.dialogs.load_case_dialog import LoadCaseDetailDialog
from core.model import LoadCase, StructuralModel
from core.loads import LoadPattern


class BucklingCasePersistenceTests(unittest.TestCase):
    def round_trip(self, case, *, legacy=False):
        model = StructuralModel("Buckling controls")
        model.load_cases = {case.name: case}
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-case-") as directory:
            filename = Path(directory) / "case.mf"
            model.save_to_file(str(filename))
            data = json.loads(filename.read_text(encoding="utf-8"))
            if legacy:
                for item in data["load_cases"]:
                    item.pop("eigen_tol", None)
                    item.pop("buckling_segments", None)
                filename.write_text(json.dumps(data), encoding="utf-8")
            restored = StructuralModel("Restored")
            restored.load_from_file(str(filename))
        return data["load_cases"][0], restored.load_cases[case.name]

    def test_buckling_controls_and_reference_loads_round_trip(self):
        case = LoadCase("Buckling", "Buckling")
        case.loads = [("Axial", 2.5), ("Lateral", .75)]
        case.num_modes, case.eigen_tol, case.buckling_segments = 4, 2e-8, 16
        saved, loaded = self.round_trip(case)
        self.assertEqual((loaded.num_modes, loaded.eigen_tol, loaded.buckling_segments), (4, 2e-8, 16))
        self.assertEqual(loaded.loads, case.loads)
        self.assertEqual(saved["buckling_segments"], 16)

    def test_counts_beyond_former_opensees_limits_round_trip(self):
        case = LoadCase("Buckling", "Buckling")
        case.num_modes, case.buckling_segments = 1000, 101
        saved, loaded = self.round_trip(case)
        self.assertEqual((saved["num_modes"], saved["buckling_segments"]), (1000, 101))
        self.assertEqual((loaded.num_modes, loaded.buckling_segments), (1000, 101))

    def test_legacy_buckling_case_defaults_without_changing_other_case_payloads(self):
        _, loaded = self.round_trip(LoadCase("Buckling", "Buckling"), legacy=True)
        self.assertEqual((loaded.eigen_tol, loaded.buckling_segments), (1e-9, 8))
        saved, loaded = self.round_trip(LoadCase("Static", "Linear Static"))
        self.assertNotIn("eigen_tol", saved)
        self.assertNotIn("buckling_segments", saved)
        self.assertEqual(loaded.case_type, "Linear Static")


class BucklingCaseDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, engine):
        model = StructuralModel("Dialog")
        model.analysis_engine = engine
        model.load_patterns = {"Axial": LoadPattern("Axial")}
        case = LoadCase("Buckling", "Buckling")
        case.loads = [("Axial", 2.5)]
        case.mass_source = "Retained mass"
        model.load_cases = {case.name: case}
        dialog = LoadCaseDetailDialog(model, case)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        return dialog, case

    def test_opensees_controls_preserve_reference_loads_and_irrelevant_mass_setting(self):
        dialog, case = self.dialog("opensees")
        self.assertTrue(dialog.combo_buck_mass.isHidden())
        self.assertFalse(dialog.combo_buck_mass.isEnabled())
        self.assertTrue(dialog.grp_stiffness.isHidden())
        self.assertEqual(dialog.spin_buck_segments.value(), 8)
        self.assertIn("elastic frame buckling", dialog.lbl_buckling_scope.text())
        dialog.spin_buck_segments.setValue(12)
        dialog.input_buck_tol.setText("2.5e-8")
        saved = dialog.get_data()
        self.assertEqual((saved.buckling_segments, saved.eigen_tol), (12, 2.5e-8))
        self.assertEqual(saved.loads, case.loads)
        self.assertEqual(saved.mass_source, case.mass_source)
        self.assertIsNone(saved.continue_from_case)

    def test_native_controls_keep_existing_mass_and_stiffness_fields(self):
        dialog, _ = self.dialog("native")
        self.assertFalse(dialog.combo_buck_mass.isHidden())
        self.assertTrue(dialog.combo_buck_mass.isEnabled())
        self.assertFalse(dialog.grp_stiffness.isHidden())
        self.assertFalse(hasattr(dialog, "spin_buck_segments"))
        self.assertEqual(dialog.spin_buck_modes.maximum(), 999)
        self.assertEqual(dialog.get_data().case_type, "Buckling")

    def test_opensees_counts_exceed_former_limits_without_widget_clamping(self):
        dialog, _ = self.dialog("opensees")
        self.assertEqual(dialog.spin_buck_modes.maximum(), 2_147_483_647)
        self.assertEqual(dialog.spin_buck_segments.maximum(), 2_147_483_647)
        dialog.spin_buck_modes.setValue(1000)
        dialog.spin_buck_segments.setValue(101)
        saved = dialog.get_data()
        self.assertEqual((saved.num_modes, saved.buckling_segments), (1000, 101))


if __name__ == "__main__":
    unittest.main()
