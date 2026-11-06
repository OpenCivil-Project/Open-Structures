"""Independent geometry, integration, elastic and locking checks for Tet10."""

import itertools
import math
import unittest
import numpy as np
from numpy.testing import assert_allclose

from core.solver.solid_elements.tet10 import (
    EDGES, NATURAL_NODES, Tet10Kinematics, shape_functions,
    shape_gradients, tetrahedron_quadrature)
from core.solver.solid_elements.solid_element_library import (
    get_tet10_stiffness_matrix, get_tet10_stiffness_matrix_batch, _build_C_batch)


def tetrahedron(corners=None):
    if corners is None:
        corners = np.array(((0.,0.,0.), (1.,0.,0.), (0.,1.,0.), (0.,0.,1.)))
    corners = np.asarray(corners, dtype=float)
    return np.vstack((corners, [(corners[i]+corners[j])/2 for i,j in EDGES]))


def elasticity(E, nu):
    """Independent tensor Hooke law used for analytical patch stresses."""
    def stress(strain):
        tensor = np.array(((strain[0],strain[3]/2,strain[5]/2),
                           (strain[3]/2,strain[1],strain[4]/2),
                           (strain[5]/2,strain[4]/2,strain[2])))
        mu = E/(2*(1+nu)); bulk = E/(3*(1-2*nu))
        sigma = 2*mu*(tensor-np.trace(tensor)/3*np.eye(3))+bulk*np.trace(tensor)*np.eye(3)
        return sigma[np.array((0,1,2,0,1,0)),np.array((0,1,2,1,2,2))]
    return stress


def polynomial_reference_stiffness(coords, E, nu):
    """Independent physical-polynomial interpolation (straight tetra only).

    A ten-term Cartesian polynomial Vandermonde, rather than the production
    barycentric derivatives or Jacobian, obtains the Cartesian B matrices.
    """
    def terms(x,y,z):
        return (1,x,y,z,x*x,y*y,z*z,x*y,y*z,x*z)
    inverse = np.linalg.inv(np.array([terms(*p) for p in coords]))
    D = np.stack([elasticity(E,nu)(np.eye(6)[i]) for i in range(6)],axis=1)
    a=(5+3*np.sqrt(5))/20; b=(5-np.sqrt(5))/20
    volume=abs(np.linalg.det(coords[1:4]-coords[0]))/6
    K=np.zeros((30,30))
    for bary in ((a,b,b,b),(b,a,b,b),(b,b,a,b),(b,b,b,a)):
        x,y,z=np.asarray(bary) @ coords[:4]
        d=np.array(((0,1,0,0,2*x,0,0,y,0,z),
                    (0,0,1,0,0,2*y,0,x,z,0),
                    (0,0,0,1,0,0,2*z,0,y,x))) @ inverse
        B=np.zeros((6,30))
        for i in range(10):
            dx,dy,dz=d[:,i]; j=3*i
            B[:,j:j+3]=((dx,0,0),(0,dy,0),(0,0,dz),
                          (dy,dx,0),(0,dz,dy),(dz,0,dx))
        K += B.T @ D @ B * volume/4
    return K


