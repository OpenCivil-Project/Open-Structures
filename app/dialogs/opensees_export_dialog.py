"""Export the editable model through the existing OpenSees converter."""

from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
)

from app.ui.theme import apply_dialog_style
from app.ui.interactions import attach_progress_button


def snapshot_model_data(model):
    """Use the existing serializer on a copy, without saving the user's model."""
    editable_copy = deepcopy(model)
    with tempfile.TemporaryDirectory(prefix="opencivil-opensees-export-") as temporary:
        path = Path(temporary) / "model.mf"
        editable_copy.save_to_file(str(path))
        return json.loads(path.read_text(encoding="utf-8-sig"))


def suggested_folder_name(model_name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(model_name or "model"))
    return (name.strip().rstrip(". ") or "model") + "_opensees"


class OpenSeesExportDialog(QDialog):
    def __init__(self, model, parent=None):
        super().__init__(parent)
        from core.opensees_port.python_export import supported_export_cases

        self.setWindowTitle("Export OpenSees Python")
        self.resize(570, 440)
        apply_dialog_style(self)
        self.model_data = snapshot_model_data(model)
        self.export_manifest = None
        self.export_destination = None
        self.folder_name = suggested_folder_name(getattr(model, "name", "model"))

        layout = QVBoxLayout(self)
        description = QLabel(
            "Create a portable folder that runs the selected cases through the "
            "existing OpenSees converter. Exporting does not run an analysis."
        )
        description.setWordWrap(True)
        layout.addWidget(description)
        layout.addWidget(QLabel("Analysis cases:"))
        self.case_list = QListWidget()
        preferred = self.model_data.get("info", {}).get("last_run_case")
        cases = supported_export_cases(self.model_data)
        initial_name = preferred if any(c["name"] == preferred for c in cases) else (
            cases[0]["name"] if cases else None
        )
        for case in cases:
            item = QListWidgetItem(f"{case['name']}  ({case['type']})")
            item.setData(Qt.ItemDataRole.UserRole, case["name"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if case["name"] == initial_name else Qt.CheckState.Unchecked
            )
            self.case_list.addItem(item)
        layout.addWidget(self.case_list)

        case_buttons = QHBoxLayout()
        select_all = QPushButton("Select All")
        select_all.clicked.connect(lambda: self._check_cases(Qt.CheckState.Checked))
        clear_all = QPushButton("Clear")
        clear_all.clicked.connect(lambda: self._check_cases(Qt.CheckState.Unchecked))
        case_buttons.addWidget(select_all)
        case_buttons.addWidget(clear_all)
        case_buttons.addStretch()
        layout.addLayout(case_buttons)
        prerequisite_label = QLabel("Required prerequisite cases are included automatically.")
        prerequisite_label.setWordWrap(True)
        layout.addWidget(prerequisite_label)

        layout.addWidget(QLabel("Export folder (new or empty):"))
        destination_row = QHBoxLayout()
        source = getattr(model, "file_path", None)
        base = Path(source).expanduser().resolve().parent if source else Path.cwd()
        self.destination_edit = QLineEdit(str(base / self.folder_name))
        destination_row.addWidget(self.destination_edit)
        browse_button = QPushButton("Browse...")
        browse_button.clicked.connect(self._browse_destination)
        destination_row.addWidget(browse_button)
        layout.addLayout(destination_row)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        if not cases:
            self.status_label.setText(
                "Add a Linear Static, Nonlinear Static, Modal or Buckling case before exporting."
            )
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.export_button = QPushButton("Export")
        self.export_button.setObjectName("primary")
        self.export_button.setEnabled(bool(cases))
        self.export_button.clicked.connect(self._on_export)
        self._export_progress = attach_progress_button(self.export_button)
        buttons.addWidget(self.export_button)
        cancel_button = QPushButton("Cancel")
        cancel_button.setObjectName("secondary")
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(cancel_button)
        layout.addLayout(buttons)

    def _check_cases(self, state):
        for index in range(self.case_list.count()):
            self.case_list.item(index).setCheckState(state)

    def selected_cases(self):
        return [
            self.case_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.case_list.count())
            if self.case_list.item(index).checkState() == Qt.CheckState.Checked
        ]

    def _browse_destination(self):
        current = Path(self.destination_edit.text().strip() or Path.cwd()).expanduser()
        parent = current if current.is_dir() else current.parent
        selected = QFileDialog.getExistingDirectory(self, "Choose Parent Folder", str(parent))
        if selected:
            self.destination_edit.setText(str(Path(selected) / self.folder_name))

    def _on_export(self):
        from core.opensees_port.python_export import export_opensees_package

        cases = self.selected_cases()
        if not cases:
            QMessageBox.warning(self, "Select a Case", "Select at least one analysis case to export.")
            return
        destination = self.destination_edit.text().strip()
        if not destination:
            QMessageBox.warning(self, "Choose a Folder", "Choose a new or empty export folder.")
            return
        self.status_label.setText("Preparing the portable OpenSees folder...")
        self._export_progress.start_progress(indeterminate=True, text="Exporting...")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            manifest = export_opensees_package(self.model_data, destination, case_names=cases)
        except Exception as exc:
            self.status_label.setText("Export failed. Review the message and choose another folder if needed.")
            QMessageBox.critical(self, "OpenSees Export Error", str(exc))
        else:
            self.export_manifest = manifest
            self.export_destination = str(Path(destination).expanduser().resolve())
            self.accept()
        finally:
            QApplication.restoreOverrideCursor()
            self._export_progress.reset_progress()
            self.export_button.setEnabled(True)
