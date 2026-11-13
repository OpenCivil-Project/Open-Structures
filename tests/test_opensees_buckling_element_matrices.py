"""Small independent OpenSees oracles for sparse buckling element operators."""
from __future__ import annotations

import math
import unittest

import numpy as np
import scipy.linalg as la
import openseespy.opensees as ops

from core.opensees_port.os_buckling_element_matrices import (
    elastic_beam_column_matrix,
    local_timoshenko_matrices,
)


PROPERTIES = (200e9, 80e9, 0.01, 1e-6, 1e-6, 4e-6, 0.008, 0.008, 3.0)


class OpenSeesBucklingElementMatrixTests(unittest.TestCase):
    def tearDown(self):
        ops.wipe()

    def matrix(self, initial, mass):
        tags = list(ops.getNodeTags())
        before = np.array([ops.nodeDisp(tag) for tag in tags])
        before_forces = np.array(ops.eleResponse(1, "localForce"))
        before_time = ops.getTime()
        for tag in tags:
            ops.mass(tag, *([mass] * 6))
        ops.wipeAnalysis()
        ops.system("FullGeneral")
        ops.numberer("Plain")
        ops.constraints("Penalty", 0.0, 0.0)
        ops.algorithm("Linear")
        ops.integrator("GimmeMCK", 1.0, 0.0, 0.0 if initial else 1.0, 1.0 if initial else 0.0)
        ops.analysis("Transient")
        self.assertEqual(ops.analyze(1, 0.0), 0)
        self.assertEqual(ops.systemSize(), 12)
        ids = [equation for tag in tags for equation in ops.nodeDOFs(tag)]
        self.assertEqual(sorted(ids), list(range(12)))
        result = np.asarray(ops.printA("-ret")).reshape(12, 12)[np.ix_(ids, ids)] - mass * np.eye(12)
        np.testing.assert_array_equal(np.array([ops.nodeDisp(tag) for tag in tags]), before)
        np.testing.assert_array_equal(np.array(ops.eleResponse(1, "localForce")), before_forces)
        self.assertEqual(ops.getTime(), before_time)
        return result

    @staticmethod
    def rotation(direction):
        x = np.asarray(direction, dtype=float)
        x /= la.norm(x)
        reference = np.array([0.0, 0.0, 1.0]) if abs(x[2]) < 0.9 else np.array([0.0, 1.0, 0.0])
        y = np.cross(reference, x)
        y /= la.norm(y)
        z = np.cross(x, y)
        return x, reference, np.array([x, y, z])

    def actual_timoshenko(self, properties, direction):
        E, G, A, J, Iyy, Izz, Avy, Avz, length = properties
        x, reference, rotation = self.rotation(direction)
        ops.wipe()
        ops.model("basic", "-ndm", 3, "-ndf", 6)
        ops.node(101, 0.0, 0.0, 0.0)
        ops.node(909, *(length * x))
        ops.fix(101, 1, 1, 1, 1, 1, 1)
        ops.geomTransf("Linear", 1, *reference)
        ops.element("ElasticTimoshenkoBeam", 1, 101, 909, E, G, A, J, Iyy, Izz,
                    Avy, Avz, 1, "-geomNonlinear")
        reference_force = E * min(Iyy, Izz) / length**2
        ops.timeSeries("Linear", 1)
        ops.pattern("Plain", 1, 1)
        ops.load(909, *(rotation.T @ np.array([-0.3, 0.002, -0.003]) * reference_force),
                 *(rotation.T @ np.array([0.001, -0.005, 0.004]) * reference_force * length))
        ops.eleLoad("-ele", 1, "-type", "-beamUniform", -0.003 * reference_force / length,
                    0.002 * reference_force / length, -0.1 * reference_force / length)
        ops.system("SparseGeneral")
        ops.constraints("Transformation")
        ops.numberer("Plain")
        ops.algorithm("Linear", "-initial")
        ops.integrator("LoadControl", 1.0)
        ops.analysis("Static")
        self.assertEqual(ops.analyze(1), 0)
        local_force = ops.eleResponse(1, "localForce")
        axial = 0.5 * (local_force[6] - local_force[0])
        self.assertAlmostEqual(axial / reference_force, -0.35, delta=1e-10)
        strain_force = E * A / length * (np.asarray(ops.nodeDisp(909)[:3]) @ x)
        self.assertAlmostEqual(strain_force / axial, 1.0, delta=1e-10)
        # Scale the oracle's identity regularizer with stiffness so 24 orders of
        # uniform E/G scaling have the same conditioning and subtraction accuracy.
        mass = E / 200e9
        initial = self.matrix(True, mass)
        current = self.matrix(False, mass)
        return initial, (current - initial) / axial, la.block_diag(rotation, rotation, rotation, rotation)

    def assert_operators(self, actual, expected, tolerance):
        relative = la.norm(actual - expected, np.inf) / la.norm(actual, np.inf)
        self.assertLess(relative, tolerance)

    def test_timoshenko_matches_mixed_loaded_opensees_tangents_in_all_orientations(self):
        cases = [PROPERTIES,
                 (30e9, 12e9, 0.012, 1e-5, 1e-6, 4e-6, 0.01, 0.004, 2.3),
                 (200e9, 80e9, 0.01, 1e-6, 1e-3, 3e-3, 0.001, 0.005, 0.5)]
        for properties in cases:
            for direction in ([1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [1.0, 2.0, 3.0]):
                with self.subTest(properties=properties, direction=direction):
                    actual_elastic, actual_geometric, rotation = self.actual_timoshenko(properties, direction)
                    elastic, geometric = local_timoshenko_matrices(*properties)
                    self.assert_operators(actual_elastic, rotation.T @ elastic @ rotation, 5e-14)
                    self.assert_operators(actual_geometric, rotation.T @ geometric @ rotation, 5e-9)

    def test_uniform_stiffness_scaling_preserves_geometric_operator_over_24_orders(self):
        baseline_elastic, baseline_geometric = local_timoshenko_matrices(*PROPERTIES)
        for scale in (1e-12, 1e12):
            with self.subTest(scale=scale):
                properties = (PROPERTIES[0] * scale, PROPERTIES[1] * scale, *PROPERTIES[2:])
                elastic, geometric = local_timoshenko_matrices(*properties)
                np.testing.assert_allclose(elastic / scale, baseline_elastic, rtol=5e-14, atol=1e-10)
                np.testing.assert_allclose(geometric, baseline_geometric, rtol=5e-14, atol=1e-15)
                actual_elastic, actual_geometric, rotation = self.actual_timoshenko(properties, [1.0, 2.0, 3.0])
                self.assert_operators(actual_elastic, rotation.T @ elastic @ rotation, 5e-14)
                self.assert_operators(actual_geometric, rotation.T @ geometric @ rotation, 5e-9)

    def test_elastic_beam_column_exactly_matches_the_penalty_arm_element(self):
        for scale in (1e-12, 1.0, 1e12):
            with self.subTest(scale=scale):
                E, G, A, J, Iyy, Izz, _, _, length = PROPERTIES
                E *= scale
                G *= scale
                x, reference, rotation = self.rotation([1.0, 2.0, 3.0])
                ops.wipe()
                ops.model("basic", "-ndm", 3, "-ndf", 6)
                ops.node(101, 0.0, 0.0, 0.0)
                ops.node(909, *(length * x))
                ops.geomTransf("Linear", 1, *reference)
                ops.element("elasticBeamColumn", 1, 101, 909, A, E, G, J, Iyy, Izz, 1)
                actual = self.matrix(True, scale)
                local = elastic_beam_column_matrix(E, G, A, J, Iyy, Izz, length)
                rotation = la.block_diag(rotation, rotation, rotation, rotation)
                self.assert_operators(actual, rotation.T @ local @ rotation, 5e-14)

    def test_cached_outputs_are_immutable_and_leave_the_active_domain_untouched(self):
        ops.wipe()
        ops.model("basic", "-ndm", 3, "-ndf", 6)
        ops.node(73, 1.0, 2.0, 3.0)
        ops.setNodeDisp(73, 2, 0.25, "-commit")
        before = (list(ops.getNodeTags()), list(ops.nodeCoord(73)), list(ops.nodeDisp(73)), ops.getTime())
        elastic, geometric = local_timoshenko_matrices(*PROPERTIES)
        arm = elastic_beam_column_matrix(*PROPERTIES[:6], PROPERTIES[-1])
        for matrix in (elastic, geometric, arm):
            with self.assertRaises(ValueError):
                matrix[0, 0] = 0.0
            with self.assertRaises(ValueError):
                matrix.setflags(write=True)
        self.assertIs(local_timoshenko_matrices(*PROPERTIES)[0], elastic)
        self.assertEqual(before, (list(ops.getNodeTags()), list(ops.nodeCoord(73)), list(ops.nodeDisp(73)), ops.getTime()))

    def test_invalid_or_nonfinite_properties_are_rejected(self):
        for index, value in ((0, True), (2, 0.0), (4, -1.0), (6, math.nan), (8, math.inf)):
            with self.subTest(index=index, value=value):
                properties = list(PROPERTIES)
                properties[index] = value
                with self.assertRaises(ValueError):
                    local_timoshenko_matrices(*properties)


if __name__ == "__main__":
    unittest.main()
