"""Batch fallback priority and accepted-response snapshot independence."""

from copy import deepcopy
from types import SimpleNamespace
import unittest

import numpy as np

from core.solver.solid_elements.batch_assembler import BatchedSolidEvaluator
from core.solver.solid_elements.materials import ConcreteDamage3D, J2Steel3D
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.material_batch import BatchMaterialResponse
from core.solver.solid_elements.solid_result_io import _json_value
from solid_performance_support import contained_bars, scalar_assemble
from test_solid_lazy import coordinates


def two_hosts(material_factory=None, bars=True):
    if material_factory is None:
        material_factory=lambda: ConcreteDamage3D(30e9,.2,3e6,30e6,100,15000)
    nodes,elements=[],[]
    for number in range(2):
        coords=coordinates()+np.array([number*.35,0.,0.])
        indices=np.arange(number*10,(number+1)*10)
        nodes.extend(dict(id=int(i)+1,idx=int(i),coords=x.copy(),restraints=[False]*3)
                     for i,x in zip(indices,coords))
        elements.append(dict(id=number+1,node_indices=indices,coords=coords.copy(),material=material_factory()))
    dm=SimpleNamespace(nodes=nodes,elements=elements,total_dofs=60,raw={},rigid_links=[])
    dm.build_load_vector=lambda: np.zeros(60)
    return NonlinearSolidSolver(dm,quadrature='keast14',reinforcement=contained_bars(dm) if bars else [],geometric_nonlinearity=True)


def assert_same_failure(test, solver, u):
    try:
        scalar_assemble(solver,u)
    except Exception as expected:
        with test.assertRaises(type(expected)) as actual:
            solver.assemble(u)
        test.assertEqual(str(actual.exception),str(expected))
        return str(expected)
    test.fail('Scalar oracle did not raise')


class BatchedFallbackEdgeTests(unittest.TestCase):
    def test_legal_negative_host_alias_preserves_sequential_bar_addition(self):
        solver=two_hosts()
        solver.bars[0]=(-1,solver.bars[0][1])
        u=np.random.default_rng(1062).normal(scale=.00002,size=60)
        self.assertIsNone(BatchedSolidEvaluator(solver).evaluate(u))
        expected,actual=scalar_assemble(solver,u),solver.assemble(u)
        np.testing.assert_array_equal(actual[0].toarray(),expected[0].toarray())
        np.testing.assert_array_equal(actual[1],expected[1])

    def test_unsigned_public_dof_map_preserves_original_scatter_behavior(self):
        solver=two_hosts()
        solver.dofs=solver.dofs.astype(np.uint64)
        u=np.random.default_rng(72192).normal(scale=.00002,size=60)
        expected,actual=scalar_assemble(solver,u),solver.assemble(u)
        np.testing.assert_array_equal(actual[0].toarray(),expected[0].toarray())
        np.testing.assert_array_equal(actual[1],expected[1])

    def test_unsupported_interpolation_shape_replays_original_scalar_zip_behavior(self):
        solver=two_hosts(bars=False)
        # Adversarial cache mutation, not an analysis quadrature setting: the
        # original scalar API zips the unequal arrays and does not reject it.
        solver.elements[0].kinematics.weights=solver.elements[0].kinematics.weights[:4].copy()
        u=np.zeros(60)
        self.assertIsNone(BatchedSolidEvaluator(solver).evaluate(u))
        expected=scalar_assemble(solver,u)
        direct=solver.elements[0].evaluate_batch_trial(u[solver.dofs[0]])
        np.testing.assert_array_equal(direct.stiffness,expected[2][0].stiffness)
        self.assertEqual(len(direct.trial_states),len(expected[2][0].trial_states))
        actual=solver.assemble(u)
        np.testing.assert_array_equal(actual[0].toarray(),expected[0].toarray())
        np.testing.assert_array_equal(actual[1],expected[1])
        self.assertEqual(len(actual[2][0].trial_states),len(expected[2][0].trial_states))

    def test_invalid_history_precedes_later_element_inversion(self):
        solver=two_hosts()
        evaluator=BatchedSolidEvaluator(solver,chunk_size=1)
        u=np.zeros(60)
        solver.elements[0].committed_states[0]={'kappa_t':-1.}
        u[solver.dofs[1]]=-2*solver.elements[1].kinematics.coords.ravel()
        self.assertIsNone(evaluator.evaluate(u))
        self.assertIn('Tensile damage history',assert_same_failure(self,solver,u))
        solver.elements[0].committed_states[0]=None
        self.assertIsNone(evaluator.evaluate(u))
        self.assertIn('inverted or collapsed',assert_same_failure(self,solver,u))

    def test_all_continuum_failures_precede_reinforcement_failure(self):
        solver=two_hosts()
        evaluator=BatchedSolidEvaluator(solver,chunk_size=256)
        u=np.zeros(60)
        solver.bars[0][1].committed_states[0]={'plastic_strain':np.nan}
        solver.elements[1].committed_states[0]={'kappa_c':-1.}
        self.assertIsNone(evaluator.evaluate(u))
        self.assertIn('Compression damage history',assert_same_failure(self,solver,u))
        solver.elements[1].committed_states[0]=None
        self.assertIsNone(evaluator.evaluate(u))
        self.assertIn('Bar plastic strain must be finite',assert_same_failure(self,solver,u))


