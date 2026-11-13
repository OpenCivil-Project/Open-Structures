"""OpenSees reference overlays must share the recorded fiber coordinate frame."""

import math
import os
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np

from app.dialogs.opensees_hinge_results_dialog import _build_geometry
from core.properties import CircularSection, RectangularSection, ReinforcementData


class OpenSeesReferenceGeometryTests(unittest.TestCase):
    def _geometry(self, section, points):
        section.reinforcement.long_bar_size = "long"
        section.reinforcement.tie_bar_size = "tie"
        model = types.SimpleNamespace(
            sections={section.name: section}, elements={},
            rebar_sizes=[{"id": "long", "diameter": .02}, {"id": "tie", "diameter": .01}],
        )
        # Actual converter mapping of raw section coordinates is y_os=-z, z_os=y;
        # the viewer keeps x=-y_os, y=z_os, hence the expected points below.
        fibers = [{"y": -x, "z": y, "area": math.pi * .02 ** 2 / 4,
                   "material_tag": 3} for x, y in points]
        return _build_geometry(model, {"section_name": section.name, "element_id": 1,
                                       "fibers": fibers})

    def test_elongated_column_unequal_bar_counts_align_without_mutating_model(self):
        section = RectangularSection("Unequal RC", None, .3, .6)
        reinforcement = ReinforcementData(clear_cover=.02, num_bars_2dir=3, num_bars_3dir=5)
        section.reinforcement = reinforcement
        # Three points on each raw z face and three interior points on each raw y face.
        expected = [(x, y) for y in (-.11, 0, .11) for x in (-.26, .26)]
        expected += [(x, y) for x in (-.13, 0, .13) for y in (-.11, .11)]
        geometry = self._geometry(section, expected)
        np.testing.assert_allclose(sorted((x, y) for x, y, _dia in geometry["rebars"]),
                                   sorted(expected), atol=1e-12)
        outline = np.asarray(geometry["outline"])
        np.testing.assert_allclose(outline.min(axis=0), [-.3, -.15])
        np.testing.assert_allclose(outline.max(axis=0), [.3, .15])
        tie = np.asarray(geometry["tie"])
        np.testing.assert_allclose(tie.min(axis=0), [-.275, -.125])
        np.testing.assert_allclose(tie.max(axis=0), [.275, .125])
        self.assertEqual(geometry["kind"], ["Rebar"] * len(expected))
        self.assertIsNone(geometry["warning"])
        self.assertIs(section.reinforcement, reinforcement)
        self.assertEqual((reinforcement.num_bars_2dir, reinforcement.num_bars_3dir), (3, 5))

    def test_twenty_one_bar_circle_aligns_and_has_correct_confinement_radius(self):
        section = CircularSection("Circular RC", None, .305)
        reinforcement = ReinforcementData(config="circular", clear_cover=.02, num_bars_circ=21)
        section.reinforcement = reinforcement
        radius = .305 / 2 - .02 - .01 - .02 / 2
        expected = [(radius * math.sin(2 * math.pi * i / 21),
                     radius * math.cos(2 * math.pi * i / 21)) for i in range(21)]
        geometry = self._geometry(section, expected)
        np.testing.assert_allclose(np.asarray(geometry["rebars"])[:, :2], expected, atol=1e-12)
        tie = np.asarray(geometry["tie"])
        self.assertGreaterEqual(len(tie), 32)
        np.testing.assert_allclose(np.linalg.norm(tie, axis=1), .305 / 2 - .02 - .01 / 2)
        self.assertEqual(geometry["kind"], ["Rebar"] * 21)
        self.assertIsNone(geometry["warning"])
        self.assertIs(section.reinforcement, reinforcement)
        self.assertEqual(reinforcement.num_bars_circ, 21)


if __name__ == "__main__":
    unittest.main()
