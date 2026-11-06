"""Independent exact barycentric moments of the positive Keast14 rule."""

import math
import unittest
import numpy as np

from core.solver.solid_elements.tet10 import tetrahedron_quadrature


class KeastQuadratureTests(unittest.TestCase):
    def test_all_barycentric_monomials_through_degree_five(self):
        points, weights = tetrahedron_quadrature("keast14")
        barycentric = np.column_stack((points, 1-points.sum(axis=1)))
        self.assertEqual(points.shape, (14, 3))
        self.assertTrue(np.all(weights > 0))
        self.assertTrue(np.all(barycentric > 0))
        self.assertAlmostEqual(weights.sum(), 1/6, places=15)
        count = 0
        for a in range(6):
            for b in range(6-a):
                for c in range(6-a-b):
                    for d in range(6-a-b-c):
                        powers = np.array([a, b, c, d])
                        exact = math.prod(math.factorial(v) for v in powers)/math.factorial(sum(powers)+3)
                        actual = float(weights @ np.prod(barycentric**powers, axis=1))
                        self.assertLess(abs(actual-exact), 2e-16, msg=f"Barycentric powers {powers}")
                        count += 1
        self.assertEqual(count, 126)


if __name__ == "__main__":
    unittest.main()