class BatchedSnapshotEdgeTests(unittest.TestCase):
    def test_public_assembly_responses_keep_continuum_only_stiffness_and_force(self):
        solver=two_hosts()
        u=np.random.default_rng(9981).normal(scale=.00002,size=60)
        expected=scalar_assemble(solver,u)[2]
        actual=solver.assemble(u)[2]
        for element,reference,response in zip(solver.elements,expected,actual):
            for field in ('stiffness','internal_force'):
                value,oracle=getattr(response,field),getattr(reference,field)
                difference=np.linalg.norm(value-oracle)/np.linalg.norm(oracle)
                self.assertLessEqual(difference,1e-10)
            element.commit(response)
            np.testing.assert_array_equal(element.committed_response.stiffness,response.stiffness)
            self.assertFalse(np.shares_memory(element.committed_response.stiffness,response.stiffness))

    def test_integer_j2_elastic_matrix_mutation_preserves_fractional_plastic_tangent(self):
        solver=two_hosts(lambda: J2Steel3D(200000.,.3,400.,2000.),bars=False)
        for element in solver.elements:
            element.material.C=np.asarray(element.material.C,dtype=np.int64)
        u=np.random.default_rng(8842).normal(scale=.001,size=60)
        evaluated=BatchedSolidEvaluator(solver).evaluate(u)
        self.assertIsNotNone(evaluated)
        for i,element in enumerate(solver.elements):
            scalar=element.evaluate(u[solver.dofs[i]])
            difference=np.linalg.norm(evaluated.element_stiffness[i]-scalar.stiffness)/np.linalg.norm(scalar.stiffness)
            self.assertLessEqual(difference,1e-10)

    def test_integer_axial_modulus_mutation_preserves_fractional_plastic_tangent(self):
        solver=two_hosts()
        for _,bar in solver.bars:
            bar.material.E=200000
            bar.material.fy=400.
            bar.material.H=2000.
        u=np.concatenate([(.01*element.kinematics.coords).ravel() for element in solver.elements])
        evaluated=BatchedSolidEvaluator(solver).evaluate(u)
        self.assertIsNotNone(evaluated)
        for i,(host,bar) in enumerate(solver.bars):
            scalar=bar.evaluate(u[solver.dofs[host]])
            difference=np.linalg.norm(evaluated.bar_stiffness[i]-scalar.stiffness)/np.linalg.norm(scalar.stiffness)
            self.assertLessEqual(difference,1e-10)

    def test_point_sources_are_local_and_record_trial_committed_states_are_independent(self):
        solver=two_hosts(lambda: J2Steel3D(200e9,.3,400e6,2e9),bars=False)
        u=np.random.default_rng(9207).normal(scale=.0002,size=60)
        evaluated=BatchedSolidEvaluator(solver).evaluate(u)
        self.assertIsNotNone(evaluated)
        responses=evaluated.responses
        sibling_record=_json_value(solver.elements[1].result_record(2,deepcopy(responses[1])))
        reference_state=responses[0]._state_source.point_state(0)
        for response in responses:
            source=response._state_source
            self.assertNotIsInstance(source,BatchMaterialResponse)
            self.assertFalse(hasattr(source,'tangent'))
            self.assertFalse(hasattr(source,'stress'))
            self.assertEqual(len(source.state['plastic_strain']),14)
        self.assertFalse(np.shares_memory(responses[0]._state_source.state['plastic_strain'],
                                         responses[1]._state_source.state['plastic_strain']))
        responses[0].trial_states[0]['plastic_strain'][3]+=1.
        np.testing.assert_array_equal(responses[0].integration_points[0]['state']['plastic_strain'],reference_state['plastic_strain'])
        self.assertEqual(_json_value(solver.elements[1].result_record(2,responses[1])),sibling_record)
        solver.elements[0].commit(responses[0])
        committed_record=_json_value(solver.elements[0].result_record(1))
        solver.elements[0].committed_states[0]['plastic_strain'][4]+=1.
        self.assertEqual(_json_value(solver.elements[0].result_record(1)),committed_record)

    def test_point_geometry_is_captured_at_evaluation_before_later_geometry_edits(self):
        solver=two_hosts(bars=False)
        u=np.random.default_rng(1821).normal(scale=.00001,size=60)
        evaluated=BatchedSolidEvaluator(solver).evaluate(u)
        self.assertIsNotNone(evaluated)
        expected=_json_value(solver.elements[0].result_record(1,deepcopy(evaluated.responses[0])))
        kin=solver.elements[0].kinematics
        kin.coords[0]+=np.array([.01,.02,-.03])
        kin.quadrature_points[0]+=np.array([.001,.002,-.001])
        actual=_json_value(solver.elements[0].result_record(1,evaluated.responses[0]))
        self.assertEqual(actual,expected)


if __name__=='__main__':
    unittest.main()
