"""Independent energy, objectivity and directional-tangent checks for solids.

These do not use a frame solver or repeat the element's B-matrix calculation.
"""

import unittest
import numpy as np

from core.solver.solid_elements.tet10 import NATURAL_NODES
from core.solver.solid_elements.materials import LinearElastic3D, UniaxialElastic
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.total_lagrangian import (
    TotalLagrangianTet10, InvalidDeformationError)
from core.solver.solid_elements.embedded_reinforcement import EmbeddedBarSegment


def derivative(function, x, step=1e-6):
    result = np.empty(len(x))
    for j in range(len(x)):
        delta = np.zeros_like(x)
        delta[j] = step
        result[j] = (function(x+delta)-function(x-delta))/(2*step)
    return result


class TotalLagrangianTests(unittest.TestCase):
    def setUp(self):
        self.coords = NATURAL_NODES @ np.array([[1.3,.1,.2],[0,.8,.1],[.1,0,1.1]])
        self.material = LinearElastic3D(2300., .23)
        self.element = TotalLagrangianTet10(self.coords, self.material, 'keast14')
        self.u = np.random.default_rng(109).normal(0,.015,30)

    def energy(self, displacement, element=None):
        element = element or self.element
        lam = self.material.E*self.material.nu/((1+self.material.nu)*(1-2*self.material.nu))
        mu = self.material.E/(2*(1+self.material.nu))
        energy = 0.
        for grad, weight in zip(element.kinematics.gradients, element.kinematics.weights):
            f = np.eye(3)+displacement.reshape(10,3).T @ grad.T
            green = (f.T@f-np.eye(3))/2
            energy += (.5*lam*np.trace(green)**2 + mu*np.sum(green*green))*weight
        return energy

    def test_internal_force_is_independent_energy_gradient(self):
        response = self.element.evaluate(self.u)
        np.testing.assert_allclose(response.internal_force,
                                   derivative(self.energy,self.u), rtol=2e-7,atol=2e-7)

    def test_algorithmic_tangent_is_internal_force_derivative(self):
        response = self.element.evaluate(self.u)
        direction = np.random.default_rng(112).normal(size=30)
        h=1e-6
        finite_difference=(self.element.evaluate(self.u+h*direction).internal_force
                           -self.element.evaluate(self.u-h*direction).internal_force)/(2*h)
        np.testing.assert_allclose(response.stiffness@direction,finite_difference,rtol=2e-8,atol=2e-7)
        np.testing.assert_allclose(response.stiffness,response.stiffness.T,rtol=0,atol=2e-12)

    def test_rigid_rotation_and_translation_are_stress_free(self):
        angle=1.2
        rotation=np.array([[np.cos(angle),0,np.sin(angle)],[0,1,0],[-np.sin(angle),0,np.cos(angle)]])
        u=(self.coords@rotation.T-self.coords+np.array([.7,-.3,.2])).ravel()
        response=self.element.evaluate(u)
        np.testing.assert_allclose(response.internal_force,0,atol=5e-12)
        for point in response.integration_points:
            np.testing.assert_allclose(point['strain'],0,atol=2e-15)
            np.testing.assert_allclose(point['stress'],0,atol=8e-12)

    def test_superposed_rotation_transforms_force_and_cauchy_stress(self):
        rotation=np.array([[0.,-1,0],[1,0,0],[0,0,1]])
        moved=((self.coords+self.u.reshape(10,3))@rotation.T-self.coords).ravel()
        original=self.element.evaluate(self.u)
        rotated=self.element.evaluate(moved)
        np.testing.assert_allclose(rotated.internal_force.reshape(10,3),
                                   original.internal_force.reshape(10,3)@rotation.T,atol=2e-12)
        self.assertAlmostEqual(self.energy(self.u),self.energy(moved),places=11)
        from core.solver.solid_elements.nonlinear_element import voigt_tensor
        for a,b in zip(original.integration_points,rotated.integration_points):
            np.testing.assert_allclose(voigt_tensor(b['stress']),
                                       rotation@voigt_tensor(a['stress'])@rotation.T,atol=3e-12)

    def test_small_strain_limit_matches_existing_element(self):
        linear=NonlinearTet10(self.coords,self.material,'keast14')
        small=self.u*1e-6
        reference=linear.evaluate(small)
        actual=self.element.evaluate(small)
        np.testing.assert_allclose(actual.internal_force,reference.internal_force,rtol=2e-6,atol=2e-10)
        np.testing.assert_allclose(actual.stiffness,reference.stiffness,rtol=2e-6,atol=2e-4)

    def test_degree_five_rule_matches_independent_product_quadrature(self):
        high=TotalLagrangianTet10(self.coords,self.material,'duffy4')
        a,b=self.element.evaluate(self.u),high.evaluate(self.u)
        np.testing.assert_allclose(a.internal_force,b.internal_force,rtol=2e-13,atol=2e-12)
        np.testing.assert_allclose(a.stiffness,b.stiffness,rtol=3e-13,atol=4e-12)
        self.assertAlmostEqual(self.energy(self.u),self.energy(self.u,high),places=12)

    def test_inverted_trial_does_not_change_committed_state(self):
        good=self.element.evaluate(self.u)
        self.element.commit(good)
        bad=self.coords.copy(); bad[:,0]*=-2
        with self.assertRaises(InvalidDeformationError):
            self.element.evaluate(bad.ravel())
        np.testing.assert_array_equal(self.element.committed_response.internal_force,good.internal_force)

    def make_bar(self):
        start=np.array([.12,.12,.12])@np.array([[1.3,.1,.2],[0,.8,.1],[.1,0,1.1]])
        end=np.array([.60,.12,.12])@np.array([[1.3,.1,.2],[0,.8,.1],[.1,0,1.1]])
        return EmbeddedBarSegment(self.element,start,end,.004,UniaxialElastic(1700.),order=4)

    def test_embedded_bar_force_and_geometric_tangent(self):
        bar=self.make_bar()
        self.assertTrue(bar.geometric_nonlinearity)
        def energy(u):
            response=bar.evaluate(u)
            return sum(.5*1700*p['strain']**2*bar.area*p['weight']
                       for p in response.integration_points)
        response=bar.evaluate(self.u)
        np.testing.assert_allclose(response.internal_force,derivative(energy,self.u),rtol=2e-8,atol=2e-10)
        direction=np.random.default_rng(120).normal(size=30)
        h=1e-6
        fd=(bar.evaluate(self.u+h*direction).internal_force-bar.evaluate(self.u-h*direction).internal_force)/(2*h)
        np.testing.assert_allclose(response.stiffness@direction,fd,rtol=2e-8,atol=2e-10)

    def test_embedded_bar_rigid_rotation_has_zero_stress(self):
        bar=self.make_bar()
        rotation=np.array([[0.,0,1],[1,0,0],[0,1,0]])
        u=(self.coords@rotation.T-self.coords).ravel()
        result=bar.evaluate(u)
        np.testing.assert_allclose(result.internal_force,0,atol=3e-13)
        for p in result.integration_points:
            self.assertAlmostEqual(p['stretch'],1.,places=13)
            self.assertAlmostEqual(p['stress'],0.,places=10)


if __name__=='__main__':
    unittest.main()
