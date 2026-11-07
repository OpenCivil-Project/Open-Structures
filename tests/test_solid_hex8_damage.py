import sys
from pathlib import Path
"""Synthetic Hex8 damage recovery, continuous surfaces, filtering and glyphs."""
from copy import deepcopy
import unittest
import numpy as np
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from core.solver.solid_elements.hex8 import Hex8Kinematics, NATURAL_CORNERS
from core.solver.solid_elements.hex8_visualization import _hex_indices
from core.solver.solid_elements.solid_damage_visualization import (
    recover_corner_damage, damage_isosurface, retained_surface_triangles,
    principal_tensile_glyphs, equivalent_crack_width, DerivedGeometryCache)

class HexDamageTests(unittest.TestCase):
    def setUp(self):
        coordinates, lookup, self.elements, self.records = [], {}, [], []
        for owner, center in enumerate(([.5,.5,.5], [1.5,.5,.5])):
            xyz = np.asarray(center)+NATURAL_CORNERS/2
            indices = []
            for point in xyz:
                key = tuple(point)
                if key not in lookup:
                    lookup[key] = len(coordinates)
                    coordinates.append(point)
                indices.append(lookup[key])
            element = {'id':owner+1, 'node_indices':indices, 'coords':xyz, 'element_type':'Hex8 B-bar'}
            kin = Hex8Kinematics(xyz)
            points = []
            for natural, shape, weight in zip(kin.quadrature_points, kin.shape_values, kin.weights):
                point = shape @ xyz
                points.append({'natural_coordinates':natural, 'coordinates':point, 'weight':weight,
                    'tensile_damage':point[1], 'strain':[2e-4,0.,0.,0.,0.,0.],
                    'state':{'kappa_t':3e-4,'characteristic_length':1.}})
            self.elements.append(element)
            self.records.append({'id':owner+1,'volume':1.,'integration_points':points})
        self.coordinates = np.asarray(coordinates)
        self.u = np.zeros(3*len(coordinates))
        self.u[0::3] = self.coordinates[:,0]*2e-4

    def test_linear_damage_recovers_all_shared_corners(self):
        damage = recover_corner_damage(self.elements, self.records)
        self.assertEqual(len(damage), 12)
        np.testing.assert_allclose([damage[i] for i in range(12)], self.coordinates[:,1], atol=1e-14)
        vertices, movements, owners, normal_strain = damage_isosurface(self.elements, self.records, self.u, level=.5)
        self.assertEqual(set(owners), {0,1})
        np.testing.assert_allclose(vertices[:,1], .5, atol=1e-14)
        np.testing.assert_allclose(movements[:,0], vertices[:,0]*2e-4, atol=1e-16)
        np.testing.assert_allclose(normal_strain, 0., atol=1e-16)

    def test_filter_exposes_internal_quad_and_preserves_original_owner(self):
        all_triangles, owners = retained_surface_triangles(self.elements, [True,True])
        self.assertEqual(len(all_triangles), 20)
        triangles, owners = retained_surface_triangles(self.elements, [False,True])
        self.assertEqual(len(triangles), 12)
        self.assertEqual(set(owners), {1})
        self.assertTrue(any(np.all(self.coordinates[triangle,0] == 1.) for triangle in triangles))

    def test_glyphs_and_width_use_eight_corner_interpolation(self):
        centers, delta, axes, owners, values = principal_tensile_glyphs(self.elements, self.records, self.u, maximum=1)
        self.assertEqual(owners.tolist(), [0])
        np.testing.assert_allclose(centers, [[.5,.5,.5]], atol=1e-16)
        np.testing.assert_allclose(delta, [[1e-4,0.,0.]], atol=1e-16)
        np.testing.assert_allclose(axes, [[1.,0.,0.]], atol=1e-16)
        values = equivalent_crack_width(self.records)
        self.assertTrue(all(len(value) == 8 for value in values))

    def test_mixed_or_invalid_connectivity_rejects_before_geometry(self):
        changed = deepcopy(self.elements)
        changed[1]['element_type'] = 'Tet10'
        with self.assertRaises(ValueError):
            recover_corner_damage(changed, self.records)
        with self.assertRaises(ValueError):
            retained_surface_triangles(changed, [True,True])

if __name__ == '__main__':
    unittest.main(verbosity=2)
