from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QListWidget,
    QPushButton, QMessageBox, QWidget,
)
from PyQt6.QtCore import Qt

from app.commands import CmdAssignSection
from app.ui.theme import apply_dialog_style
from core.nonprismatic import is_nonprismatic_section


class AssignFrameSectionDialog(QDialog):
    """Minimal Assign Frame Section dialog with undo/redo via CmdAssignSection."""

    def __init__(self, main_window, preselected=None, parent=None):
        qt_parent = parent if isinstance(parent, QWidget) else (
            main_window if isinstance(main_window, QWidget) else None
        )
        super().__init__(qt_parent)
        apply_dialog_style(self)
        self.main_window = main_window
        self.model = main_window.model

        self.setWindowTitle("Assign Frame Section")
        self.resize(360, 400)

        layout = QVBoxLayout(self)

        selected = list(getattr(main_window, "selected_ids", []) or [])
        frame_ids = [eid for eid in selected if eid in self.model.elements]
        self.lbl_count = QLabel(
            f"Selected frame elements: {len(frame_ids)}"
            if frame_ids
            else "No frame elements selected. Select frames in the viewport first."
        )
        self.lbl_count.setWordWrap(True)
        layout.addWidget(self.lbl_count)

        layout.addWidget(QLabel("Frame Section Property:"))
        self.list_sections = QListWidget()
        for name, sec in self.model.sections.items():
            tag = " [Nonprismatic]" if is_nonprismatic_section(sec) else ""
            self.list_sections.addItem(f"{name}{tag}")
            item = self.list_sections.item(self.list_sections.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, name)
            if preselected and name == preselected:
                self.list_sections.setCurrentItem(item)
        if self.list_sections.currentRow() < 0 and self.list_sections.count() > 0:
            self.list_sections.setCurrentRow(0)
        layout.addWidget(self.list_sections, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_apply = QPushButton("Apply")
        self.btn_apply.setObjectName("secondary")
        self.btn_apply.clicked.connect(self._apply)
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_apply)
        btn_row.addWidget(self.btn_ok)
        btn_row.addWidget(self.btn_cancel)
        layout.addLayout(btn_row)

    def _selected_section_name(self):
        item = self.list_sections.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _apply(self):
        selected = list(getattr(self.main_window, "selected_ids", []) or [])
        frame_ids = [eid for eid in selected if eid in self.model.elements]
        if not frame_ids:
            QMessageBox.warning(self, "Selection Error", "Please select at least one Frame Element.")
            return False

        sec_name = self._selected_section_name()
        sec = self.model.sections.get(sec_name)
        if sec is None:
            QMessageBox.warning(self, "Section Error", "Please select a valid Frame Section.")
            return False

        cmd = CmdAssignSection(self.model, self.main_window, frame_ids, sec)
        self.main_window.add_command(cmd)
        if hasattr(self.main_window, "status"):
            self.main_window.status.showMessage(
                f"Assigned section '{sec.name}' to {len(frame_ids)} frame element(s)."
            )
        return True

    def _on_ok(self):
        if self._apply():
            self.accept()
