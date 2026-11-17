"""Shared tie drawings must match confinement geometry and survive recording."""
import copy
import json
import math
from pathlib import Path
import tempfile
import types
import unittest

import numpy as np

from core.opensees_port.os_confinement import calculate_confinement
from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder, build_mander_for_section
from core.properties import ReinforcementData
from core.reinforcement_geometry import section_tie_geometry
from test_opensees_python_export import cyclic_column_model


class SharedTieGeometryTests(unittest.TestCase):
    def setUp(self):
        self.data = cyclic_column_model()
        self.source = self.data["sections"][0]
        self.source.update(b=.5, h=.7)
        self.source["reinforcement"].update(num_bars_2dir=5, num_bars_3dir=4,
                                              num_ties_2dir=3, num_ties_3dir=4)
        self.builder = NonlinearSectionBuilder(self.data)

    def test_ro_drawing_matches_both_independent_calculators_exactly(self):
        self.source["reinforcement"]["tie_layout"] = "rect_octagonal"
        reinforcement = ReinforcementData.from_dict(self.source["reinforcement"])
        geometry = build_mander_for_section(self.source, reinforcement, self.builder.dia,
                                           self.data["materials"][1], None, [], "SaatciogluRazvi")
        drawing = section_tie_geometry(self.source, reinforcement, self.builder.dia)
        for model in ("ModifiedKentPark", "SaatciogluRazvi"):
            confinement = calculate_confinement(model, 30e6, geometry, self.builder.area, self.builder.dia)
            for calculated, drawn in zip(confinement["tie_paths"], drawing["paths"]):
                np.testing.assert_allclose(np.asarray(calculated) -
                                           [geometry.x_leg_spacing / 2, geometry.y_leg_spacing / 2],
                                           drawn[:-1], atol=0, rtol=0)
            self.assertEqual(drawing["segments"], [])

    def test_three_bar_ro_collapses_to_closed_diamond(self):
        self.source["reinforcement"].update(tie_layout="rect_octagonal", num_bars_2dir=3, num_bars_3dir=3)
        drawing = section_tie_geometry(self.source, self.source["reinforcement"], self.builder.dia)
        self.assertEqual(len(drawing["paths"][1]), 5)
        self.assertEqual(len({tuple(p) for p in drawing["paths"][1][:-1]}), 4)

    def test_ambiguous_cross_ties_are_reported_and_explicit_stations_resolve_them(self):
        self.source["reinforcement"].update(num_ties_2dir=4)
        drawing = section_tie_geometry(self.source, self.source["reinforcement"], self.builder.dia)
        self.assertEqual(len(drawing["segments"]), 2)  # Vertical faces are defined (4 bars / 4 legs).
        self.assertIn("undefined", drawing["note"])
        self.source["reinforcement"]["tie_supported_y"] = [0, 1, 3, 4]
        resolved = section_tie_geometry(self.source, self.source["reinforcement"], self.builder.dia)
        self.assertEqual(len(resolved["segments"]), 4)
        self.assertNotIn("undefined", resolved["note"])
        self.assertIn("anchorage", resolved["note"])

    def test_missing_and_malformed_ri_never_invent_overlap_or_raise(self):
        self.source["reinforcement"]["tie_layout"] = "rect_interlocking"
        for paths in ([], [[]], [[None, [0, 0], [1, 1]]], [[[0, 0], [.1, 0], [9, 9]]],
                      [[[0, 0], [.4, .5], [0, .5], [.4, 0]]],
                      [[[0, 0], [.4, .5], [0, .5], [.4, .1]]],
                      [[[False, 0], [.1, 0], [0, .1]]],
                      [[[0, 0], [.1, 0], [.2, 0]]]):
            with self.subTest(paths=paths):
                self.source["reinforcement"]["tie_paths"] = paths
                drawing = section_tie_geometry(self.source, self.source["reinforcement"], self.builder.dia)
                self.assertLessEqual(len(drawing["paths"]), 1)
                self.assertEqual(drawing["segments"], [])
                self.assertTrue(drawing["note"])
                json.dumps(drawing, allow_nan=False)


