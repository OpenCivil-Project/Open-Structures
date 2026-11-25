"""RO steel must follow the converted section's actual horizontal/vertical bars.

All checks plan materials and fibers in memory; no OpenSees analysis is run.
"""
from __future__ import annotations

import copy
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import mander_model as mm
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from core.properties import ManderConfinementData, NonlinearMaterialData, ReinforcementData
from core.reinforcement_geometry import rectangular_octagonal_paths


AREAS = {"T": .0001, "L": .0003}
DIAMETERS = {"T": .01, "L": .02}
FYH = 400e6
PITCH = .1


def column(bc=.4, hc=.6, horizontal=5, vertical=4, calculator="Mander"):
    cover = .03
    b, h = bc + 2 * cover + DIAMETERS["T"], hc + 2 * cover + DIAMETERS["T"]
    concrete = NonlinearMaterialData(os_concrete_model="Concrete01",
                                    os_confinement_model=calculator).to_dict()
    rebar = NonlinearMaterialData(hysteresis_type="Kinematic", os_steel_model="Steel02").to_dict()
    return {
        "materials": [
            {"name": "Concrete", "type": "concrete", "E": 30e9, "G": 12.5e9,
             "nu": .2, "fy": 30e6, "fu": 0., "nonlinear": concrete},
            {"name": "Rebar", "type": "rebar", "E": 200e9, "nu": .3,
             "fy": FYH, "fu": 550e6, "nonlinear": rebar},
        ],
        "sections": [{
            "name": "RO", "type": "rectangular", "mat_name": "Concrete", "b": b, "h": h,
            "properties": {"A": b * h, "J": .001, "As2": b * h, "As3": b * h},
            "reinforcement": ReinforcementData(
                long_bar_material="Rebar", tie_bar_material="Rebar", clear_cover=cover,
                num_bars_2dir=horizontal, num_bars_3dir=vertical,
                long_bar_size="L", tie_bar_size="T", tie_spacing=PITCH,
                num_ties_2dir=4, num_ties_3dir=4, tie_layout="rect_octagonal",
            ).to_dict(),
        }],
        "rebar_sizes": [{"id": key, "area": AREAS[key], "diameter": DIAMETERS[key]}
                        for key in AREAS],
    }


def converted(data):
    before = copy.deepcopy(data)
    builder = NonlinearSectionBuilder(data, ops=None)
    plan = builder.plan_section("RO")
    if builder.warnings:
        raise AssertionError(builder.warnings)
    if data != before:
        raise AssertionError("Section planning changed the input model")
    return plan, plan.concrete["core"]["params"]["confinement"]


def steel_ratios(result):
    if "ke" in result:
        # Isolate geometric steel ratios; each calculator retains its own mechanics.
        return result["fl_x"] / (result["ke"] * FYH), result["fl_y"] / (result["ke"] * FYH), result["rho_s"]
    return result["rho_x"], result["rho_y"], result["rho_s"]


def polygon_ratios(paths, bc, hc):
    """Independent line integration: directional steel and total physical length."""
    lx = ly = perimeter = 0.
    for path in paths:
        for a, b in zip(path, path[1:] + path[:1]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy)
            lx += dx * dx / length
            ly += dy * dy / length
            perimeter += length
    factor = AREAS["T"] / (bc * hc * PITCH)
    return lx * factor, ly * factor, perimeter * factor


