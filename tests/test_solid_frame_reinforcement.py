"""Editable frame section -> real Tet10 embedded steel verification."""

import contextlib
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np
from numpy.testing import assert_allclose

from core.model import StructuralModel
from core.properties import Material, NonlinearMaterialData, RectangularSection, ReinforcementData
from core.solver.solid_elements.frame_reinforcement import (
    continuum_material_definition, frame_reinforcement_definitions,
)
from core.solver.solid_elements.materials import ConcreteDamage3D, material_from_dict
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.solid_main_engine import run_mesh_only
from core.units import unit_registry


_APPLICATION = None


def editable_beam():
    """Actual ordinary desktop objects; no native solid input definitions."""
    model = StructuralModel("Editable reinforced beam")
    concrete = Material("C30", 30e9, .2, 0., "Concrete", fy=30e6,
                        nonlinear=NonlinearMaterialData())
    steel = Material("R400", 200e9, .3, 0., "Rebar", fy=400e6, fu=600e6,
                     nonlinear=NonlinearMaterialData(hysteresis_type="Kinematic"))
    model.add_material(concrete)
    model.add_material(steel)
    model.rebar_sizes = [{"id": "long", "diameter": .016, "area": 2e-4},
                        {"id": "tie", "diameter": .008, "area": 5e-5}]
    section = RectangularSection("RC", concrete, .2, .3)
    section.reinforcement = ReinforcementData(
        design_type="beam", config="rectangular", long_bar_material="R400",
        tie_bar_material="R400", cover_top=.04, cover_bottom=.05, cover_side=.035,
        top_bar_size="long", top_bar_count=2, bottom_bar_size="long", bottom_bar_count=2,
        tie_bar_size="tie", tie_spacing=.1,
    )
    model.add_section(section)
    first = model.add_node(0., 0., 0.)
    second = model.add_node(.4, 0., 0.)
    model.add_element(first, second, section)
    model.load_patterns["DEAD"].self_weight_multiplier = 0.
    return model


class FrameSectionReinforcementTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/"editable.mf"
        previous = unit_registry.current_unit_label
        unit_registry.set_unit_system("N, m, C")
        self.addCleanup(unit_registry.set_unit_system, previous)

    def save(self, model):
        with contextlib.redirect_stdout(io.StringIO()):
            model.save_to_file(str(self.path))
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_real_editable_model_load_save_reuses_counts_materials_and_catalogue_area(self):
        raw = self.save(editable_beam())
        before = frame_reinforcement_definitions(raw)
        self.assertEqual(len(before), 4)
        assert_allclose([b["start"] for b in before],
                        [[0., -.065, .11], [0., .065, .11],
                         [0., -.065, -.10], [0., .065, -.10]], atol=1e-15)
        self.assertEqual([b["area"] for b in before], [2e-4]*4)
        self.assertEqual(before[0]["material"], {"model": "steel", "E": 200e9, "fy": 400e6, "H": 0.})
        self.assertNotIn("solid_reinforcement", raw)
        self.assertNotIn("solid_elements", raw)
        reopened = StructuralModel()
        with contextlib.redirect_stdout(io.StringIO()):
            reopened.load_from_file(str(self.path))
        # This is the same editable Section/ReinforcementData/Material state
        # the existing GUI edits, subsequently saved through the real serializer.
        reopened.sections["RC"].reinforcement.bottom_bar_count = 3
        reopened.materials["R400"].E = 190e9
        reopened.materials["R400"].fy = 450e6
        reopened.rebar_sizes[0]["area"] = 2.1e-4
        edited = self.save(reopened)
        bars = frame_reinforcement_definitions(edited)
        self.assertEqual(len(bars), 5)
        assert_allclose([b["start"][1] for b in bars[2:]], [-.065, 0., .065], atol=1e-15)
        self.assertEqual([b["area"] for b in bars], [2.1e-4]*5)
        self.assertEqual(bars[0]["material"]["E"], 190e9)
        self.assertEqual(bars[0]["material"]["fy"], 450e6)

    def test_beta_joint_offsets_cardinal_and_full_solid_span(self):
        model = editable_beam()
        member = model.elements[1]
        member.beta_angle = 90.
        member.joint_offset_i = np.array([.02, .03, -.04])
        member.joint_offset_j = np.array([.02, .03, -.04])
        member.cardinal_point = 1
        member.end_offset_i, member.end_offset_j = .05, .06
        bars = frame_reinforcement_definitions(self.save(model))
        # For +X at beta=90: local width vector +Z, height vector -Y.
        assert_allclose(bars[0]["start"], [.02, .03-(.11+.15), -.04+(-.065+.1)], atol=1e-15)
        assert_allclose(np.array(bars[0]["end"])-bars[0]["start"], [.4, 0., 0.], atol=1e-15)

    def test_column_uses_existing_shared_preview_positions_without_area_invention(self):
        model = editable_beam()
        model.sections["RC"].reinforcement = ReinforcementData(
            design_type="column", config="rectangular", clear_cover=.02,
            num_bars_3dir=3, num_bars_2dir=2, long_bar_size="long", tie_bar_size="tie",
            long_bar_material="R400", tie_bar_material="R400",
        )
        bars = frame_reinforcement_definitions(self.save(model))
        self.assertEqual(len(bars), 6)
        expected = [[0., -.064, .114], [0., -.064, -.114],
                    [0., 0., .114], [0., 0., -.114],
                    [0., .064, .114], [0., .064, -.114]]
        assert_allclose([b["start"] for b in bars], expected, atol=1e-15)
        self.assertAlmostEqual(sum(b["area"] for b in bars), .0012, places=15)

    def test_invalid_saved_geometry_and_material_data_fail_explicitly(self):
        raw = self.save(editable_beam())
        changes = [lambda d: d.update(rebar_sizes=[]),
                   lambda d: d["sections"][0]["reinforcement"].update(cover_top=0.),
                   lambda d: d["sections"][0]["reinforcement"].update(top_bar_count=1.5),
                   lambda d: d["sections"][0]["reinforcement"].update(top_bar_count=0, bottom_bar_count=0),
                   lambda d: d["materials"][1].update(fy=0.),
                   lambda d: d["elements"][0].update(n2_id=d["elements"][0]["n1_id"]),
                   lambda d: d["sections"][0].update(type="trapezoidal"),
                   lambda d: d["sections"][0]["reinforcement"].update(top_bar_count=30)]
        for change in changes:
            with self.subTest(change=changes.index(change)):
                modified = deepcopy(raw)
                change(modified)
                with self.assertRaises(ValueError):
                    frame_reinforcement_definitions(modified)

    def test_continuum_conversion_requires_explicit_fracture_parameters_and_respects_edits(self):
        saved = self.save(editable_beam())["materials"][0]
        with self.assertRaisesRegex(ValueError, "explicit ft, Gf, Gc"):
            continuum_material_definition(saved, model="concrete_damage")
        definition = continuum_material_definition(saved, model="concrete_damage",
            parameters={"ft": 3e6, "Gf": 100., "Gc": 15000., "E": 1., "nu": .49})
        material = material_from_dict(definition)
        self.assertIsInstance(material, ConcreteDamage3D)
        self.assertEqual((material.E, material.nu, material.fc), (30e9, .2, 30e6))
        saved["E"], saved["nu"], saved["fy"] = 25e9, .15, 25e6
        edited = material_from_dict(continuum_material_definition(saved, model="concrete_damage",
            parameters={"ft": 3e6, "Gf": 100., "Gc": 15000.}))
        self.assertEqual((edited.E, edited.nu, edited.fc), (25e9, .15, 25e6))

    def test_actual_gmsh_conversion_complete_bar_coverage_and_independent_strain_work(self):
        model = editable_beam()
        model.elements[1].beta_angle = 23.
        model.elements[1].cardinal_point = 3
        model.elements[1].joint_offset_i = np.array([.01, .02, .03])
        model.elements[1].joint_offset_j = np.array([.01, .02, .03])
        self.save(model)
        with contextlib.redirect_stdout(io.StringIO()):
            success, dm = run_mesh_only(str(self.path), "DEAD", mesh_size=.22)
        self.assertTrue(success)
        self.assertGreater(len(dm.elements), 0)
        self.assertTrue(all(len(e["node_indices"]) == 10 for e in dm.elements))
        bars = frame_reinforcement_definitions(dm)
        solver = NonlinearSolidSolver(dm, reinforcement=bars)
        self.assertGreater(len(solver.bars), len(bars))
        # Affine perfect-bond patch after actual meshing: exact strain and
        # plastic stress are independent of host interpolation/mesh topology.
        axial_strain = .0025
        displacement = np.zeros(dm.total_dofs)
        for node in dm.nodes:
            displacement[3*node["idx"]] = axial_strain*node["coords"][0]
        lengths = {b["id"]: 0. for b in bars}
        work = 0.
        for host_index, segment in solver.bars:
            response = segment.evaluate(displacement[solver.dofs[host_index]])
            lengths[segment.bar_id] += segment.length
            assert_allclose([p["strain"] for p in response.integration_points], axial_strain,
                            rtol=0, atol=3e-15)
            assert_allclose([p["stress"] for p in response.integration_points], 400e6,
                            rtol=1e-13, atol=1e-5)
            work += float(response.internal_force @ displacement[solver.dofs[host_index]])
        assert_allclose(list(lengths.values()), [.4]*4, rtol=0, atol=2e-14)
        self.assertAlmostEqual(work/(4*2e-4*.4*400e6*axial_strain), 1., places=12)

    def test_existing_reinforcement_dialog_edit_roundtrip_controls_embedded_bar_geometry(self):
        global _APPLICATION
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from app.dialogs.reinforcement_dialog import ReinforcementDialog
        _APPLICATION = QApplication.instance() or QApplication([])
        model = editable_beam()
        section = model.sections["RC"]
        dialog = ReinforcementDialog(model, "rectangular", section.reinforcement)
        dialog.beam_bot_count.setText("3")
        dialog.beam_cover_bot.setText("0.06")
        dialog._save()
        self.assertEqual(dialog.result(), dialog.DialogCode.Accepted)
        section.reinforcement = dialog.result_data
        bars = frame_reinforcement_definitions(self.save(model))
        self.assertEqual(len(bars), 5)
        assert_allclose([b["start"] for b in bars[2:]],
                        [[0., -.065, -.09], [0., 0., -.09], [0., .065, -.09]], atol=1e-15)
        dialog.deleteLater()
        _APPLICATION.processEvents()


if __name__ == "__main__":
    unittest.main()