class ReinforcementSnapshotTests(unittest.TestCase):
    def recorder(self, builder=None):
        class Locations:
            def eleResponse(self, tag, response):
                return [0.0, 1.0] if response == "integrationPoints" else [.2, .2]
        converter = types.SimpleNamespace(nl_elements=[11],
                                          split_info={1: {"ele_tags": [11]}},
                                          elements={1: {"sec_name": "Rectangle"}})
        if builder is not None:
            converter._nl_builder = builder
        return OpenSeesHingeRecorder(converter, Locations())

    def test_recorded_snapshot_uses_plan_bars_catalogue_diameter_and_is_independent(self):
        data = cyclic_column_model()
        source = data["sections"][0]
        source["reinforcement"].update(tie_layout="rect_octagonal", num_bars_2dir=4, num_bars_3dir=5)
        # A nominal catalogue diameter need not be area-equivalent.
        data["rebar_sizes"][0]["area"] *= .97
        builder = NonlinearSectionBuilder(data)
        plan = builder.plan_section("Rectangle")
        recorder = self.recorder(builder)
        snapshot = recorder.sections["1:11:1"]["reinforcement_geometry"]
        self.assertIs(snapshot, recorder.sections["1:11:2"]["reinforcement_geometry"])
        np.testing.assert_allclose([bar[:2] for bar in snapshot["rebars"]],
                                   [bar[:2] for bar in plan.bars], atol=0, rtol=0)
        self.assertEqual({bar[2] for bar in snapshot["rebars"]}, {.016})
        self.assertEqual(len(snapshot["ties"]["paths"]), 2)
        self.assertEqual(snapshot["confinement_model"], "Mander")
        self.assertEqual(snapshot["concrete_model"], "Concrete04")
        before = json.dumps(snapshot, allow_nan=False)
        source["b"] = 9
        source["reinforcement"]["tie_layout"] = "rect"
        plan.bars[0] = (9, 9, 9)
        self.assertEqual(json.dumps(snapshot, allow_nan=False), before)
        self.assertEqual(recorder.warnings, [])

    def test_legacy_converter_and_missing_plan_preserve_recording_targets(self):
        legacy = self.recorder()
        self.assertEqual(len(legacy._targets), 2)
        self.assertNotIn("reinforcement_geometry", legacy.sections["1:11:1"])
        builder = NonlinearSectionBuilder(cyclic_column_model())
        unbuilt = self.recorder(builder)
        self.assertEqual(len(unbuilt._targets), 2)
        self.assertNotIn("reinforcement_geometry", unbuilt.sections["1:11:1"])

    def test_equal_area_beam_bars_keep_their_own_nominal_diameters(self):
        data = cyclic_column_model()
        data["rebar_sizes"].append({"id": "bottom", "area": data["rebar_sizes"][0]["area"],
                                    "diameter": .018})
        data["sections"][0]["reinforcement"].update(
            design_type="beam", cover_top=.04, cover_bottom=.04, cover_side=.03,
            top_bar_count=2, top_bar_size="D16", bottom_bar_count=3, bottom_bar_size="bottom")
        builder = NonlinearSectionBuilder(data)
        builder.plan_section("Rectangle")
        snapshot = self.recorder(builder).sections["1:11:1"]["reinforcement_geometry"]
        self.assertEqual([bar[2] for bar in snapshot["rebars"]], [.016, .016, .018, .018, .018])
        self.assertEqual(snapshot["ties"]["paths"], [])

    def test_actual_axial_solver_writes_snapshot_separately_from_response_history(self):
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        data = cyclic_column_model()
        source = data["sections"][0]
        source["reinforcement"].update(tie_layout="rect_octagonal", num_bars_2dir=4, num_bars_3dir=5)
        before = copy.deepcopy(data)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "axial_results.json"
            run_opensees_nonlinear_static(data, str(path), "Axial")
            result = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data, before)
        self.assertEqual(result["status"], "SUCCESS")
        sections = result["info"]["opensees_hinge_sections"]
        self.assertTrue(sections)
        for meta in sections.values():
            snapshot = meta["reinforcement_geometry"]
            self.assertEqual(len(snapshot["ties"]["paths"]), 2)
            self.assertEqual(len(snapshot["rebars"]), 14)
            # Snapshot's section-local centres reproduce the actual steel fibers.
            points = {(round(-z, 10), round(y, 10)) for y, z, dia in snapshot["rebars"]}
            recorded = {(round(fiber["y"], 10), round(fiber["z"], 10))
                        for fiber in meta["fibers"] if math.isclose(fiber["area"], math.pi * .016**2 / 4)}
            self.assertEqual(points, recorded)
        for state in result.get("saved_states", []):
            for response in state.get("hinge_states", {}).values():
                self.assertNotIn("reinforcement_geometry", response)


if __name__ == "__main__":
    unittest.main()
