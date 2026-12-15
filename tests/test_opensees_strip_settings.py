"""Opt-in strip settings, DOF guidance, and planned meshes in the desktop UI."""

import contextlib
import copy
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from app.dialogs.load_case_dialog import NonlinearParametersDialog
from app.dialogs.opensees_planned_mesh_dialog import OpenSeesPlannedMeshDialog
from core.model import LoadCase, StructuralModel, default_opensees_block, get_opensees_block
from core.opensees_port.os_fiber_mesh import WARNING_3D_STRIPS
from core.properties import Material, RectangularSection, NonlinearMaterialData, ReinforcementData


class StripSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, dofs=None, block=None):
        case = LoadCase("Cyclic", "Nonlinear Static")
        if block is not None:
            case.opensees = copy.deepcopy(block)
        model = SimpleNamespace(analysis_engine="opensees", active_dofs=dofs or [True] * 6,
                                materials={}, sections={}, nodes={}, elements={}, rebar_sizes=[])
        dialog = NonlinearParametersDialog(case, model=model)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog, case, model

    def test_missing_keys_preserve_grid_and_do_not_mutate_case_on_open(self):
        dialog, case, _ = self.dialog(block={"fiber_size_ratio": 21})
        self.assertEqual(case.opensees, {"fiber_size_ratio": 21})
        self.assertEqual(dialog.cmb_os_fiber_mesh.currentData(), "grid")
        self.assertEqual(dialog.cmb_os_strip_depth.currentData(), "local3")
        self.assertFalse(dialog.cmb_os_strip_depth.isEnabled())
        self.assertTrue(dialog.lbl_os_strip_warning.isHidden())
        self.assertIn("Circular, spiral, and octagonal", dialog.cmb_os_fiber_mesh.toolTip())

    def test_3d_strips_display_warning_and_store_selected_depth(self):
        dialog, case, _ = self.dialog()
        dialog.cmb_os_fiber_mesh.setCurrentIndex(1)
        dialog.cmb_os_strip_depth.setCurrentIndex(1)
        self.assertTrue(dialog.cmb_os_strip_depth.isEnabled())
        self.assertFalse(dialog.lbl_os_strip_warning.isHidden())
        self.assertEqual(dialog.lbl_os_strip_warning.text(), WARNING_3D_STRIPS)
        dialog.save_to_case()
        self.assertEqual(case.opensees["fiber_mesh_mode"], "uniaxial")
        self.assertEqual(case.opensees["strip_bending_depth"], "local2")

    def test_xz_and_yz_auto_select_per_member_and_keep_3d_preference(self):
        for plane, dofs in (("XZ", [True, False, True, False, True, False]),
                            ("YZ", [False, True, True, True, False, False])):
            with self.subTest(plane=plane):
                dialog, case, model = self.dialog(dofs, {"fiber_mesh_mode": "uniaxial", "strip_bending_depth": "local2"})
                self.assertFalse(dialog.cmb_os_strip_depth.isEnabled())
                self.assertIn(f"Automatic bending depth ({plane} plane)", dialog.lbl_os_strip_policy.text())
                self.assertTrue(dialog.lbl_os_strip_warning.isHidden())
                dialog.save_to_case()
                self.assertEqual(case.opensees["strip_bending_depth"], "local2")
                model.active_dofs = [True] * 6
                dialog._sync_opensees_mesh_controls()
                self.assertTrue(dialog.cmb_os_strip_depth.isEnabled())
                self.assertFalse(dialog.lbl_os_strip_warning.isHidden())

    def test_mixed_plane_grid_dofs_cannot_authorize_single_fiber_strips(self):
        dialog, _, _ = self.dialog([False, False, True, True, True, False], {"fiber_mesh_mode": "uniaxial"})
        self.assertTrue(dialog.cmb_os_strip_depth.isEnabled())
        self.assertFalse(dialog.lbl_os_strip_warning.isHidden())

    def test_default_and_opt_in_serialization_round_trip(self):
        model = StructuralModel("Strip settings")
        case = LoadCase("Cyclic", "Nonlinear Static")
        model.load_cases = {case.name: case}
        self.assertEqual(default_opensees_block()["fiber_mesh_mode"], "grid")
        self.assertEqual(default_opensees_block()["strip_bending_depth"], "local3")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.mf"
            for mode, depth in (("grid", "local3"), ("uniaxial", "local2")):
                case.opensees.update(fiber_mesh_mode=mode, strip_bending_depth=depth)
                with contextlib.redirect_stdout(io.StringIO()):
                    model.save_to_file(str(path))
                    loaded = StructuralModel("Loaded")
                    loaded.load_from_file(str(path))
                raw = json.loads(path.read_text(encoding="utf-8"))
                block = raw["load_cases"][0]["opensees"]
                self.assertEqual((block["fiber_mesh_mode"], block["strip_bending_depth"]), (mode, depth))
                restored = get_opensees_block(loaded.load_cases["Cyclic"])
                self.assertEqual((restored["fiber_mesh_mode"], restored["strip_bending_depth"]), (mode, depth))

    def test_planned_summary_uses_effective_axes_and_does_not_save_model(self):
        model = StructuralModel("Planar strip preview")
        model.analysis_engine = "opensees"
        model.active_dofs = [True, False, True, False, True, False]
        concrete = Material("Concrete", 30e9, .2, 0., "Concrete", fy=30e6,
                            nonlinear=NonlinearMaterialData(os_concrete_model="Concrete04"))
        steel = Material("Rebar", 200e9, .3, 0., "Rebar", fy=420e6, fu=550e6,
                         nonlinear=NonlinearMaterialData(hysteresis_type="Kinematic", os_steel_model="Steel02"))
        model.materials = {mat.name: mat for mat in (concrete, steel)}
        sec = RectangularSection("Column", concrete, .3, .4)
        sec.reinforcement = ReinforcementData(long_bar_material="Rebar", tie_bar_material="Rebar", clear_cover=.03,
            num_bars_3dir=3, num_bars_2dir=3, long_bar_size="D16", tie_bar_size="D8", tie_spacing=.1,
            num_ties_3dir=2, num_ties_2dir=2)
        model.sections = {sec.name: sec}
        model.rebar_sizes = [{"id": "D16", "diameter": .016, "area": .00020106192982974677},
                             {"id": "D8", "diameter": .008, "area": .00005026548245743669}]
        model.add_node(0., 0., 0.)
        model.add_node(0., 0., 3.)
        model.elements = {5: SimpleNamespace(id=5, node_i=model.nodes[1], node_j=model.nodes[2],
            section=sec, beta_angle=0., joint_offset_i=[0., 0., .05], joint_offset_j=[0., 0., -.03])}
        for kind in ("Nonlinear Static", "Time History"):
            with self.subTest(case_type=kind):
                case = LoadCase("Cyclic", kind)
                case.opensees.update(fiber_mesh_mode="uniaxial")
                before = copy.deepcopy(case.opensees)
                dialog = NonlinearParametersDialog(case, model=model)
                self.addCleanup(dialog.deleteLater)
                self.addCleanup(dialog.close)
                opened = []
                with patch.object(model, "save_to_file", side_effect=AssertionError("Preview saved the model")), \
                     patch.object(OpenSeesPlannedMeshDialog, "exec", lambda mesh: opened.append(mesh)):
                    text = dialog._planned_opensees_mesh_text()
                    dialog.btn_os_mesh_summary.click()
                mesh, = opened
                self.addCleanup(mesh.close)
                self.assertEqual(mesh.section["fiber_mesh"]["fiber_count"], 51)
                self.assertNotIn("Frame 5", text)
                self.assertIn("Column (1 member)", text)
                self.assertIn("43 concrete fibers (217 in default grid), 51 total", text)
                self.assertIn("OpenSees ny x nz", text)
                self.assertIn("Bending depth: local3", text)
                self.assertEqual(case.opensees, before)


if __name__ == "__main__":
    unittest.main()
