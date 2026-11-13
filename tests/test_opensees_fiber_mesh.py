"""Numerical boundaries for saved OpenSees fiber-map geometry."""

import math
import unittest

import numpy as np

from app.dialogs.opensees_fiber_mesh import build_fiber_cells


def rect_patch(x0, y0, x1, y1, nx, ny, tag=1):
    width, height = (x1 - x0) / nx, (y1 - y0) / ny
    return [{"y": -(x1 - (i + .5) * width), "z": y0 + (j + .5) * height,
             "area": width * height, "material_tag": tag}
            for j in range(ny) for i in range(nx)]


def ring(inner, outer, count, tag=1):
    delta = 2 * math.pi / count
    area = delta * (outer * outer - inner * inner) / 2
    radius = (4 * math.sin(delta / 2) / (3 * delta)
              * (outer ** 3 - inner ** 3) / (outer ** 2 - inner ** 2))
    return [{"y": -radius * math.cos((i + .5) * delta),
             "z": radius * math.sin((i + .5) * delta),
             "area": area, "material_tag": tag} for i in range(count)]


def polygon_area(polygon):
    x, y = polygon[:, 0], polygon[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


class FiberMeshTests(unittest.TestCase):
    def test_rectangular_non_square_cells_keep_centers_area_and_edges(self):
        fibers = rect_patch(-.3, -.5, .3, .5, 3, 4)
        cells = build_fiber_cells(fibers, ["Concrete"] * len(fibers))
        for fiber, cell in zip(fibers, cells):
            np.testing.assert_allclose(cell.mean(axis=0), [-fiber["y"], fiber["z"]], atol=1e-14)
            self.assertAlmostEqual(polygon_area(cell), fiber["area"])
            np.testing.assert_allclose(np.ptp(cell, axis=0), [.2, .25], atol=1e-14)
        np.testing.assert_allclose(cells[0].max(axis=0), [.3, -.25])
        np.testing.assert_allclose(cells[-1].min(axis=0), [-.3, .25])

    def test_one_cell_thick_rows_and_columns(self):
        for nx, ny in ((1, 5), (5, 1)):
            fibers = rect_patch(-.05, -.5, .05, .5, nx, ny)
            cells = build_fiber_cells(fibers, ["Concrete"] * len(fibers))
            for fiber, cell in zip(fibers, cells):
                np.testing.assert_allclose(np.ptp(cell, axis=0), [.1 / nx, 1 / ny])
                self.assertAlmostEqual(polygon_area(cell), fiber["area"])

    def test_column_core_and_four_cover_patches_preserve_corner_partition(self):
        fibers = (rect_patch(-.2, -.4, .2, .4, 4, 8, tag=1)
                  + rect_patch(-.3, .4, .3, .5, 6, 2, tag=2)
                  + rect_patch(-.3, -.5, .3, -.4, 6, 2, tag=2)
                  + rect_patch(-.3, -.4, -.2, .4, 2, 8, tag=2)
                  + rect_patch(.2, -.4, .3, .4, 2, 8, tag=2))
        cells = build_fiber_cells(fibers, ["Concrete"] * len(fibers))
        self.assertTrue(all(cell is not None for cell in cells))
        self.assertAlmostEqual(sum(polygon_area(cell) for cell in cells), .6)
        for fiber, cell in zip(fibers, cells):
            self.assertAlmostEqual(polygon_area(cell), fiber["area"])
            np.testing.assert_allclose(cell.mean(axis=0), [-fiber["y"], fiber["z"]], atol=1e-14)

    def test_adjacent_patches_same_tag_and_area_keep_different_aspect_ratios(self):
        fibers = rect_patch(-.3, -.5, .3, -.4, 6, 2)
        fibers += rect_patch(-.3, -.4, -.2, .4, 2, 8)
        cells = build_fiber_cells(fibers, ["Concrete"] * len(fibers))
        for cell in cells[:12]:
            np.testing.assert_allclose(np.ptp(cell, axis=0), [.1, .05])
        for cell in cells[12:]:
            np.testing.assert_allclose(np.ptp(cell, axis=0), [.05, .1])

    def test_isolated_concrete_fiber_has_no_invented_square(self):
        self.assertEqual(build_fiber_cells([{"y": .2, "z": .1, "area": .03}], ["Concrete"]), [None])

    def test_rebar_uses_saved_area_and_display_axis_mapping(self):
        fibers = [{"y": -.15, "z": .3, "area": math.pi * .01 ** 2}]
        polygon = build_fiber_cells(fibers, ["Rebar"])[0]
        np.testing.assert_allclose(polygon.mean(axis=0), [.15, .3], atol=1e-14)
        np.testing.assert_allclose(np.linalg.norm(polygon - [.15, .3], axis=1), .01)

    def test_circular_core_and_cover_match_true_radii_and_retained_indices(self):
        fibers = ring(0, .1, 32) + ring(.1, .2, 32) + ring(.2, .25, 32, tag=2)
        permutation = np.random.default_rng(123).permutation(len(fibers))
        reordered = [fibers[i] for i in permutation]
        cells = build_fiber_cells(reordered, ["Concrete"] * len(fibers))
        for original_index, fiber, cell in zip(permutation, reordered, cells):
            expected_inner, expected_outer = ((0, .1), (.1, .2), (.2, .25))[original_index // 32]
            radii = np.linalg.norm(cell, axis=1)
            self.assertAlmostEqual(float(radii.min()), expected_inner)
            self.assertAlmostEqual(float(radii.max()), expected_outer)
            self.assertAlmostEqual(polygon_area(cell) / fiber["area"], 1, delta=2e-4)
        self.assertAlmostEqual(sum(polygon_area(cell) for cell in cells), math.pi * .25 ** 2, delta=4e-5)

    def test_square_centers_on_a_ring_are_still_rectangular(self):
        fibers = rect_patch(-.2, -.2, .2, .2, 2, 2)
        cells = build_fiber_cells(fibers, ["Concrete"] * len(fibers))
        self.assertTrue(all(cell.shape == (4, 2) for cell in cells))

    def test_incomplete_circular_geometry_does_not_claim_sector_edges(self):
        fibers = ring(0, .1, 32)[:-1]
        cells = build_fiber_cells(fibers, ["Concrete"] * len(fibers))
        self.assertTrue(all(cell is None for cell in cells))


if __name__ == "__main__":
    unittest.main()
