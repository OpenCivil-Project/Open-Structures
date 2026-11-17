"""Independent regular-octagon area, inertia, curved caps and FEM checks."""

import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from core.octagonal_geometry import (octagon_cap_cells, octagon_fem_properties,
                                     octagon_properties, octagon_vertices)


class OctagonalGeometryTests(unittest.TestCase):
    def test_flat_to_flat_depth_regular_sides_exact_area_inertias(self):
        for d in (.15, .5, 1.3):
            with self.subTest(d=d):
                vertices = np.array(octagon_vertices(d))
                lengths = np.linalg.norm(np.roll(vertices, -1, axis=0)-vertices, axis=1)
                np.testing.assert_allclose(lengths, lengths[0], rtol=1e-14)
                self.assertAlmostEqual(max(vertices[:, 0])-min(vertices[:, 0]), d)
                self.assertAlmostEqual(max(vertices[:, 1])-min(vertices[:, 1]), d)
                # Polygon Green's theorem, independently from square-minus-triangles.
                a, i22, i33 = 0., 0., 0.
                for (x0,y0), (x1,y1) in zip(vertices, np.roll(vertices,-1,axis=0)):
                    cross = x0*y1-x1*y0
                    a += cross/2.
                    i22 += cross*(y0*y0+y0*y1+y1*y1)/12.
                    i33 += cross*(x0*x0+x0*x1+x1*x1)/12.
                actual = octagon_properties(d)
                self.assertAlmostEqual(actual["A"], 2.*(math.sqrt(2.)-1.)*d*d)
                self.assertAlmostEqual(actual["A"], a)
                self.assertAlmostEqual(actual["I22"], i22)
                self.assertAlmostEqual(actual["I33"], i33)
                self.assertGreater(actual["A"], math.pi*d*d/4.)

    def test_caps_plus_incircle_exact_gross_area_and_centroid(self):
        for d in (.3, .6, 1.2):
            for ratio in (8,16,32):
                with self.subTest(d=d, ratio=ratio):
                    cells = octagon_cap_cells(d, d/ratio)
                    area = sum(c["area"] for c in cells)
                    self.assertAlmostEqual(area + math.pi*d*d/4., octagon_properties(d)["A"], places=13)
                    self.assertTrue(all(c["area"]>0 for c in cells))
                    self.assertAlmostEqual(sum(c["y"]*c["area"] for c in cells),0.,places=13)
                    self.assertAlmostEqual(sum(c["z"]*c["area"] for c in cells),0.,places=13)
                    for c in cells:
                        self.assertLessEqual(abs(c["y"]),d/2.+1e-12)
                        self.assertLessEqual(abs(c["z"]),d/2.+1e-12)
                        self.assertGreater(math.hypot(c["y"],c["z"]),d/2.)

    def test_cap_centroids_match_independent_polar_gauss_integration(self):
        depth = .6
        cells = octagon_cap_cells(depth, depth/16.)
        first_side = cells[:len(cells)//8]
        points,weights = np.polynomial.legendre.leggauss(32)
        edges = np.linspace(-math.pi/8.,math.pi/8.,len(first_side)+1)
        r = depth/2.
        for c,lo,hi in zip(first_side,edges[:-1],edges[1:]):
            u = (hi-lo)/2.*points+(hi+lo)/2.
            w = weights*(hi-lo)/2.
            outer = r/np.cos(u)
            area = np.dot(w,.5*(outer**2-r*r))
            cy = np.dot(w,(outer**3-r**3)*np.cos(u)/3.)/area
            cz = np.dot(w,(outer**3-r**3)*np.sin(u)/3.)/area
            self.assertAlmostEqual(c["area"],area,places=14)
            self.assertAlmostEqual(c["y"],cy,places=12)
            self.assertAlmostEqual(c["z"],cz,places=12)

    def test_depth_and_fiber_size_validation_never_guesses(self):
        for d in (0.,-1.,float("nan"),float("inf")):
            with self.assertRaises(ValueError): octagon_vertices(d)
            with self.assertRaises(ValueError): octagon_properties(d)
            with self.assertRaises(ValueError): octagon_cap_cells(d,.1)
        for size in (0.,-1.,float("nan"),float("inf")):
            with self.assertRaises(ValueError): octagon_cap_cells(.5,size)

    def test_reused_section_fem_has_positive_torsion_below_polar_inertia(self):
        values = octagon_fem_properties(1.)
        geometry = octagon_properties(1.)
        self.assertGreater(values["J"],0.)
        self.assertLess(values["J"],geometry["I22"]+geometry["I33"])
        for key in ("As2","As3"):
            self.assertGreater(values[key],0.)
            self.assertLessEqual(values[key],geometry["A"]+1e-10)
        self.assertAlmostEqual(values["As2"],values["As3"],delta=geometry["A"]*.003)

    def test_fem_fallback_values_are_unavailable(self):
        from core.octagonal_geometry import _unit_fem_properties
        for flag in ("torsion_fallback", "shear_fallback"):
            with self.subTest(flag=flag):
                callbacks = {}
                worker = SimpleNamespace(signals=SimpleNamespace(
                    finished=SimpleNamespace(connect=lambda cb:callbacks.update(finished=cb)),
                    error=SimpleNamespace(connect=lambda cb:callbacks.update(error=cb))),
                    run=lambda:callbacks["finished"]({"J_exact":.1,"Asy":.7,"Asz":.7,flag:True}))
                _unit_fem_properties.cache_clear()
                with patch("app.section_designer.section_worker.SectionWorker",return_value=worker), \
                        self.assertRaisesRegex(ValueError,"unavailable.*fallback"):
                    octagon_fem_properties(.5)
        _unit_fem_properties.cache_clear()

    def test_missing_fem_dependency_is_unavailable(self):
        import builtins
        from core.octagonal_geometry import _unit_fem_properties
        real_import = builtins.__import__
        def unavailable(name,*args,**kwargs):
            if name == "app.section_designer.section_worker":
                raise ImportError("mesh dependency unavailable")
            return real_import(name,*args,**kwargs)
        _unit_fem_properties.cache_clear()
        with patch.object(builtins,"__import__",side_effect=unavailable), \
                self.assertRaisesRegex(ValueError,"FEM unavailable.*mesh dependency"):
            octagon_fem_properties(.5)
        _unit_fem_properties.cache_clear()


if __name__ == "__main__":
    unittest.main()