class Tet10GeometryTests(unittest.TestCase):
    def test_nodal_interpolation_and_partition(self):
        assert_allclose(np.stack([shape_functions(p) for p in NATURAL_NODES]), np.eye(10),atol=1e-15)
        rng=np.random.default_rng(104)
        for L in rng.dirichlet(np.ones(4),size=25):
            self.assertAlmostEqual(shape_functions(L[:3]).sum(),1.,places=14)
            assert_allclose(shape_gradients(L[:3]).sum(axis=1),0,atol=1e-14)

    def test_shape_gradients_against_independent_differencing(self):
        point=np.array((.13,.24,.31)); h=1e-6
        reference=np.stack([(shape_functions(point+h*e)-shape_functions(point-h*e))/(2*h)
                            for e in np.eye(3)])
        assert_allclose(shape_gradients(point),reference,rtol=1e-9,atol=1e-10)

    def test_positive_quadrature_exact_monomials(self):
        for rule,degree in (("four",2),("duffy3",3),("duffy4",5)):
            points,weights=tetrahedron_quadrature(rule)
            self.assertTrue(np.all(weights>0))
            for a,b,c in itertools.product(range(degree+1),repeat=3):
                if a+b+c>degree:
                    continue
                exact=math.factorial(a)*math.factorial(b)*math.factorial(c)/math.factorial(a+b+c+3)
                calculated=weights @ (points[:,0]**a*points[:,1]**b*points[:,2]**c)
                self.assertAlmostEqual(calculated,exact,places=14,msg=f"{rule}: {a,b,c}")

    def test_constant_affine_patch_on_distorted_element(self):
        coords=tetrahedron(((.2,-.1,.5),(1.8,.3,.2),(.5,1.3,.9),(-.2,.3,1.6)))
        gradient=np.array(((.013,.004,-.005),(.007,-.002,.009),(-.004,.003,.006)))
        displacement=(coords @ gradient.T + (.12,-.2,.05)).ravel()
        expected=np.array((gradient[0,0],gradient[1,1],gradient[2,2],
                           gradient[0,1]+gradient[1,0],gradient[1,2]+gradient[2,1],
                           gradient[0,2]+gradient[2,0]))
        geometry=Tet10Kinematics(coords)
        assert_allclose(geometry.B_matrices @ displacement,np.tile(expected,(4,1)),atol=1e-15)
        stress=np.stack([elasticity(32e9,.21)(s) for s in geometry.B_matrices @ displacement])
        assert_allclose(stress,np.tile(elasticity(32e9,.21)(expected),(4,1)),rtol=1e-13,atol=1e-6)

    def test_curved_patch_and_inverse_mapping(self):
        coords=tetrahedron(); coords[4]+=(0,.07,.02); coords[8]+=(.04,.01,-.02)
        geometry=Tet10Kinematics(coords,"duffy4")
        gradient=np.array(((.01,.02,.03),(.04,-.01,.02),(.01,.01,.03)))
        u=(coords @ gradient.T).ravel()
        expected=(.01,-.01,.03,.06,.03,.04)
        assert_allclose(geometry.B_matrices @ u,np.tile(expected,(64,1)),atol=1e-15)
        for natural in ((.2,.3,.1),(.4,.1,.2),(.25,.25,.25)):
            physical=shape_functions(natural) @ coords
            assert_allclose(geometry.natural_coordinates(physical),natural,atol=1e-10)
            _,B,_=geometry.evaluate(natural)
            finite_grad=np.empty((3,10)); h=1e-6
            for j in range(3):
                e=np.eye(3)[j]
                plus=shape_functions(geometry.natural_coordinates(physical+h*e))
                minus=shape_functions(geometry.natural_coordinates(physical-h*e))
                finite_grad[j]=(plus-minus)/(2*h)
            assert_allclose(B[0,0::3],finite_grad[0],rtol=1e-7,atol=1e-8)
            assert_allclose(B[1,1::3],finite_grad[1],rtol=1e-7,atol=1e-8)
            assert_allclose(B[2,2::3],finite_grad[2],rtol=1e-7,atol=1e-8)

    def test_curved_volume_is_integrated_not_corner_volume(self):
        coords=tetrahedron(); coords[4]+=(0,.08,.03)
        geometry=Tet10Kinematics(coords,"duffy4")
        self.assertGreater(abs(geometry.volume-1/6),1e-3)
        assert_allclose(geometry.volume,geometry.weights.sum(),rtol=1e-14)

    def test_orientation_reversal_is_valid(self):
        coords=tetrahedron()
        positive=Tet10Kinematics(coords)
        reverse=coords.copy(); reverse[:,0]*=-1
        negative=Tet10Kinematics(reverse)
        self.assertEqual(positive.orientation,-negative.orientation)
        self.assertAlmostEqual(positive.volume,negative.volume,places=14)

    def test_singular_and_hidden_boundary_fold_rejected(self):
        coords=tetrahedron(); coords[:,2]=0
        with self.assertRaisesRegex(ValueError,"singular|folded"):
            Tet10Kinematics(coords)
        # Moving edge 01 midpoint toward corner 1 inverts the Jacobian near
        # corner 0, while all four interior integration determinants still
        # have a common orientation. A four-point-only check misses this fold.
        coords=tetrahedron(); coords[4]=(1.,0.,0.)
        gradients=np.stack([shape_gradients(p) for p in tetrahedron_quadrature()[0]])
        determinants=np.linalg.det(gradients @ coords)
        self.assertTrue(np.all(determinants<0))
        with self.assertRaisesRegex(ValueError,"singular|folded"):
            Tet10Kinematics(coords)

    def test_inverse_mapping_rejects_outside_point(self):
        geometry=Tet10Kinematics(tetrahedron())
        with self.assertRaisesRegex(ValueError,"outside"):
            geometry.natural_coordinates((2.,2.,2.))

    def test_consistent_body_force_and_moments(self):
        coords=tetrahedron(); geometry=Tet10Kinematics(coords)
        force=np.array((3.,-7.,11.)); nodal=geometry.body_force(force).reshape(10,3)
        expected_weights=np.r_[np.full(4,-1/20),np.full(6,1/5)]/6
        assert_allclose(nodal,expected_weights[:,None]*force,atol=1e-14)
        assert_allclose(nodal.sum(axis=0),force/6,atol=1e-14)
        assert_allclose(np.cross(coords,nodal).sum(axis=0),np.cross((.25,.25,.25),force)/6,atol=1e-14)


