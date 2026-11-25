"""Planned mesh geometry must agree with live OpenSees without running a solve."""

import copy
import math
import unittest

import numpy as np

from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from tests.test_opensees_uniaxial import SPACE, XZ, YZ, VERTICAL_AXES, gill_no3_model


def shape_model(shape, dofs=SPACE):
    data = gill_no3_model(dofs)
    if shape != "rectangular":
        section = data["sections"][0]
        section.update(type=shape, d=.55)
        section["reinforcement"].update(config="circular", confinement_type="spiral",
                                        num_bars_circ=12, tie_layout="rect")
    return data


def polygon_area(polygon):
    xy = np.asarray(polygon, dtype=float)
    return abs(float(np.dot(xy[:, 0], np.roll(xy[:, 1], -1))
                     - np.dot(xy[:, 1], np.roll(xy[:, 0], -1)))) / 2


class PlannedMeshGeometryTests(unittest.TestCase):
    def test_preview_is_pure_and_preserves_area_and_region_partition(self):
        for shape in ("rectangular", "circular", "octagonal"):
            for mode in ("grid", "uniaxial"):
                with self.subTest(shape=shape, mode=mode):
                    data = shape_model(shape, XZ)
                    before = copy.deepcopy(data)
                    builder = NonlinearSectionBuilder(data, ops=None, fiber_mesh_mode=mode)
                    preview = builder.preview_section("Gill", local_axes=VERTICAL_AXES)
                    self.assertEqual(data, before)
                    self.assertEqual(builder._built, {})
                    self.assertEqual(builder._mat_cache, {})
                    self.assertEqual(builder._next_sec, 1)
                    self.assertEqual(len(preview["fibers"]), preview["fiber_mesh"]["fiber_count"])
                    concrete = [fiber for fiber in preview["fibers"] if fiber["kind"] != "Rebar"]
                    expected_area = (.55**2 if shape == "rectangular" else
                                     math.pi * (.55/2)**2 if shape == "circular" else
                                     2 * (math.sqrt(2)-1) * .55**2)
                    self.assertAlmostEqual(sum(f["area"] for f in concrete), expected_area, places=13)
                    for fiber in concrete:
                        polygon_measure = polygon_area(fiber["polygon"])
                        if shape == "octagonal" and math.hypot(fiber["y"], fiber["z"]) > .275:
                            # Existing cap arcs are only tessellated for display;
                            # their solver area/centroid are analytically exact.
                            # Near the tangent a cap has vanishing physical area;
                            # bound absolute tessellation error by gross scale.
                            self.assertAlmostEqual(polygon_measure, fiber["area"], delta=.55**2 * 2e-6)
                        else:
                            self.assertAlmostEqual(polygon_measure / fiber["area"], 1.,
                                                   delta=2e-4 if shape != "rectangular" else 1e-12)
                        self.assertIn(fiber["role"], ("core", "cover"))
                    self.assertEqual(len(preview["reinforcement_geometry"]["rebars"]), 12)

    def test_live_solver_centroids_areas_and_order_match_planned_mesh(self):
        import openseespy.opensees as ops
        from core.opensees_port.OS_OP import OpenCivilToOpenSees
        cases = [("rectangular", dofs, mode, beta)
                 for dofs in (SPACE, XZ, YZ) for mode in ("grid", "uniaxial") for beta in (0., 90.)]
        cases += [(shape, SPACE, mode, 0.)
                  for shape in ("circular", "octagonal") for mode in ("grid", "uniaxial")]
        for shape, dofs, mode, beta in cases:
            with self.subTest(shape=shape, dofs=dofs, mode=mode, beta=beta):
                data = shape_model(shape, dofs)
                data["elements"][0]["beta"] = beta
                converter = OpenCivilToOpenSees(data)
                converter.enable_nonlinear("Corotational", 16, 5, hinge="lobatto",
                                           bar_slip=False, fiber_mesh_mode=mode)
                converter.build_model()
                axes = converter._element_geometry(1)["axes"]
                preview = converter._nl_builder.preview_section("Gill", local_axes=axes)
                live = np.asarray(ops.eleResponse(1, "section", 1, "fiberData2")).reshape(-1, 6)[:, :3]
                planned = np.array([[fiber["y"], fiber["z"], fiber["area"]]
                                    for fiber in preview["fibers"]])
                np.testing.assert_allclose(live, planned, atol=2e-15, rtol=1e-12)


if __name__ == "__main__":
    unittest.main()