class ROOrientationTests(unittest.TestCase):
    def assert_ratios(self, actual, expected):
        for left, right in zip(actual, expected):
            self.assertAlmostEqual(left, right, places=14)

    def test_asymmetric_converted_core_matches_independent_hoop_integration(self):
        # Five bars across the .4 m face and four up the .6 m face.
        # Hand-specified octagon touches the second/penultimate face stations.
        paths = [
            [[0., 0.], [.4, 0.], [.4, .6], [0., .6]],
            [[.1, 0.], [.3, 0.], [.4, .2], [.4, .4],
             [.3, .6], [.1, .6], [0., .4], [0., .2]],
        ]
        expected = polygon_ratios(paths, .4, .6)
        drawing = rectangular_octagonal_paths(.4, .6, 5, 4)
        self.assert_ratios(polygon_ratios(drawing, .4, .6), expected)
        for calculator in ("Mander", "ModifiedKentPark", "SaatciogluRazvi"):
            with self.subTest(calculator=calculator):
                plan, result = converted(column(calculator=calculator))
                top = max(z for y, z, area in plan.bars)
                right = max(y for y, z, area in plan.bars)
                self.assertEqual(sum(math.isclose(z, top) for y, z, area in plan.bars), 5)
                self.assertEqual(sum(math.isclose(y, right) for y, z, area in plan.bars), 4)
                self.assert_ratios(steel_ratios(result), expected)

    def test_rotated_section_transposes_core_ratios_and_preserves_strength(self):
        _, original = converted(column())
        _, rotated = converted(column(bc=.6, hc=.4, horizontal=4, vertical=5))
        rx, ry, total = steel_ratios(original)
        self.assert_ratios(steel_ratios(rotated), (ry, rx, total))
        for key in ("ke", "fcc_ratio", "fl", "rho_s"):
            self.assertAlmostEqual(original[key], rotated[key], places=12)
        self.assertAlmostEqual(original["fl_x"], rotated["fl_y"], places=8)
        self.assertAlmostEqual(original["fl_y"], rotated["fl_x"], places=8)

    def test_symmetric_face_counts_preserve_existing_mander_result(self):
        for bc, hc, bars in ((.462, .462, 4), (.4, .6, 4), (.4, .6, 3)):
            with self.subTest(bc=bc, hc=hc, bars=bars):
                _, result = converted(column(bc, hc, bars, bars))
                geometry = ManderConfinementData(
                    mander_type="Confined_Rect", x_leg_spacing=bc, y_leg_spacing=hc,
                    num_x_legs=4, num_y_legs=4, num_long_x=bars, num_long_y=bars,
                    bar_size="T", long_bar_size_rect="L", tie_spacing=PITCH,
                    confinement_fyh=FYH, tie_layout="rect_octagonal",
                )
                native = mm.solve_confinement(geometry, 30e6, AREAS)
                self.assertEqual(native, mm.solve_confinement(geometry, 30e6, AREAS, effective_legs=True))
                for key in native:
                    self.assertAlmostEqual(result[key], native[key], places=8)

    def test_native_asymmetric_method_and_opensees_effectiveness_are_preserved(self):
        geometry = ManderConfinementData(
            mander_type="Confined_Rect", x_leg_spacing=.4, y_leg_spacing=.6,
            num_x_legs=3, num_y_legs=4, num_long_x=4, num_long_y=5,
            bar_size="T", long_bar_size_rect="L", tie_spacing=PITCH,
            confinement_fyh=FYH, tie_layout="rect_octagonal",
        )
        # Frozen result from the unchanged native layout/count convention.
        expected = {"fcc_ratio": 1.3541594286432852, "fl": 1810191.1539074127,
                    "fl_x": 1401996.548609887, "fl_y": 2218385.7592049385,
                    "ke": .591978503160734, "rho_s": .015289331827442304}
        self.assertEqual(mm.solve_confinement(geometry, 30e6, AREAS), expected)
        self.assertEqual(mm.solve_confinement(geometry, 30e6, AREAS, effective_legs=False), expected)
        corrected = mm.solve_confinement(geometry, 30e6, AREAS, effective_legs=True)
        self.assertEqual(corrected["ke"], expected["ke"])
        geometry.tie_layout = "rect"
        self.assertEqual(mm.solve_confinement(geometry, 30e6, AREAS, effective_legs=True)["ke"], expected["ke"])


if __name__ == "__main__":
    unittest.main()