class Tet10ElasticTests(unittest.TestCase):
    def test_stiffness_independent_cartesian_polynomial_reference(self):
        coords=tetrahedron(((.1,.2,-.1),(1.3,.4,.1),(.3,1.5,.2),(-.3,.2,1.1)))
        actual,volume=get_tet10_stiffness_matrix(210e9,.29,coords)
        expected=polynomial_reference_stiffness(coords,210e9,.29)
        assert_allclose(actual,expected,rtol=3e-13,atol=5e-4)
        self.assertAlmostEqual(volume,abs(np.linalg.det(coords[1:4]-coords[0]))/6,places=14)

    def test_batch_single_and_empty_consistency(self):
        coords=np.stack((tetrahedron(),tetrahedron()*1.3))
        coords[1,4]+=(0,.02,.01)
        batch,volumes=get_tet10_stiffness_matrix_batch((20e9,30e9),(.2,.3),coords)
        for i in range(2):
            single,volume=get_tet10_stiffness_matrix((20e9,30e9)[i],(.2,.3)[i],coords[i])
            assert_allclose(batch[i],single,rtol=1e-13,atol=1e-5)
            self.assertAlmostEqual(volumes[i],volume,places=14)
        K,V=get_tet10_stiffness_matrix_batch(1,.2,np.empty((0,10,3)))
        self.assertEqual(K.shape,(0,30,30)); self.assertEqual(V.shape,(0,))

    def test_symmetry_rigid_modes_and_positive_energy(self):
        coords=tetrahedron(); K,_=get_tet10_stiffness_matrix(30e9,.2,coords)
        assert_allclose(K,K.T,atol=3e-6)
        for axis in np.eye(3):
            translation=np.tile(axis,(10,1)).ravel()
            rotation=np.cross(np.tile(axis,(10,1)),coords).ravel()
            assert_allclose(K @ translation,0,atol=1e-5)
            assert_allclose(K @ rotation,0,atol=1e-5)
        eigenvalues=np.linalg.eigvalsh(K)
        self.assertEqual(np.count_nonzero(eigenvalues>eigenvalues[-1]*1e-10),24)
        self.assertGreaterEqual(eigenvalues[0],-eigenvalues[-1]*1e-13)

    def test_pure_bending_has_no_spurious_shear_at_high_poisson_ratio(self):
        coords=tetrahedron(); E=30e9; curvature=.002; neutral=.25
        for nu in (.2,.4999):
            x,y,z=coords.T
            displacement=np.column_stack((-curvature*x*(y-neutral),
                curvature*x*x/2+nu*curvature*((y-neutral)**2-z*z)/2,
                nu*curvature*z*(y-neutral))).ravel()
            geometry=Tet10Kinematics(coords)
            strain=geometry.B_matrices @ displacement
            assert_allclose(strain[:,3:],0,atol=2e-18)
            stress=np.stack([elasticity(E,nu)(eps) for eps in strain])
            assert_allclose(stress[:,1:],0,atol=1e-5)
            K,_=get_tet10_stiffness_matrix(E,nu,coords)
            exact_energy=.5*E*curvature**2*(1/6)*(3/80)
            self.assertAlmostEqual(displacement @ K @ displacement/2/exact_energy,1,places=10)

    def test_near_incompressible_hydrostatic_response(self):
        E=3e7; nu=.4999; coords=tetrahedron(); geometry=Tet10Kinematics(coords)
        epsilon=1e-6; u=(coords*epsilon).ravel()
        D=_build_C_batch(np.array([E]),np.array([nu]))[0]
        expected=E/(3*(1-2*nu))*3*epsilon
        stress=np.einsum("ij,pj->pi",D,geometry.B_matrices @ u)
        assert_allclose(stress[:,:3],expected,rtol=1e-12)
        assert_allclose(stress[:,3:],0,atol=1e-9)

    def test_mean_dilation_bbar_would_introduce_hourglass_modes(self):
        geometry=Tet10Kinematics(tetrahedron()); B=geometry.B_matrices.copy()
        dilation=B[:,:3,:].sum(axis=1)
        average=np.einsum("p,pi->i",geometry.weights,dilation)/geometry.volume
        B[:,:3,:]+=(average-dilation)[:,None,:]/3
        D=_build_C_batch(np.array([1.]),np.array([.49]))[0]
        reduced=np.einsum("pai,ab,pbj,p->ij",B,D,B,geometry.weights)
        full,_=get_tet10_stiffness_matrix(1,.49,tetrahedron())
        self.assertEqual(np.linalg.matrix_rank(full,tol=np.linalg.norm(full)*1e-11),24)
        self.assertLessEqual(np.linalg.matrix_rank(reduced,tol=np.linalg.norm(reduced)*1e-11),21)

    def test_invalid_elastic_parameters_rejected(self):
        for E,nu in ((0,.2),(-1,.2),(1,.5),(1,-1),(float("nan"),.2),(1,float("inf"))):
            with self.assertRaises(ValueError):
                get_tet10_stiffness_matrix(E,nu,tetrahedron())


if __name__ == "__main__":
    unittest.main()
