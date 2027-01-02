"""Tests for joint-load/ground-disp safety, DivideFrame units, CmdResetLabels, and duplicate property-name checks."""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication

from app.commands import CmdReplicate, CmdResetLabels
from app.dialogs.area_section_dialog import (
    AsolidSectionDialog,
    PlaneSectionDialog,
    ShellSectionDialog,
    TributarySlabSectionDialog,
)
from app.dialogs.cable_dialog import CableEditorDialog
from app.dialogs.define_link_dialog import LinkPropertyDataDialog
from app.dialogs.divide_frame_dialog import DivideFrameDialog
from app.dialogs.material_dialog import MaterialEditor
from app.dialogs.section_dialog import AddSectionDialog
from app.dialogs.tendon_dialog import TendonEditorDialog
from core.integrity_checks import is_duplicate_name, next_unique_name
from core.model import StructuralModel
from core.properties import (
    CableSection,
    Material,
    RectangularSection,
    ShellSection,
    TendonSection,
)
from core.units import LENGTH_SCALES, unit_registry


class TestPropertyNamesAndFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self._prev_unit = unit_registry.current_unit_label

    def tearDown(self):
        unit_registry.set_unit_system(self._prev_unit)

    def test_structural_model_has_single_dead_pattern(self):
        model = StructuralModel("Init Check")
        self.assertEqual(list(model.load_patterns.keys()), ["DEAD"])
        self.assertEqual(len(model.load_cases["DEAD"].loads), 1)

    def test_assign_joint_load_preserves_ground_displacement_and_replicate_works(self):
        model = StructuralModel("Load Isolation")
        n1 = model.add_node(0.0, 0.0, 0.0)
        model.assign_ground_displacement(n1.id, "DEAD", ux=0.01, uz=-0.02)
        model.assign_joint_load(n1.id, "DEAD", fz=-5000.0, mode="add")
        model.assign_joint_load(n1.id, "DEAD", fz=-2000.0, mode="add")

        gds = [l for l in model.loads if hasattr(l, "ux") and l.node_id == n1.id]
        nodals = [l for l in model.loads if hasattr(l, "fx") and not hasattr(l, "ux") and l.node_id == n1.id]
        self.assertEqual(len(gds), 1)
        self.assertAlmostEqual(gds[0].ux, 0.01)
        self.assertAlmostEqual(gds[0].uz, -0.02)
        self.assertEqual(len(nodals), 1)
        self.assertAlmostEqual(nodals[0].fz, -7000.0)

        # Replace and delete on NodalLoad must keep GroundDisplacement intact.
        model.assign_joint_load(n1.id, "DEAD", fx=100.0, mode="replace")
        gds = [l for l in model.loads if hasattr(l, "ux") and l.node_id == n1.id]
        nodals = [l for l in model.loads if hasattr(l, "fx") and not hasattr(l, "ux") and l.node_id == n1.id]
        self.assertEqual(len(gds), 1)
        self.assertEqual(len(nodals), 1)
        self.assertAlmostEqual(nodals[0].fx, 100.0)

        # Replicating a node carrying both GroundDisplacement and NodalLoad must succeed.
        n2 = model.add_node(4.0, 0.0, 0.0)
        mat = Material("S", 200e9, 0.3, 7850.0, "Steel")
        sec = RectangularSection("R", mat, 0.2, 0.2)
        model.add_material(mat)
        model.add_section(sec)
        el = model.add_element(n1, n2, sec)

        win_stub = SimpleNamespace(draw_both_canvases=lambda: None, model=model)
        cmd = CmdReplicate(model, win_stub, [n1.id], [el.id], [], 0.0, 3.0, 0.0, 1, False)
        cmd.redo()
        self.assertEqual(len(cmd.created_node_ids), 2)
        rep_n1 = cmd.created_node_ids[0]
        self.assertTrue(any(hasattr(l, "ux") and l.node_id == rep_n1 for l in model.loads))
        self.assertTrue(any(hasattr(l, "fx") and not hasattr(l, "ux") and l.node_id == rep_n1 for l in model.loads))

        model.assign_joint_load(n1.id, "DEAD", mode="delete")
        self.assertTrue(any(hasattr(l, "ux") and l.node_id == n1.id for l in model.loads))

    def test_divide_frame_dialog_units(self):
        unit_registry.set_unit_system("kN, mm, C")
        dlg = DivideFrameDialog()
        try:
            self.assertEqual(dlg.selected_unit(), "mm")
            self.assertFalse(dlg.combo_unit.isEnabled())

            # Relative distance stays unscaled
            dlg.rb_distance.setChecked(True)
            dlg.combo_distance_type.setCurrentText("Relative")
            dlg.spin_distance.setValue(0.25)
            self.assertFalse(dlg.combo_unit.isEnabled())
            mode, kw = dlg.get_divide_spec()
            self.assertEqual(mode, DivideFrameDialog.MODE_DISTANCE)
            self.assertAlmostEqual(kw["distance"], 0.25)
            self.assertTrue(kw["is_relative"])

            # Absolute distance scales from selected length unit to SI meters
            dlg.combo_distance_type.setCurrentText("Absolute")
            self.assertTrue(dlg.combo_unit.isEnabled())
            dlg.spin_distance.setValue(1500.0)
            _, kw = dlg.get_divide_spec()
            self.assertAlmostEqual(kw["distance"], 1.5)
            self.assertFalse(kw["is_relative"])

            # Coordinate plane scales from selected unit (including ft)
            dlg.combo_unit.setCurrentText("ft")
            dlg.rb_coord_plane.setChecked(True)
            self.assertTrue(dlg.combo_unit.isEnabled())
            dlg.spin_plane_coord.setValue(10.0)
            mode, kw = dlg.get_divide_spec()
            self.assertEqual(mode, DivideFrameDialog.MODE_COORD_PLANE)
            self.assertAlmostEqual(kw["coordinate"], 10.0 / LENGTH_SCALES["ft"], places=6)

            # sync_default_unit picks up active unit_registry length unit
            unit_registry.set_unit_system("kN, cm, C")
            dlg.sync_default_unit()
            self.assertEqual(dlg.selected_unit(), "cm")
        finally:
            dlg.close()

    def test_cmd_reset_labels_undo_redo(self):
        model = StructuralModel("Labels")
        mat = Material("M", 30e9, 0.2, 2400.0, "Concrete")
        sec = RectangularSection("S", mat, 0.3, 0.3)
        asec = ShellSection("A", mat, 0.2)
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(3.0, 0.0, 0.0)
        n3 = model.add_node(3.0, 3.0, 0.0)
        el = model.add_element(n1, n2, sec)
        ae = model.add_area_element([n1, n2, n3], asec)
        sl = model.add_slab([n1, n2, n3], 0.2, mat)

        self.assertFalse(CmdResetLabels(model).has_changes)

        n1.label = "CustomN"
        el.label = "CustomF"
        ae.label = "CustomA"
        sl.label = "CustomS"

        cmd = CmdResetLabels(model)
        self.assertTrue(cmd.has_changes)
        stack = QUndoStack()
        stack.push(cmd)

        self.assertEqual(n1.label, f"N{n1.id}")
        self.assertEqual(el.label, f"F{el.id}")
        self.assertEqual(ae.label, f"A{ae.id}")
        self.assertEqual(sl.label, f"S{sl.id}")

        stack.undo()
        self.assertEqual(n1.label, "CustomN")
        self.assertEqual(el.label, "CustomF")
        self.assertEqual(ae.label, "CustomA")
        self.assertEqual(sl.label, "CustomS")

        stack.redo()
        self.assertEqual(n1.label, f"N{n1.id}")
        self.assertEqual(el.label, f"F{el.id}")

    def test_name_helpers_with_gaps(self):
        existing = {"LINK2": {}}
        self.assertEqual(next_unique_name("LINK", existing), "LINK1")
        existing["LINK1"] = {}
        self.assertEqual(next_unique_name("LINK", existing), "LINK3")
        self.assertTrue(is_duplicate_name("LINK2", existing, original_name=None))
        self.assertTrue(is_duplicate_name("LINK2", existing, original_name="LINK1"))
        self.assertFalse(is_duplicate_name("LINK1", existing, original_name="LINK1"))

    def test_material_editor_unique_default_and_duplicate_block(self):
        model = StructuralModel("Mat Dup")
        mat1 = Material("Mat1", 30e9, 0.2, 2400.0, "Concrete")
        mat2 = Material("Mat2", 200e9, 0.3, 7850.0, "Steel")
        model.add_material(mat1)
        model.add_material(mat2)

        ed_new = MaterialEditor(model)
        try:
            self.assertEqual(ed_new.name_edit.text(), "Mat3")
            ed_new.name_edit.setText("Mat1")
            with patch("app.dialogs.material_dialog.QMessageBox.warning") as warn:
                ed_new._save_data()
                self.assertEqual(warn.call_count, 1)
                self.assertIsNone(ed_new.material_data)
        finally:
            ed_new.close()

        ed_edit = MaterialEditor(model, material=mat1)
        try:
            ed_edit.name_edit.setText("Mat2")
            with patch("app.dialogs.material_dialog.QMessageBox.warning") as warn:
                ed_edit._save_data()
                self.assertEqual(warn.call_count, 1)
                self.assertIsNone(ed_edit.material_data)

            # Keeping original name succeeds
            ed_edit.name_edit.setText("Mat1")
            ed_edit._save_data()
            self.assertIsNotNone(ed_edit.material_data)
            self.assertEqual(ed_edit.material_data.name, "Mat1")
        finally:
            ed_edit.close()

    def test_section_dialog_blocks_duplicate_without_overwrite(self):
        model = StructuralModel("Sec Dup")
        mat = Material("Mat1", 30e9, 0.2, 2400.0, "Concrete")
        model.add_material(mat)
        sec1 = RectangularSection("SEC1", mat, 0.3, 0.5)
        model.add_section(sec1)

        dlg = AddSectionDialog(model)
        try:
            self.assertEqual(dlg.name_edit.text(), "SEC2")
            dlg.name_edit.setText("SEC1")
            with patch("app.dialogs.section_dialog.QMessageBox.warning") as warn:
                dlg.save()
                self.assertEqual(warn.call_count, 1)
                self.assertIs(model.sections["SEC1"], sec1)
        finally:
            dlg.close()

    def test_area_section_dialogs_unique_defaults_and_rename_block(self):
        model = StructuralModel("Area Dup")
        mat = Material("Mat1", 30e9, 0.2, 2400.0, "Concrete")
        model.add_material(mat)
        s1 = ShellSection("ASEC1", mat, "Shell - Thin", 0.2, 0.2)
        s2 = ShellSection("SLAB1", mat, "Membrane", 0.15, 0.15)
        model.add_area_section(s1)
        model.add_area_section(s2)

        shell_new = ShellSectionDialog(model)
        slab_new = TributarySlabSectionDialog(model)
        plane_new = PlaneSectionDialog(model)
        asolid_new = AsolidSectionDialog(model)
        shell_edit = ShellSectionDialog(model, section=s1)
        try:
            self.assertEqual(shell_new.eName.text(), "ASEC2")
            self.assertEqual(slab_new.eName.text(), "SLAB2")
            self.assertEqual(plane_new.eName.text(), "PLANE1")
            self.assertEqual(asolid_new.eName.text(), "ASOLID1")

            # Editing ASEC1 and renaming to SLAB1 must warn and stop
            shell_edit.eName.setText("SLAB1")
            with patch("app.dialogs.area_section_dialog.QMessageBox.warning") as warn:
                shell_edit._on_ok()
                self.assertEqual(warn.call_count, 1)
                self.assertIs(model.area_sections["SLAB1"], s2)
        finally:
            for d in (shell_new, slab_new, plane_new, asolid_new, shell_edit):
                d.close()

    def test_link_cable_tendon_dialogs_unique_defaults_and_duplicate_block(self):
        model = StructuralModel("Other Props Dup")
        mat = Material("Mat1", 200e9, 0.3, 7850.0, "Steel")
        model.add_material(mat)
        model.cable_sections["CAB1"] = CableSection("CAB1", mat, area=0.001)
        model.tendon_sections["TEN1"] = TendonSection("TEN1", mat, area=0.001)
        existing_links = {"LINK1": {}, "LINK2": {}}

        link_dlg = LinkPropertyDataDialog(
            prop_name=next_unique_name("LINK", existing_links),
            existing_names=existing_links,
            original_name=None,
        )
        cab_dlg = CableEditorDialog(model)
        ten_dlg = TendonEditorDialog(model)
        try:
            self.assertEqual(link_dlg.in_name.text(), "LINK3")
            self.assertEqual(cab_dlg.name_edit.text(), "CAB2")
            self.assertEqual(ten_dlg.name_edit.text(), "TEN2")

            link_dlg.in_name.setText("LINK1")
            with patch("app.dialogs.define_link_dialog.QMessageBox.warning") as warn:
                link_dlg.accept_data()
                self.assertEqual(warn.call_count, 1)

            cab_dlg.name_edit.setText("CAB1")
            with patch("app.dialogs.cable_dialog.QMessageBox.warning") as warn:
                cab_dlg._save_data()
                self.assertEqual(warn.call_count, 1)

            ten_dlg.name_edit.setText("TEN1")
            with patch("app.dialogs.tendon_dialog.QMessageBox.warning") as warn:
                ten_dlg._save_data()
                self.assertEqual(warn.call_count, 1)
        finally:
            link_dlg.close()
            cab_dlg.close()
            ten_dlg.close()


if __name__ == "__main__":
    unittest.main()
