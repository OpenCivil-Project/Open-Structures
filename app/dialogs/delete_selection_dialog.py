"""Review a deletion without changing the model or running an undo command."""

from collections import OrderedDict

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from app.ui.theme import apply_dialog_style


class DeleteSelectionDialog(QDialog):
    def __init__(self, review, parent=None):
        super().__init__(parent)
        self.review = review
        self.setWindowTitle("Delete selection")
        self.setModal(True)
        self.resize(480, 410)
        self.setMinimumSize(340, 260)
        apply_dialog_style(self)
        self._signature = None
        self._updating = False
        self._entry_items = {}
        self._group_items = {}
        self._structure = None

        layout = QVBoxLayout(self)
        explanation = QLabel("Choose what to delete. Unchecked items will be kept.")
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.tree.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.tree, 1)

        self.message_label = QLabel()
        self.message_label.setWordWrap(True)
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message_label)
        self.summary_label = QLabel()
        layout.addWidget(self.summary_label)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setObjectName("danger")
        self.btn_delete.setAutoDefault(False)
        self.btn_delete.clicked.connect(self.accept)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setDefault(True)
        self.btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self.btn_delete)
        buttons.addWidget(self.btn_cancel)
        layout.addLayout(buttons)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(250)
        self._refresh_timer.timeout.connect(self._refresh)
        self._render()

    def showEvent(self, event):
        self._refresh()
        self._refresh_timer.start()
        super().showEvent(event)

    def done(self, result):
        self._refresh_timer.stop()
        super().done(result)

    def accept(self):
        # Resolve the current model once more before yielding the reviewed choice.
        rendered = self._signature
        self._refresh()
        if self.review.signature != rendered:
            self.message_label.setText("Selection changed. Review it again.")
            self.message_label.setVisible(True)
            return
        if self.review.has_changes:
            self.review.approved_signature = self.review.signature
            super().accept()

    def _refresh(self):
        self.review.refresh()
        if self.review.signature != self._signature:
            self._render()

    def _render(self):
        groups = OrderedDict()
        for entry in self.review.entries:
            groups.setdefault(entry.group, []).append(entry)
        structure = tuple((group, tuple(entry.key for entry in entries))
                          for group, entries in groups.items())
        rebuild = structure != self._structure
        expanded = {
            group for group, item in self._group_items.items() if item.isExpanded()
        }
        vertical = self.tree.verticalScrollBar().value()
        horizontal = self.tree.horizontalScrollBar().value()
        self._updating = True
        try:
            if rebuild:
                self.tree.clear()
                self._entry_items.clear()
                self._group_items.clear()

            for group, entries in groups.items():
                enabled = [entry for entry in entries if entry.enabled]
                checked = sum(bool(entry.checked) for entry in entries)
                parent = (QTreeWidgetItem() if rebuild else self._group_items[group])
                parent.setText(0, f"{group} ({checked}/{len(entries)})")
                parent.setData(0, Qt.ItemDataRole.UserRole, ("group", group))
                parent.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                if not enabled:
                    parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
                state = Qt.CheckState.Unchecked
                if enabled and all(entry.checked for entry in enabled):
                    state = Qt.CheckState.Checked
                elif any(entry.checked for entry in enabled):
                    state = Qt.CheckState.PartiallyChecked
                parent.setCheckState(0, state)
                font = parent.font(0)
                font.setBold(True)
                parent.setFont(0, font)
                if rebuild:
                    self.tree.addTopLevelItem(parent)
                    self._group_items[group] = parent
                    parent.setExpanded(group in expanded)

                for entry in entries:
                    child = (QTreeWidgetItem() if rebuild else self._entry_items[entry.key])
                    child.setText(0, entry.label)
                    child.setData(0, Qt.ItemDataRole.UserRole, ("entry", entry.key))
                    child.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                    if not entry.enabled:
                        child.setFlags(Qt.ItemFlag.NoItemFlags)
                    child.setCheckState(0, Qt.CheckState.Checked if entry.checked
                                        else Qt.CheckState.Unchecked)
                    child.setToolTip(0, entry.reason or entry.label)
                    if rebuild:
                        parent.addChild(child)
                        self._entry_items[entry.key] = child

            self.summary_label.setText(f"{self.review.delete_count} item(s) to delete")
            self.message_label.setText(self.review.message or "")
            self.message_label.setVisible(bool(self.review.message))
            self.btn_delete.setEnabled(bool(self.review.has_changes))
            self._signature = self.review.signature
            self._structure = structure
        finally:
            self._updating = False
        self.tree.verticalScrollBar().setValue(vertical)
        self.tree.horizontalScrollBar().setValue(horizontal)

    def _on_item_changed(self, item, column):
        if self._updating or column != 0:
            return
        payload = item.data(0, Qt.ItemDataRole.UserRole)
        if not payload:
            return
        kind, identity = payload
        checked = item.checkState(0) == Qt.CheckState.Checked
        if kind == "group":
            keys = [entry.key for entry in self.review.entries
                    if entry.group == identity and entry.enabled]
        else:
            keys = [identity]
        self.review.set_checked(keys, checked)
        self._render()
