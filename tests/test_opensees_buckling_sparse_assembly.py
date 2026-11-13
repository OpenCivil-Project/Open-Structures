"""Small full-domain OpenSees oracles for sparse buckling assembly branches.

FullGeneral is used only inside these deliberately tiny test oracles. Production
assembly is checked before the oracle is run and must return sparse matrices.
"""
from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

import numpy as np
import scipy.linalg as la
from scipy.sparse import issparse
import openseespy.opensees as ops

from core.opensees_port import os_buckling
from test_opensees_buckling import add_parallel_column, column_model


class OpenSeesBucklingSparseAssemblyTests(unittest.TestCase):
    def tearDown(self):
        ops.wipe()

    def oracle(self, geometric, tags):
        before = np.array([ops.nodeDisp(tag) for tag in tags])
        before_time = ops.getTime()
        forces = {tag: np.asarray(ops.eleResponse(tag, "force")) for tag in ops.getEleTags()}
        for force in forces.values():
            self.assertEqual(force.size, 12)
        for tag in tags:
            ops.mass(tag, *([1.0] * 6))
        ops.wipeAnalysis()
        ops.system("FullGeneral")
        ops.numberer("Plain")
        ops.constraints("Penalty", 0.0, 0.0)
        ops.algorithm("Linear")
        # Ki-K is formed inside each FE, before global sums. This cancels large
        # release/arm penalties before they can obscure the geometric matrix.
        ops.integrator("GimmeMCK", 1.0, 0.0, -1.0 if geometric else 0.0, 1.0)
        ops.analysis("Transient")
        self.assertEqual(ops.analyze(1, 0.0), 0)
        size = ops.systemSize()
        self.assertEqual(size, 6 * len(tags))
        self.assertLessEqual(size, 72, "Keep this dense test oracle deliberately small")
        permutation = [equation for tag in tags for equation in ops.nodeDOFs(tag)]
        self.assertEqual(sorted(permutation), list(range(size)))
        matrix = np.asarray(ops.printA("-ret")).reshape(size, size)
        matrix = matrix[np.ix_(permutation, permutation)] - np.eye(size)
        np.testing.assert_array_equal(np.array([ops.nodeDisp(tag) for tag in tags]), before)
        self.assertEqual(ops.getTime(), before_time)
        for tag, force in forces.items():
            np.testing.assert_array_equal(np.asarray(ops.eleResponse(tag, "force")), force)
        return matrix

    @staticmethod
    def reference_state(tags):
        return (np.array([ops.nodeDisp(tag) for tag in tags]), ops.getTime(),
                {tag: np.asarray(ops.eleResponse(tag, "force")) for tag in ops.getEleTags()})

    def assert_reference_state(self, tags, before):
        displacements, time, forces = before
        np.testing.assert_array_equal(np.array([ops.nodeDisp(tag) for tag in tags]), displacements)
        self.assertEqual(ops.getTime(), time)
        for tag, force in forces.items():
            np.testing.assert_array_equal(np.asarray(ops.eleResponse(tag, "force")), force)

    def assert_assembly_matches_opensees(self, data):
        payload, case, reference, segments, requested, tolerance = os_buckling._prepare(data, "BUCKLING")
        converter = os_buckling._BucklingConverter(payload, segments)
        converter.build_model(reference)
        rules = os_buckling._constraints(converter)
        count = sum(1 for tag in ops.getNodeTags() for k in set(range(6)) - os_buckling._fixed(converter, tag)
                    if (tag, k) not in rules)
        os_buckling._reference_solve(converter, reference, count)
        production_tags = list(ops.getNodeTags())
        before = self.reference_state(production_tags)
        elastic, geometric, tags, transform, physical_count = os_buckling._stiffness_pair(converter, rules, count)
        self.assertEqual(tags, production_tags)
        self.assert_reference_state(tags, before)
        self.assertTrue(issparse(elastic) and issparse(geometric) and issparse(transform))
        self.assertEqual(elastic.shape, (count, count))
        self.assertEqual(geometric.shape, (count, count))
        self.assertGreater(elastic.nnz, 0)
        self.assertGreater(geometric.nnz, 0)
        actual_elastic = self.oracle(False, tags)
        # The production preload domain is first order: its resisting forces
        # and tangent must remain elastic, even under combined lateral loading.
        np.testing.assert_array_equal(self.oracle(True, tags), np.zeros_like(actual_elastic))
        self.assert_reference_state(tags, before)

        # Independently enable OpenSees' geometric operator only in this tiny
        # rebuilt oracle domain. Initial-K solution reproduces the same preload
        # displacements; queried Ki-K is formed inside each FE before assembly.
        element_command = ops.element

        def flagged_element(*arguments):
            if arguments[0] == "ElasticTimoshenkoBeam":
                arguments = (*arguments, "-geomNonlinear")
            return element_command(*arguments)

        flagged = os_buckling._BucklingConverter(copy.deepcopy(payload), segments)
        with patch.object(ops, "element", side_effect=flagged_element):
            flagged.build_model(reference)
        os_buckling._reference_solve(flagged, reference, count)
        self.assertEqual(list(ops.getNodeTags()), tags)
        np.testing.assert_array_equal(np.array([ops.nodeDisp(tag) for tag in tags]), before[0])
        actual_geometric = self.oracle(True, tags)
        dense_transform = transform.toarray()
        actual_elastic = dense_transform.T @ actual_elastic @ dense_transform
        actual_geometric = dense_transform.T @ actual_geometric @ dense_transform
        elastic, geometric = elastic.toarray(), geometric.toarray()
        elastic_error = la.norm(elastic - actual_elastic, np.inf) / la.norm(actual_elastic, np.inf)
        geometric_error = la.norm(geometric - actual_geometric, np.inf) / la.norm(actual_geometric, np.inf)
        self.assertLess(elastic_error, 5e-13)
        self.assertLess(geometric_error, 5e-10)
        return converter

    def test_coupled_joint_spring_matches_its_filtered_opensees_stiffness(self):
        data = column_model(segments=4, load=1e4)
        axes = la.qr(np.array([[1.0, 2.0, 3.0], [4.0, 2.0, 1.0], [2.0, 3.0, 5.0]]))[0]
        stiffness = np.zeros((6, 6))
        stiffness[:3, :3] = (axes * np.array([2e2, 6e2, 1e-9])) @ axes.T
        stiffness[3:, 3:] = np.array([[1.0, 0.1, 0.2], [0.1, 2.0, 0.05], [0.2, 0.05, 3.0]])
        data["nodes"][1]["spring_matrix"] = stiffness.tolist()
        converter = self.assert_assembly_matches_opensees(data)
        self.assertEqual(len(converter.node_operators), 1)

    def test_rotated_local_releases_match_opensees_connection_stiffness(self):
        data = column_model("pinned_pinned", segments=4, load=1e4)
        data["nodes"][0]["restraints"] = [True] * 6
        data["nodes"][1]["restraints"] = [True, True, False, True, True, True]
        data["elements"][0]["rel_i"][4:6] = [True, True]
        data["elements"][0]["rel_j"][4:6] = [True, True]
        data["elements"][0]["beta"] = 37.0
        converter = self.assert_assembly_matches_opensees(data)
        self.assertEqual(len(converter.connection_operators), 2)

    @staticmethod
    def diaphragm_offset(release=False):
        data = column_model(segments=4, load=1e4)
        add_parallel_column(data, load=1e4)
        data["constraints"] = [{"name": "Floor", "axis": "Z"}]
        data["nodes"][1]["diaphragm"] = "Floor"
        data["nodes"][3]["diaphragm"] = "Floor"
        data["elements"][1]["off_j"] = [0.1, 0.05, -0.2]
        data["loads"][0]["fx"] = 20.0
        data["loads"][0]["fy"] = 10.0
        if release:
            data["elements"][1]["rel_j"][4:6] = [True, True]
        return data

    def test_diaphragm_slave_offset_matches_the_opensees_penalty_arm(self):
        converter = self.assert_assembly_matches_opensees(self.diaphragm_offset())
        self.assertEqual(len(converter.arm_operators), 1)

    def test_diaphragm_offset_and_release_match_the_combined_opensees_operators(self):
        converter = self.assert_assembly_matches_opensees(self.diaphragm_offset(release=True))
        self.assertEqual(len(converter.arm_operators), 1)
        self.assertEqual(len(converter.connection_operators), 1)


if __name__ == "__main__":
    unittest.main()
