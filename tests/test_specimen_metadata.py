"""Specimen metadata stays opaque and survives ordinary editing/persistence."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from PyQt6.QtGui import QUndoStack
from app.commands import CmdEditPushoverParamSets
from core.model import StructuralModel
from core.reference_curve import make_reference_curve, read_peer_reference_metadata
from tests import test_reference_curve_correction_dialog as workflow


class SpecimenMetadataTests(workflow.ReferenceCorrectionDialogTests):
    # Reuse Qt helpers, without repeating the existing test suite.
    def test_arm_numbers_require_a_chosen_unit_and_keep_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / "metadata.txt"
            record.write_text("P-D: P Ram rotation decreases V\nL-Top: 0\nL-Bottom: 1,208\n"
                              "Test Configuration: Cantilever with a loading head\n", encoding="utf-8")
            metadata = read_peer_reference_metadata(metadata_path=record)
            self.assertEqual(metadata["L_bottom"], 1208.)
            self.assertNotIn("arm_unit", metadata)
            curve = make_reference_curve("Arms", [-1, 1], [-2, 2], "in", "kip", **metadata)
            dlg = self.dialog(curve)
            self.assertEqual(dlg.combo_arm_unit.currentData(), "")
            self.assertIn("unit unspecified", dlg.lbl_arms.text())
            dlg.combo_arm_unit.setCurrentText("cm")
            dlg._on_accept()
            stored = dlg.result_curve()
            self.assertEqual(stored["arm_unit"], "cm")
            self.assertEqual(stored["L_bottom"], 1208.)
            self.assertEqual(stored["configuration"], metadata["configuration"])
            reopened = self.dialog(stored)
            self.assertEqual(reopened.combo_arm_unit.currentText(), "cm")
            self.assertEqual(reopened._build_curve(), stored)

    def test_metadata_undo_redo_and_save_load(self):
        model = StructuralModel("Metadata")
        original = make_reference_curve("Reference", [-1, 1], [-2, 2], "mm", "kN")
        modified = copy.deepcopy(original)
        modified.update(L_top=0., L_bottom=12., arm_unit="in", configuration="Cantilever")
        model.reference_curves = [original]
        stack = QUndoStack()
        stack.push(CmdEditPushoverParamSets(model, None, model.pushover_param_sets,
                                           new_curves=[modified]))
        self.assertEqual(model.reference_curves, [modified])
        stack.undo()
        self.assertEqual(model.reference_curves, [original])
        stack.redo()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            path = Path(folder) / "metadata.mf"
            model.save_to_file(str(path))
            reloaded = StructuralModel("Reloaded")
            reloaded.load_from_file(str(path))
            self.assertEqual(reloaded.reference_curves[0], modified)

    def test_general_peer_validation_roundtrips_unchanged_and_clears_on_other_load(self):
        block = {"custom": [None, True, "source", {"arms": [0, 1208.], "unknown": -3}],
                 "material_contexts": {"core": {"fcc": 123.}}}
        model = StructuralModel("Provenance")
        model.peer_validation = copy.deepcopy(block)
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            first, second, plain = [Path(folder) / name for name in ("first.mf", "second.mf", "plain.mf")]
            model.save_to_file(str(first))
            reloaded = StructuralModel("Reloaded")
            reloaded.load_from_file(str(first))
            self.assertEqual(reloaded.peer_validation, block)
            reloaded.save_to_file(str(second))
            self.assertEqual(json.loads(second.read_text())["peer_validation"], block)
            StructuralModel("Plain").save_to_file(str(plain))
            self.assertNotIn("peer_validation", json.loads(plain.read_text()))
            reloaded.load_from_file(str(plain))
            self.assertFalse(hasattr(reloaded, "peer_validation"))
            self.assertEqual(model.peer_validation, block)


# Inherited tests are already covered by their own module.
for _name in list(vars(workflow.ReferenceCorrectionDialogTests)):
    if _name.startswith("test_"):
        setattr(SpecimenMetadataTests, _name, None)

if __name__ == "__main__":
    unittest.main()
