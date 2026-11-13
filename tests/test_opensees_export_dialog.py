"""Offscreen checks for exporting unsaved data without changing model identity."""

import ast
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog

ROOT = Path(__file__).resolve().parents[1]


def load_dialog_module():
    theme = types.ModuleType("app.ui.theme")
    theme.apply_dialog_style = lambda widget: None
    path = ROOT / "app/dialogs/opensees_export_dialog.py"
    spec = importlib.util.spec_from_file_location("opensees_export_dialog_under_test", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"app.ui.theme": theme}):
        spec.loader.exec_module(module)
    return module


dialog_module = load_dialog_module()


class EditableModel:
    def __init__(self, source=None):
        self.name = "Unsaved: beam"
        self.file_path = str(source) if source else None
        self.active_model_path = self.file_path
        self.dirty = True
        self.nodes = [{"id": 1, "x": 0.125}]
        self.loads = [{"node_id": 1, "fx": 456.0}]
        self.cases = [{"name": "Gravity", "type": "Linear Static"},
                      {"name": "Cyclic", "type": "Nonlinear Static"},
                      {"name": "Stability", "type": "Buckling"},
                      {"name": "Transient", "type": "LTHA"}]

    def save_to_file(self, destination):
        # A serializer side effect on the copy must not escape to the original.
        self.file_path = destination
        self.active_model_path = destination
        self.dirty = False
        Path(destination).write_text(json.dumps({
            "info": {"name": self.name, "analysis_engine": "native", "last_run_case": "Cyclic"},
            "nodes": self.nodes, "loads": self.loads, "load_cases": self.cases,
        }), encoding="utf-8")


class OpenSeesExportDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.source = self.directory / "source.mf"
        self.source.write_text("original saved bytes", encoding="utf-8")
        self.model = EditableModel(self.source)
        self.backend = types.ModuleType("core.opensees_port.python_export")
        self.backend.supported_export_cases = lambda data: [
            case for case in data["load_cases"]
            if case["type"] in ("Linear Static", "Nonlinear Static", "Modal", "Buckling")
        ]
        self.backend.export_opensees_package = Mock(return_value={"cases": ["Cyclic"]})
        self.module_patch = patch.dict(sys.modules, {"core.opensees_port.python_export": self.backend})
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)
        self.dialog = dialog_module.OpenSeesExportDialog(self.model)
        self.addCleanup(self.dialog.close)
        self.addCleanup(self.dialog.deleteLater)

    def assert_model_unchanged(self):
        self.assertEqual(self.model.file_path, str(self.source))
        self.assertEqual(self.model.active_model_path, str(self.source))
        self.assertTrue(self.model.dirty)
        self.assertEqual(self.source.read_text(encoding="utf-8"), "original saved bytes")

    def test_snapshot_preserves_unsaved_values_and_original_model_identity(self):
        self.assertEqual(self.dialog.model_data["nodes"][0]["x"], 0.125)
        self.assertEqual(self.dialog.model_data["loads"][0]["fx"], 456.0)
        self.assertEqual(self.dialog.model_data["info"]["analysis_engine"], "native")
        self.assert_model_unchanged()

    def test_snapshot_supports_a_model_that_has_never_been_saved(self):
        model = EditableModel()
        data = dialog_module.snapshot_model_data(model)
        self.assertEqual(data["loads"], model.loads)
        self.assertIsNone(model.file_path)
        self.assertTrue(model.dirty)

    def test_supported_cases_use_last_run_case_and_include_native_source_models(self):
        self.assertEqual(self.dialog.case_list.count(), 3)
        self.assertEqual(self.dialog.selected_cases(), ["Cyclic"])
        self.dialog._check_cases(Qt.CheckState.Checked)
        self.assertEqual(self.dialog.selected_cases(), ["Gravity", "Cyclic", "Stability"])
        self.backend.export_opensees_package.assert_not_called()

    def test_success_exports_the_snapshot_and_selected_cases_without_saving(self):
        destination = self.directory / "portable"
        self.dialog.destination_edit.setText(str(destination))
        self.dialog._on_export()
        args, kwargs = self.backend.export_opensees_package.call_args
        self.assertEqual(args[0]["loads"], self.model.loads)
        self.assertEqual(args[1], str(destination))
        self.assertEqual(kwargs, {"case_names": ["Cyclic"]})
        self.assertEqual(self.dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(self.dialog.export_destination, str(destination.resolve()))
        self.assertIsNone(QApplication.overrideCursor())
        self.assert_model_unchanged()

    def test_no_cases_selected_does_not_export(self):
        self.dialog._check_cases(Qt.CheckState.Unchecked)
        with patch.object(dialog_module.QMessageBox, "warning") as warning:
            self.dialog._on_export()
        warning.assert_called_once()
        self.backend.export_opensees_package.assert_not_called()
        self.assert_model_unchanged()

    def test_existing_folder_failure_preserves_user_files_and_allows_retry(self):
        destination = self.directory / "occupied"
        destination.mkdir()
        protected = destination / "keep.txt"
        protected.write_text("keep", encoding="utf-8")
        self.dialog.destination_edit.setText(str(destination))
        self.backend.export_opensees_package.side_effect = ValueError("Destination folder is not empty")
        with patch.object(dialog_module.QMessageBox, "critical") as error:
            self.dialog._on_export()
        self.assertIn("not empty", error.call_args.args[2])
        self.assertEqual(protected.read_text(encoding="utf-8"), "keep")
        self.assertTrue(self.dialog.export_button.isEnabled())
        self.assertIsNone(self.dialog.export_manifest)
        self.assertIsNone(QApplication.overrideCursor())
        self.assert_model_unchanged()

    def test_cancel_does_not_export_or_save(self):
        self.dialog.reject()
        self.assertEqual(self.dialog.result(), QDialog.DialogCode.Rejected)
        self.backend.export_opensees_package.assert_not_called()
        self.assert_model_unchanged()

    def test_no_supported_cases_disables_export(self):
        self.backend.supported_export_cases = lambda data: []
        other = dialog_module.OpenSeesExportDialog(self.model)
        try:
            self.assertFalse(other.export_button.isEnabled())
            self.assertIn("Add a Linear Static", other.status_label.text())
        finally:
            other.close()


class MainWindowExportHandlerTests(unittest.TestCase):
    def test_handler_cancellation_does_not_touch_save_history_or_status(self):
        source = ROOT / "app/main.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        main_window = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
        method = next(node for node in main_window.body if isinstance(node, ast.FunctionDef)
                      and node.name == "on_export_opensees_python")
        namespace = {"QMessageBox": Mock()}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        dialog = types.SimpleNamespace(exec=lambda: QDialog.DialogCode.Rejected, DialogCode=QDialog.DialogCode)
        fake_module = types.ModuleType("app.dialogs.opensees_export_dialog")
        fake_module.OpenSeesExportDialog = Mock(return_value=dialog)
        host = types.SimpleNamespace(model=EditableModel(), status=Mock(), on_save_model=Mock(),
                                     _history_controller=Mock(), undo_stack=Mock())
        with patch.dict(sys.modules, {"app.dialogs.opensees_export_dialog": fake_module}):
            self.assertFalse(namespace["on_export_opensees_python"](host))
        fake_module.OpenSeesExportDialog.assert_called_once_with(host.model, parent=host)
        host.on_save_model.assert_not_called()
        host.status.showMessage.assert_not_called()
        host._history_controller.note_saved.assert_not_called()
        host.undo_stack.setClean.assert_not_called()


if __name__ == "__main__":
    unittest.main()
