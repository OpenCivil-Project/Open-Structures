"""The deletion review delegates choices and leaves execution to its caller."""

import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog

from app.dialogs.delete_selection_dialog import DeleteSelectionDialog


def entry(group, identity, *, enabled=True, reason=""):
    return SimpleNamespace(key=(group, identity), group=group, label=f"{group} {identity}",
                           checked=enabled, enabled=enabled, reason=reason)


class FakeReview:
    def __init__(self, entries):
        self.entries = entries
        self.message = ""
        self.calls = []
        self.refresh_count = 0
        self.pending = None
        self.executions = 0

    @property
    def signature(self):
        return tuple((e.key, e.label, e.checked, e.enabled, e.reason) for e in self.entries), self.message

    @property
    def delete_count(self):
        return sum(e.checked for e in self.entries)

    @property
    def has_changes(self):
        return bool(self.delete_count)

    def refresh(self):
        self.refresh_count += 1
        if self.pending is not None:
            self.entries = self.pending
            self.pending = None

    def set_checked(self, keys, checked):
        self.calls.append((tuple(keys), checked))
        for e in self.entries:
            if e.key in keys and e.enabled:
                e.checked = checked
        # The engine controls relationships, not the dialog.
        if ("Loads", 1) in keys and not checked:
            for e in self.entries:
                if e.key == ("Frames", 1):
                    e.checked = False
            self.message = "Frame 1 will be kept because its load is kept."

    def build_command(self, *_args):
        self.executions += 1
        raise AssertionError("The review dialog must not execute commands")


class DeleteSelectionDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, entries):
        review = FakeReview(entries)
        dlg = DeleteSelectionDialog(review)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()
        return dlg, review

    def test_group_toggle_is_one_batch_and_keeps_protected_children_disabled(self):
        dlg, review = self.dialog([entry("Frames", 1), entry("Frames", 2),
                                   entry("Joints", 1, enabled=False, reason="Still in use")])
        self.assertEqual(dlg._group_items["Frames"].text(0), "Frames (2/2)")
        self.assertFalse(dlg._entry_items[("Joints", 1)].flags() & Qt.ItemFlag.ItemIsEnabled)
        self.assertEqual(dlg._entry_items[("Joints", 1)].toolTip(0), "Still in use")
        dlg._group_items["Frames"].setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(review.calls, [((("Frames", 1), ("Frames", 2)), False)])
        self.assertEqual(dlg._group_items["Frames"].text(0), "Frames (0/2)")
        self.assertFalse(dlg.btn_delete.isEnabled())
        dlg._entry_items[("Frames", 2)].setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(dlg._group_items["Frames"].checkState(0), Qt.CheckState.PartiallyChecked)
        self.assertTrue(dlg.btn_delete.isEnabled())

    def test_individual_choice_renders_engine_dependencies_and_preserves_expansion(self):
        dlg, review = self.dialog([entry("Frames", 1), entry("Frames", 2), entry("Loads", 1)])
        dlg._group_items["Loads"].setExpanded(True)
        dlg._entry_items[("Loads", 1)].setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(review.calls, [((("Loads", 1),), False)])
        self.assertEqual(dlg._entry_items[("Frames", 1)].checkState(0), Qt.CheckState.Unchecked)
        self.assertEqual(dlg._entry_items[("Frames", 2)].checkState(0), Qt.CheckState.Checked)
        self.assertTrue(dlg._group_items["Loads"].isExpanded())
        self.assertIn("will be kept", dlg.message_label.text())
        self.assertEqual(dlg.summary_label.text(), "1 item(s) to delete")

    def test_refresh_adds_new_groups_without_resetting_scroll_or_choices(self):
        dlg, review = self.dialog([entry("Frames", i) for i in range(60)])
        dlg.resize(380, 300)
        dlg._group_items["Frames"].setExpanded(True)
        self.app.processEvents()
        dlg.tree.verticalScrollBar().setValue(15)
        vertical = dlg.tree.verticalScrollBar().value()
        review.entries[0].checked = False
        review.pending = review.entries + [entry("Springs", 1)]
        dlg._refresh()
        self.assertIn("Springs", dlg._group_items)
        self.assertTrue(dlg._group_items["Frames"].isExpanded())
        self.assertEqual(dlg.tree.verticalScrollBar().value(), vertical)
        self.assertEqual(dlg._entry_items[("Frames", 0)].checkState(0), Qt.CheckState.Unchecked)
        self.assertGreater(dlg.tree.verticalScrollBar().maximum(), 0)
        self.assertTrue(dlg.rect().contains(dlg.btn_cancel.geometry().center()))

    def test_cancel_and_accept_never_build_commands_and_accept_checks_latest_state(self):
        dlg, review = self.dialog([entry("Frames", 1)])
        dlg.btn_cancel.click()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Rejected)
        self.assertFalse(dlg._refresh_timer.isActive())
        self.assertEqual(review.executions, 0)
        self.assertTrue(review.entries[0].checked)
        dlg.show()
        review.pending = []
        dlg.btn_delete.click()
        self.assertTrue(dlg.isVisible())
        self.assertFalse(dlg.btn_delete.isEnabled())
        review.pending = [entry("Loads", 1)]
        dlg._refresh()
        dlg.btn_delete.click()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(review.executions, 0)


if __name__ == "__main__":
    unittest.main()
