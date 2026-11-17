"""Reference form stays usable at small sizes; scrolling never edits inputs."""
import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QGroupBox

from app.dialogs.reference_curve_import_dialog import ReferenceCurveImportDialog
from core.reference_curve import make_reference_curve


class ReferenceDialogLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self):
        curve = make_reference_curve(
            "Reference", [-5., 0., 5.], [-40., 0., 40.], "mm", "kN",
            p_delta_label="P Ram rotation increases V", axial_load_N=180000.,
            Lmeas_m=.8, L_inflection_m=.8, L_top=200., L_bottom=0., arm_unit="mm",
            configuration="Cantilever with a fixed upper ram pin. " * 5)
        dlg = ReferenceCurveImportDialog(None, [], curve=curve)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.resize(640, 480)
        dlg.show()
        self.app.processEvents()
        return dlg

    def wheel(self, target, *, angle=-120, pixels=0):
        point = target.rect().center()
        event = QWheelEvent(QPointF(point), QPointF(target.mapToGlobal(point)),
                            QPoint(0, pixels), QPoint(0, angle),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        self.app.sendEvent(target, event)
        self.app.processEvents()

    def test_small_window_keeps_preview_and_buttons_visible_while_options_scroll(self):
        dlg = self.dialog()
        dlg.btn_transforms.setChecked(True)
        dlg.btn_appearance.setChecked(True)
        self.app.processEvents()
        scroll = dlg.scroll_area
        bar = scroll.verticalScrollBar()
        self.assertEqual(dlg.height(), 480)
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        button = dlg.button_box.button(QDialogButtonBox.StandardButton.Ok)
        before = button.mapTo(dlg, QPoint())
        self.wheel(scroll.viewport())
        self.assertGreater(bar.value(), 0)
        bar.setValue(bar.maximum())
        self.app.processEvents()
        self.assertEqual(button.mapTo(dlg, QPoint()), before)
        self.assertTrue(dlg.rect().contains(before))
        self.assertGreaterEqual(dlg.canvas.height(), 240)
        preview = dlg.canvas.mapTo(dlg, QPoint())
        self.assertGreaterEqual(preview.y(), 0)
        self.assertLessEqual(preview.y() + dlg.canvas.height(), dlg.height())
        self.assertFalse(scroll.widget().isAncestorOf(dlg.canvas))

    def test_wheel_over_units_columns_style_and_plot_scrolls_without_editing_curve(self):
        dlg = self.dialog()
        dlg.btn_transforms.setChecked(True)
        dlg.btn_appearance.setChecked(True)
        self.app.processEvents()
        dlg.chk_ram_to_fh.setChecked(True)
        expected = copy.deepcopy(dlg._build_curve())
        bar = dlg.scroll_area.verticalScrollBar()
        for target in (dlg.combo_xcol, dlg.combo_ycol, dlg.combo_xunit, dlg.combo_yunit,
                       dlg.combo_arm_unit, dlg.style.combo_style, dlg.style.spin_width,
                       dlg.style.spin_width.lineEdit()):
            with self.subTest(widget=type(target).__name__):
                bar.setValue(0)
                self.wheel(target)
                self.assertGreater(bar.value(), 0)
                self.assertEqual(dlg._build_curve(), expected)
        bar.setValue(0)
        self.wheel(dlg.combo_xunit, angle=0, pixels=-30)
        self.assertGreater(bar.value(), 0)
        self.assertEqual(dlg._build_curve(), expected)

    def test_main_form_hides_optional_settings_and_study_metadata(self):
        dlg = self.dialog()
        groups = dlg.scroll_area.widget().findChildren(QGroupBox)
        self.assertEqual([group.title() for group in groups],
                         ["Reference curve", "Columns and units"])
        self.assertTrue(dlg.transforms.isHidden())
        self.assertTrue(dlg.appearance.isHidden())
        self.assertFalse(dlg.record_state.isVisible())
        self.assertEqual(dlg.btn_record.text(), "Import PEER record...")
        self.assertEqual(dlg.btn_conversion.text(), "Force conversion...")
        parent = dlg.chk_ram_to_fh.parentWidget()
        self.assertIs(dlg.chk_feff_to_fh.parentWidget(), parent)
        self.assertIs(dlg.lbl_ram_reason.parentWidget(), parent)
        dlg.combo_arm_unit.setCurrentIndex(0)
        self.assertFalse(dlg.chk_ram_to_fh.isEnabled())
        self.assertIn("unit", dlg.lbl_ram_reason.text())
        self.assertEqual(dlg.combo_arm_unit.currentData(), "")

    def test_open_selector_popup_keeps_its_own_wheel_scrolling(self):
        dlg = self.dialog()
        combo = dlg.combo_xunit
        for index in range(40):
            combo.addItem(f"Extra unit {index}")
        combo.setMaxVisibleItems(5)
        combo.view().setFixedHeight(120)
        combo.showPopup()
        self.addCleanup(combo.hidePopup)
        self.app.processEvents()
        popup_bar = combo.view().verticalScrollBar()
        popup_bar.setValue(0)
        page_before = dlg.scroll_area.verticalScrollBar().value()
        selected = combo.currentIndex()
        self.assertGreater(popup_bar.maximum(), 0)
        self.wheel(combo.view().viewport())
        self.assertGreater(popup_bar.value(), 0)
        self.assertEqual(combo.currentIndex(), selected)
        self.assertEqual(dlg.scroll_area.verticalScrollBar().value(), page_before)


if __name__ == "__main__":
    unittest.main()
