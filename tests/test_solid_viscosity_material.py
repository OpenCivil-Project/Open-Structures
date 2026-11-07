"""FD, irreversibility, integration-time, and scalar/batch viscosity checks."""

from copy import deepcopy
import unittest

import numpy as np

from core.solver.solid_elements.materials import ConcreteDamage3D
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.total_lagrangian import TotalLagrangianTet10
from core.solver.solid_elements.viscous_concrete import (
    concrete_with_viscosity, ViscoConcreteDamage3D, attempt_path_increment)
from test_solid_nonlinear import straight_tet, affine_displacement


def material(viscosity=.001):
    return concrete_with_viscosity(30e9, .2, 3e6, 30e6, 100., 15000., viscosity)


class ViscousConcreteTests(unittest.TestCase):
    def test_zero_viscosity_dispatches_exact_unchanged_law(self):
        zero = material(0.)
        self.assertIs(type(zero), ConcreteDamage3D)
        baseline = ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100., 15000.)
        e = np.array([.0004, -.00015, .0002, .00007, -.00003, .00002])
        actual, expected = zero.integrate(e, characteristic_length=.03), baseline.integrate(e, characteristic_length=.03)
        np.testing.assert_array_equal(actual.stress, expected.stress)
        np.testing.assert_array_equal(actual.tangent, expected.tangent)
        self.assertEqual(actual.state, expected.state)
        self.assertEqual(actual.outputs, expected.outputs)

    def test_parameter_name_preserves_existing_shear_modulus(self):
        m = material()
        self.assertEqual(m.mu, m.E/(2*(1+m.nu)))
        self.assertEqual(m.damage_viscosity, .001)

    def test_backward_euler_relaxation_and_step_dependence(self):
        m = material()
        e = np.array([.0004, 0, 0, 0, 0, 0])
        short = m.integrate(e, characteristic_length=.03, pseudo_time_increment=.001)
        longer = m.integrate(e, characteristic_length=.03, pseudo_time_increment=.01)
        self.assertEqual(short.state['inviscid_tensile_damage'], longer.state['inviscid_tensile_damage'])
        self.assertAlmostEqual(short.state['tensile_damage'], .5*short.state['inviscid_tensile_damage'])
        self.assertAlmostEqual(longer.state['tensile_damage'], 10/11*longer.state['inviscid_tensile_damage'])
        self.assertGreater(longer.state['tensile_damage'], short.state['tensile_damage'])
        self.assertEqual(short.outputs['pseudo_time_increment'], .001)

    def test_attempt_pseudo_time_is_fixed_and_restored(self):
        m = material()
        e = np.array([.0004, 0, 0, 0, 0, 0])
        with self.assertRaisesRegex(ValueError, 'fixed attempt'):
            m.integrate(e, characteristic_length=.03)
        with attempt_path_increment(.01):
            first = m.integrate(e, characteristic_length=.03)
            second = m.integrate(e, characteristic_length=.03)
            self.assertEqual(first.state, second.state)
            with attempt_path_increment(.005):
                cutback = m.integrate(e, characteristic_length=.03)
                self.assertLess(cutback.state['tensile_damage'], first.state['tensile_damage'])
            resumed = m.integrate(e, characteristic_length=.03)
            self.assertEqual(resumed.state, first.state)
        with self.assertRaisesRegex(ValueError, 'fixed attempt'):
            m.integrate(e, characteristic_length=.03)

    def test_scalar_tangent_matches_finite_difference_loading_and_unloading(self):
        m = material()
        for strain in (np.array([.0004, -.00015, .0002, .00007, -.00003, .00002]),
                       np.array([-.002, -.0015, .0002, .00007, -.00003, .00002])):
            old = m.integrate(strain*1.5, characteristic_length=.03, pseudo_time_increment=.002).state
            for state in (None, old):
                with self.subTest(state=state is not None, strain=strain):
                    response = m.integrate(strain, state, .03, .005)
                    derivative = np.empty((6, 6))
                    for j in range(6):
                        delta = np.zeros(6); delta[j] = 2e-9
                        plus = m.integrate(strain+delta, state, .03, .005).stress
                        minus = m.integrate(strain-delta, state, .03, .005).stress
                        derivative[:, j] = (plus-minus)/(4e-9)
                    relative = np.linalg.norm(derivative-response.tangent)/np.linalg.norm(derivative)
                    self.assertLess(relative, 2e-8)

    def test_scalar_and_batch_agree_for_virgin_and_committed_states(self):
        m = material()
        strains = np.random.default_rng(8183).normal(0, .0016, (25, 6))
        for history in (False, True):
            old = [m.integrate(e*1.2, characteristic_length=.03, pseudo_time_increment=.002).state
                   for e in strains] if history else None
            saved = deepcopy(old)
            batch = m.integrate_batch(strains, old, .03, .004)
            for index, e in enumerate(strains):
                scalar = m.integrate(e, None if old is None else old[index], .03, .004)
                np.testing.assert_allclose(batch.stress[index], scalar.stress, rtol=1e-10, atol=1e-9)
                np.testing.assert_allclose(batch.tangent[index], scalar.tangent, rtol=1e-10, atol=1e-6)
                for key, value in scalar.state.items():
                    self.assertAlmostEqual(batch.point_state(index)[key], value, places=12)
            self.assertEqual(old, saved)

    def test_irreversibility_bounds_and_trial_rollback(self):
        m = material()
        old = m.initial_state()
        for value in (.0003, .0005, .0001, -.0004, .0006):
            saved = deepcopy(old)
            response = m.integrate([value, 0, 0, 0, 0, 0], old, .03, .005)
            self.assertEqual(old, saved)
            for branch in ('tensile', 'compression'):
                self.assertGreaterEqual(response.state[branch+'_damage'], old[branch+'_damage'])
                self.assertGreaterEqual(response.state['inviscid_'+branch+'_damage'], old['inviscid_'+branch+'_damage'])
                self.assertLessEqual(response.state[branch+'_damage'], response.state['inviscid_'+branch+'_damage'])
                self.assertLessEqual(response.state['inviscid_'+branch+'_damage'], 1.)
            old = response.state

    def test_element_failed_trial_preserves_committed_material_state(self):
        coords = straight_tet(scale=.03)
        element = NonlinearTet10(coords, material(), quadrature='four')
        with attempt_path_increment(.01):
            element.commit(element.evaluate(affine_displacement(coords, np.diag([.0004, 0, 0]))))
        saved = deepcopy(element.committed_states)
        with attempt_path_increment(.005):
            element.evaluate(affine_displacement(coords, np.diag([.0008, 0, 0])))
            element.revert()
        self.assertEqual(element.committed_states, saved)

    def test_invalid_viscosity_and_damage_histories_reject(self):
        for viscosity in (-1, float('inf'), float('nan')):
            with self.assertRaises(ValueError):
                material(viscosity)
        m = material()
        state = m.initial_state()
        state['regularized_tensile_damage'] = .5
        with self.assertRaises(ValueError):
            m.integrate([.0004, 0, 0, 0, 0, 0], state, .03, .01)

    def test_element_material_and_geometric_tangent_match_force_fd(self):
        coords = straight_tet(scale=.03)
        displacement = affine_displacement(coords, np.array([[.0004, .00006, 0], [0, -.0015, 0], [0, 0, .0002]]))
        for kind in (NonlinearTet10, TotalLagrangianTet10):
            element = kind(coords, material(), quadrature='four')
            with attempt_path_increment(.005):
                response = element.evaluate(displacement)
                derivative = np.empty((30, 30))
                for j in range(30):
                    delta = np.zeros(30); delta[j] = 2e-10
                    plus = element.evaluate(displacement+delta).internal_force
                    minus = element.evaluate(displacement-delta).internal_force
                    derivative[:, j] = (plus-minus)/(4e-10)
            relative = np.linalg.norm(derivative-response.stiffness)/np.linalg.norm(derivative)
            self.assertLess(relative, 2e-7)
