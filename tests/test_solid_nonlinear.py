"""Independent element/equilibrium/perfect-bond tests for nonlinear solids.

Uniform-stress loads and an elastic stiffness baseline are calculated from
affine barycentric gradients and a separate 27-point simplex integration.
These helpers do not invoke the production Tet10 geometry or stiffness code.
"""

import copy
from types import SimpleNamespace
import unittest

import numpy as np
from numpy.testing import assert_allclose
from scipy.optimize import brentq

from core.solver.solid_elements.embedded_reinforcement import (
    EmbeddedBarSegment, build_embedded_bars,
)
from core.solver.solid_elements.materials import (
    ConcreteDamage3D, J2Steel3D, LinearElastic3D, UniaxialElastic, UniaxialSteel,
)
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.nonlinear_solver import (
    NewtonOptions, NonlinearConvergenceError, NonlinearSolidSolver,
    _IncrementFailure,
)


EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))


def straight_tet(corners=None, scale=.2):
    if corners is None:
        corners = scale * np.array([[0, 0, 0], [1, 0, 0],
                                    [0, 1, 0], [0, 0, 1]], dtype=float)
    corners = np.asarray(corners, dtype=float)
    return np.vstack((corners, [(corners[a] + corners[b]) / 2 for a, b in EDGES]))


def independent_B(coords, barycentric):
    affine = np.column_stack((np.ones(4), coords[:4]))
    gradients_L = np.linalg.inv(affine)[1:, :].T
    L = np.asarray(barycentric)
    gradients = np.empty((10, 3))
    gradients[:4] = (4 * L[:, None] - 1) * gradients_L
    for k, (a, b) in enumerate(EDGES, 4):
        gradients[k] = 4 * (L[a] * gradients_L[b] + L[b] * gradients_L[a])
    B = np.zeros((6, 30))
    for a, (dx, dy, dz) in enumerate(gradients):
        block = np.array([[dx, 0, 0], [0, dy, 0], [0, 0, dz],
                          [dy, dx, 0], [0, dz, dy], [dz, 0, dx]])
        B[:, 3*a:3*a+3] = block
    return B


def independent_elastic_stiffness(coords, E, nu):
    # Direct isotropic elasticity, independent from the material implementation.
    G = E / (2 * (1 + nu))
    lam = E * nu / ((1 + nu) * (1 - 2 * nu))
    C = np.diag([2*G, 2*G, 2*G, G, G, G])
    C[:3, :3] += lam
    determinant = abs(np.linalg.det(coords[1:4] - coords[0]))
    xi, wi = np.polynomial.legendre.leggauss(3)
    xi, wi = (xi + 1) / 2, wi / 2
    stiffness = np.zeros((30, 30))
    for i, a in enumerate(xi):
        for j, b in enumerate(xi):
            for k, c in enumerate(xi):
                L = [a, (1-a)*b, (1-a)*(1-b)*c, (1-a)*(1-b)*(1-c)]
                weight = determinant * wi[i] * wi[j] * wi[k] * (1-a)**2 * (1-b)
                B = independent_B(coords, L)
                stiffness += B.T @ C @ B * weight
    return stiffness


def uniform_stress_force(coords, stress):
    volume = abs(np.linalg.det(coords[1:4] - coords[0])) / 6
    return independent_B(coords, [.25] * 4).T @ np.asarray(stress) * volume


def affine_displacement(coords, gradient, translation=None):
    return (coords @ np.asarray(gradient).T
            + (np.zeros(3) if translation is None else translation)).ravel()


def make_dm(material, coords=None, restrained=True, orphan=False):
    coords = straight_tet() if coords is None else coords
    nodes = [{"idx": i, "id": i+1, "coords": x.copy(), "restraints": [False]*3}
             for i, x in enumerate(coords)]
    if restrained:
        # Remove six rigid modes, while permitting exact diagonal affine strain.
        for node, component in [(0, 0), (0, 1), (0, 2), (1, 1), (1, 2), (2, 2)]:
            nodes[node]["restraints"][component] = True
    if orphan:
        nodes.append({"idx": 10, "id": 11, "coords": np.array([1., 1., 1.]),
                      "restraints": [False]*3})
    dofs = 3 * len(nodes)
    return SimpleNamespace(nodes=nodes, total_dofs=dofs,
                           elements=[{"id": 7, "node_indices": list(range(10)),
                                      "coords": coords.copy(), "material": material}],
                           raw={}, build_load_vector=lambda: np.zeros(dofs))


def strict_options(**overrides):
    data = dict(relative_force_tolerance=1e-10, absolute_force_tolerance=1e-9,
                relative_displacement_tolerance=1e-10,
                absolute_displacement_tolerance=1e-13,
                max_iterations=40, max_cutbacks=8)
    data.update(overrides)
    return NewtonOptions(**data)


def assert_equilibrium(test, solver, result, load, prescribed=None):
    fixed = solver._boundary_values(prescribed)
    free = np.ones(solver.total_dofs, dtype=bool)
    free[list(fixed)] = False
    _, force, _, _ = solver.assemble(result.displacements)
    residual = np.asarray(load) - force
    tolerance = result.steps[-1]["force_tolerance"]
    test.assertLessEqual(np.linalg.norm(residual[free]), tolerance)
    assert_allclose(result.reactions, force - load, rtol=1e-10, atol=1e-7)
    for step in result.steps:
        test.assertLessEqual(step["residual_norm"], step["force_tolerance"])
        if step["iterations"]:
            test.assertLessEqual(step["correction_norm"], step["displacement_tolerance"])


class NonlinearTet10ElementTests(unittest.TestCase):
    def test_elastic_tangent_and_internal_force_independent_integration(self):
        corners = np.array([[.03, -.01, .02], [.27, .02, -.03],
                            [-.02, .22, .04], [.01, .03, .26]])
        coords = straight_tet(corners)
        element = NonlinearTet10(coords, LinearElastic3D(31e9, .23))
        displacement = np.random.default_rng(103).normal(0, .0001, 30)
        baseline = independent_elastic_stiffness(coords, 31e9, .23)
        response = element.evaluate(displacement)
        assert_allclose(response.stiffness, baseline, rtol=2e-13, atol=1e-5)
        assert_allclose(response.internal_force, baseline @ displacement,
                        rtol=2e-13, atol=1e-7)

    def test_constant_strain_patch_and_principal_recovery(self):
        coords = straight_tet()
        E, nu = 30e9, .2
        gradient = np.array([[.001, .0004, -.0002],
                             [0, -.0003, .0001], [.0003, 0, .0002]])
        displacement = affine_displacement(coords, gradient, [.1, -.05, .03])
        element = NonlinearTet10(coords, LinearElastic3D(E, nu))
        response = element.evaluate(displacement)
        strain_tensor = (gradient + gradient.T) / 2
        exact_strain = [gradient[0, 0], gradient[1, 1], gradient[2, 2],
                        gradient[0, 1]+gradient[1, 0],
                        gradient[1, 2]+gradient[2, 1],
                        gradient[0, 2]+gradient[2, 0]]
        G, lam = E / (2*(1+nu)), E*nu / ((1+nu)*(1-2*nu))
        stress_tensor = 2*G*strain_tensor + lam*np.trace(strain_tensor)*np.eye(3)
        for point in response.integration_points:
            assert_allclose(point["strain"], exact_strain, atol=1e-15)
            # A large rigid translation cancels in B*u; the strain roundoff
            # allowance above maps through E to an absolute stress allowance.
            assert_allclose(point["principal_stresses"],
                            np.linalg.eigvalsh(stress_tensor)[::-1],
                            rtol=1e-12, atol=E*1e-15)
            assert_allclose(point["principal_strains"],
                            np.linalg.eigvalsh(strain_tensor)[::-1], atol=1e-15)
        element.commit(response)
        record = element.result_record(99)
        self.assertEqual(len(record["integration_points"]), 4)
        self.assertEqual(len(record["stress"]), 4)
        self.assertAlmostEqual(sum(record["integration_weights"]), .2**3/6, places=15)

    def test_trial_commit_independent_states_and_revert(self):
        coords = straight_tet()
        element = NonlinearTet10(coords, J2Steel3D(200e9, .3, 400e6, 2e9))
        u = affine_displacement(coords, np.diag([.008, -.003, -.003]))
        response = element.evaluate(u)
        self.assertTrue(all(state is None for state in element.committed_states))
        self.assertTrue(all(s["equivalent_plastic_strain"] > 0 for s in response.trial_states))
        element.commit(response)
        committed = copy.deepcopy(element.committed_states)
        element.evaluate(u * 5)
        element.revert()
        for old, new in zip(committed, element.committed_states):
            assert_allclose(old["plastic_strain"], new["plastic_strain"])
            self.assertEqual(old["equivalent_plastic_strain"], new["equivalent_plastic_strain"])
        response.trial_states[0]["plastic_strain"][0] += 1
        assert_allclose(element.committed_states[0]["plastic_strain"],
                        committed[0]["plastic_strain"])
        self.assertIsNot(element.committed_states[0]["plastic_strain"],
                         element.committed_states[1]["plastic_strain"])


class NonlinearSolidEquilibriumTests(unittest.TestCase):
    def test_newton_j2_uniaxial_stress_with_free_lateral_contraction(self):
        E, nu, fy, H, sigma = 200e9, .3, 400e6, 20e9, 500e6
        dm = make_dm(J2Steel3D(E, nu, fy, H))
        solver = NonlinearSolidSolver(dm, options=strict_options())
        load = uniform_stress_force(dm.elements[0]["coords"], [sigma, 0, 0, 0, 0, 0])
        result = solver.solve(load_vector=load, load_factors=[.4, .8, 1])
        alpha = (sigma - fy) / H
        strain = np.array([sigma/E + alpha, -nu*sigma/E - alpha/2,
                           -nu*sigma/E - alpha/2])
        exact = affine_displacement(dm.elements[0]["coords"], np.diag(strain))
        assert_allclose(result.displacements, exact, rtol=1e-8, atol=2e-11)
        for point in result.element_results[0]["integration_points"]:
            assert_allclose(point["stress"], [sigma, 0, 0, 0, 0, 0], atol=.1)
            self.assertAlmostEqual(point["state"]["equivalent_plastic_strain"], alpha, places=10)
        self.assertGreater(result.steps[-1]["iterations"], 0)
        assert_equilibrium(self, solver, result, load)

    def test_concrete_displacement_softening_unload_reload_lateral_equilibrium(self):
        E, nu, ft, Gf, maximum = 30e9, .2, 3e6, 100., .0003
        dm = make_dm(ConcreteDamage3D(E, nu, ft, 30e6, Gf, 12000), restrained=False)
        coords = dm.elements[0]["coords"]
        # Axial field prescribed; lateral contraction is solved, not imposed.
        prescribed = {3*i: maximum*x[0] for i, x in enumerate(coords)}
        prescribed.update({1: 0., 2: 0., 8: 0.})
        solver = NonlinearSolidSolver(dm, options=strict_options(max_iterations=60))
        factors = [.2, 1, .5, 1, 1.2]
        result = solver.solve(np.zeros(30), prescribed, factors)
        kappa = 0.
        h = solver.elements[0].kinematics.characteristic_length
        energy_scale = 1-2*nu**2/(1+nu)
        length = Gf / (h*ft*energy_scale) - ft/(2*E)
        mu, lam = E/(2*(1+nu)), E*nu/((1+nu)*(1-2*nu))
        for step in result.steps:
            epsilon = maximum*step["load_factor"]
            # Independent homogeneous lateral equilibrium for the energy split:
            # sigma_y=(1-dt)*lambda*(epsilon+2p)+2mu*p=0.
            # Damage is evaluated from W+, not the invalid old effective-stress
            # split's scalar exponential assumption at nonzero Poisson ratio.
            def branch(p):
                W = .5*lam*(epsilon+2*p)**2 + mu*epsilon**2
                equivalent = max(kappa, np.sqrt(2*W/(E*energy_scale)))
                remaining = (1. if equivalent <= ft/E else
                             ft/(E*equivalent)*np.exp(-(equivalent-ft/E)/length))
                return equivalent, remaining
            def lateral_residual(p):
                _, remaining = branch(p)
                return remaining*lam*(epsilon+2*p) + 2*mu*p
            p = brentq(lateral_residual, -1.001*nu*epsilon, 0,
                       xtol=1e-16, rtol=1e-12)
            kappa, remaining = branch(p)
            exact = affine_displacement(coords, np.diag([epsilon, p, p]))
            assert_allclose(step["displacements"], exact, atol=2e-10, rtol=2e-7)
            for point in step["element_results"][0]["integration_points"]:
                sigma = remaining*(lam*(epsilon+2*p)+2*mu*epsilon)
                assert_allclose(point["stress"], [sigma, 0, 0, 0, 0, 0], atol=.05)
                self.assertAlmostEqual(point["tensile_damage"], 1-remaining, places=8)
        target_steps = [next(s for s in result.steps if np.isclose(s["load_factor"], f))
                        for f in [.2, 1, .5]]
        self.assertGreater(target_steps[1]["element_results"][0]["tensile_damage"][0], 0)
        self.assertAlmostEqual(target_steps[2]["element_results"][0]["tensile_damage"][0],
                               target_steps[1]["element_results"][0]["tensile_damage"][0], places=10)
        assert_equilibrium(self, solver, result, np.zeros(30), prescribed)

    def test_load_control_above_concrete_peak_fails_without_trial_damage_commit(self):
        dm = make_dm(ConcreteDamage3D(30e9, .2, 3e6, 30e6, 100, 12000))
        solver = NonlinearSolidSolver(dm, options=strict_options(max_iterations=20, max_cutbacks=0))
        load = uniform_stress_force(dm.elements[0]["coords"], [1.5e6, 0, 0, 0, 0, 0])
        with self.assertRaises(NonlinearConvergenceError) as caught:
            solver.solve(load, load_factors=[1, 3])
        partial = caught.exception.partial_result
        self.assertIsNotNone(partial)
        self.assertFalse(partial.converged)
        self.assertEqual(partial.load_factor, 1)
        self.assertEqual(len(partial.steps), 1)
        self.assertTrue(solver.failed_attempts)
        for state in solver.elements[0].committed_states:
            self.assertAlmostEqual(state["kappa_t"], 1.5e6/30e9, places=12)
            self.assertEqual(state["tensile_damage"], 0)
        assert_equilibrium(self, solver, partial, load)

    def test_automatic_cutback_retries_and_commits_only_accepted_substeps(self):
        class LimitedIncrementSolver(NonlinearSolidSolver):
            def _increment(inner, initial, target, source, boundaries):
                old = inner.elements[0].committed_response
                current = 0. if old is None else old.integration_points[0]["stress"][0] / 500e6
                outcome = super(LimitedIncrementSolver, inner)._increment(initial, target, source, boundaries)
                # Force a rejection AFTER full trial integration/convergence.
                # This deterministically tests orchestration and state isolation.
                if abs(target-current) > .3000001:
                    raise _IncrementFailure("Independent test increment bound")
                return outcome
        dm = make_dm(J2Steel3D(200e9, .3, 400e6, 20e9))
        solver = LimitedIncrementSolver(dm, options=strict_options(max_cutbacks=4))
        load = uniform_stress_force(dm.elements[0]["coords"], [500e6, 0, 0, 0, 0, 0])
        result = solver.solve(load, load_factors=[1])
        assert_allclose([s["load_factor"] for s in result.steps], [.25, .5, .75, 1], atol=1e-12)
        self.assertEqual(len(solver.failed_attempts), 3)
        self.assertTrue(result.converged)
        for point in result.element_results[0]["integration_points"]:
            self.assertAlmostEqual(point["state"]["equivalent_plastic_strain"], .005, places=10)
        assert_equilibrium(self, solver, result, load)

    def test_callbacks_axial_preload_and_cyclic_actual_loads(self):
        E, nu = 30e9, .2
        dm = make_dm(LinearElastic3D(E, nu))
        coords = dm.elements[0]["coords"]
        def stress(t):
            if t <= 1:
                return np.array([0, -1e6*t, 0, 0, 0, 0])
            if t <= 2:
                return np.array([1e6*(t-1), -1e6, 0, 0, 0, 0])
            if t <= 3:
                return np.array([1e6*(3-t), -1e6, 0, 0, 0, 0])
            return np.array([-.5e6*(t-3), -1e6, 0, 0, 0, 0])
        load = lambda t: uniform_stress_force(coords, stress(t))
        solver = NonlinearSolidSolver(dm, options=strict_options())
        result = solver.solve(load, load_factors=[1, 2, 3, 4])
        self.assertEqual(len(result.steps), 4)
        for step in result.steps:
            sigma = stress(step["load_factor"])
            exact_strain = ((1+nu)*sigma[:3] - nu*np.sum(sigma[:3])) / E
            exact = affine_displacement(coords, np.diag(exact_strain))
            assert_allclose(step["displacements"], exact, atol=1e-13)
            assert_allclose(step["element_results"][0]["stress"],
                            np.tile(sigma, (4, 1)), atol=1e-5)
        assert_equilibrium(self, solver, result, load(4))

    def test_callbacks_must_start_at_zero_and_solver_restarts_virgin(self):
        dm = make_dm(J2Steel3D(200e9, .3, 400e6, 20e9))
        solver = NonlinearSolidSolver(dm, options=strict_options())
        coords = dm.elements[0]["coords"]
        load = uniform_stress_force(coords, [500e6, 0, 0, 0, 0, 0])
        with self.assertRaises(ValueError):
            solver.solve(lambda t: load, load_factors=[1])
        solver.solve(load, load_factors=[1])
        virgin_again = solver.solve(load * .1, load_factors=[1])
        self.assertEqual(virgin_again.element_results[0]["integration_points"][0]
                         ["state"]["equivalent_plastic_strain"], 0)
        exact = affine_displacement(coords, np.diag([50e6/200e9,
                                                    -.3*50e6/200e9, -.3*50e6/200e9]))
        assert_allclose(virgin_again.displacements, exact, atol=1e-12)

    def test_singular_free_orphan_dof_returns_explicit_failure(self):
        dm = make_dm(LinearElastic3D(30e9, .2), orphan=True)
        solver = NonlinearSolidSolver(dm, options=strict_options(max_cutbacks=0))
        load = np.zeros(33)
        load[-3] = 1
        with self.assertRaises(NonlinearConvergenceError) as caught:
            solver.solve(load, load_factors=[1])
        self.assertIsNone(caught.exception.partial_result)
        self.assertIn("Singular", str(caught.exception))
        self.assertTrue(all(s is None for s in solver.elements[0].committed_states))

    def test_global_consistent_tangent_fixed_committed_history_with_embedded_bar(self):
        dm = make_dm(J2Steel3D(200e9, .3, 400e6, 20e9), restrained=False)
        coords = dm.elements[0]["coords"]
        reinforcement = [{"start": [.02, .02, .02], "end": [.12, .02, .02],
                          "area": 1e-4, "host_element_id": 7,
                          "material": UniaxialSteel(200e9, 400e6, 2e9)}]
        solver = NonlinearSolidSolver(dm, options=strict_options(), reinforcement=reinforcement)
        A0 = np.array([[.004, .002, 0], [0, -.002, 0], [0, 0, -.001]])
        u0 = affine_displacement(coords, A0)
        solver.solve(np.zeros(30), dict(enumerate(u0)), [1])
        A1 = A0 + np.array([[.001, .001, 0], [0, -.0005, .0002], [0, 0, -.0005]])
        u1 = affine_displacement(coords, A1)
        old = copy.deepcopy(solver.elements[0].committed_states)
        old_bar = copy.deepcopy(solver.bars[0][1].committed_states)
        tangent, _, _, _ = solver.assemble(u1)
        derivative = np.zeros((30, 30))
        step = 1e-9
        for j in range(30):
            delta = np.zeros(30)
            delta[j] = step
            plus = solver.assemble(u1+delta)[1]
            minus = solver.assemble(u1-delta)[1]
            derivative[:, j] = (plus-minus)/(2*step)
        error = np.linalg.norm(tangent.toarray()-derivative)/np.linalg.norm(derivative)
        self.assertLess(error, 2e-7)
        assert_allclose(tangent.toarray(), derivative, rtol=2e-6, atol=5)
        for saved, actual in zip(old, solver.elements[0].committed_states):
            assert_allclose(saved["plastic_strain"], actual["plastic_strain"])
            self.assertEqual(saved["equivalent_plastic_strain"], actual["equivalent_plastic_strain"])
        self.assertEqual(old_bar, solver.bars[0][1].committed_states)


class EmbeddedReinforcementTests(unittest.TestCase):
    def test_oblique_perfect_bond_affine_strain_and_rigid_motion(self):
        coords = straight_tet()
        host = NonlinearTet10(coords, LinearElastic3D(30e9, .2))
        bar = EmbeddedBarSegment(host, [.02, .03, .02], [.11, .02, .04],
                                 1e-4, UniaxialElastic(200e9), bar_id="bar-a")
        A = np.array([[.001, .0004, -.0002], [0, -.0003, .0001], [.0003, 0, .0002]])
        translation = np.array([.1, -.05, .03])
        u = affine_displacement(coords, A, translation)
        exact_strain = float(bar.direction @ A @ bar.direction)
        response = bar.evaluate(u)
        for q, point in enumerate(response.integration_points):
            self.assertAlmostEqual(point["strain"], exact_strain, places=14)
            self.assertAlmostEqual(point["stress"], 200e9*exact_strain, places=3)
            interpolated = bar.shape_values[q] @ u.reshape(10, 3)
            assert_allclose(interpolated, A @ bar.positions[q] + translation, atol=1e-15)
        forces = response.internal_force.reshape(10, 3)
        assert_allclose(np.sum(forces, axis=0), 0, atol=1e-9)
        assert_allclose(np.sum(np.cross(coords, forces), axis=0), 0, atol=1e-9)

    def test_additive_rc_axial_virtual_work_analytical_benchmark(self):
        # A homogeneous prescribed-strain composite patch. This verifies
        # additive steel/concrete work; it is not an experimental RC benchmark.
        E, ft, Gf, maximum = 30e9, 3e6, 100., .006
        concrete = ConcreteDamage3D(E, 0, ft, 30e6, Gf, 12000)
        dm = make_dm(concrete, restrained=False)
        coords = dm.elements[0]["coords"]
        area, length = 1e-4, .1
        bar_E, bar_fy, bar_H = 200e9, 400e6, 2e9
        reinforcement = [{"id": "axial-steel", "host_element_id": 7,
                          "start": [.02, .02, .02], "end": [.12, .02, .02],
                          "area": area, "material": UniaxialSteel(bar_E, bar_fy, bar_H)}]
        prescribed = {3*i: maximum*x[0] for i, x in enumerate(coords)}
        prescribed.update({1: 0., 2: 0., 8: 0.})
        solver = NonlinearSolidSolver(dm, options=strict_options(), reinforcement=reinforcement)
        result = solver.solve(np.zeros(30), prescribed, [.01, .05, 1])
        volume = abs(np.linalg.det(coords[1:4]-coords[0]))/6
        h = solver.elements[0].kinematics.characteristic_length
        softening_length = Gf/(h*ft) - ft/(2*E)
        for step in result.steps:
            epsilon = maximum * step["load_factor"]
            sigma_c = E*epsilon if epsilon <= ft/E else ft*np.exp(-(epsilon-ft/E)/softening_length)
            sigma_s = bar_E*epsilon if epsilon <= bar_fy/bar_E else (
                bar_fy + bar_E*bar_H/(bar_E+bar_H)*(epsilon-bar_fy/bar_E))
            measured_work_conjugate = np.dot(step["reactions"], step["displacements"])/epsilon
            expected_work_conjugate = sigma_c*volume + sigma_s*area*length
            self.assertAlmostEqual(measured_work_conjugate/expected_work_conjugate, 1, places=9)
            for point in step["reinforcement_results"][0]["integration_points"]:
                self.assertAlmostEqual(point["strain"], epsilon, places=14)
                self.assertAlmostEqual(point["stress"]/sigma_s, 1, places=12)
        assert_equilibrium(self, solver, result, np.zeros(30), prescribed)

    def adjacent_hosts(self):
        left = straight_tet(np.array([[0, 0, 0], [-1, 0, 0], [0, 1, 0], [0, 0, 1]]))
        right = straight_tet(np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]))
        return [NonlinearTet10(left, LinearElastic3D(1e9, .2)),
                NonlinearTet10(right, LinearElastic3D(1e9, .2))]

    def definition(self, start, end):
        return {"id": "mesh-bar", "start": start, "end": end, "area": .001,
                "material": UniaxialElastic(200e9)}

    def test_bar_crossing_two_hosts_has_complete_nonoverlapping_coverage(self):
        hosts = self.adjacent_hosts()
        bars = build_embedded_bars([self.definition([-.5, .1, .1], [.5, .1, .1])], hosts, [10, 20])
        self.assertEqual(len(bars), 2)
        self.assertEqual([index for index, bar in bars], [0, 1])
        self.assertAlmostEqual(sum(bar.length for _, bar in bars), 1, places=12)
        assert_allclose(bars[0][1].end, bars[1][1].start, atol=1e-12)
        for index, bar in bars:
            u = affine_displacement(hosts[index].kinematics.coords, np.diag([.001, 0, 0]))
            for point in bar.evaluate(u).integration_points:
                self.assertAlmostEqual(point["strain"], .001, places=14)

    def test_shared_face_bar_is_integrated_once(self):
        hosts = self.adjacent_hosts()
        bars = build_embedded_bars([self.definition([0, .1, .1], [0, .5, .1])], hosts, [10, 20])
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0][0], 0)
        self.assertAlmostEqual(bars[0][1].length, .4, places=12)

    def test_outside_bar_interval_and_unknown_host_rejected(self):
        hosts = self.adjacent_hosts()
        with self.assertRaisesRegex(ValueError, "outside"):
            build_embedded_bars([self.definition([-1.1, .1, .1], [.5, .1, .1])], hosts, [10, 20])
        definition = self.definition([-.5, .1, .1], [-.2, .1, .1])
        definition["host_element_id"] = 99
        with self.assertRaisesRegex(ValueError, "Unknown"):
            build_embedded_bars([definition], hosts, [10, 20])

    def test_bar_material_dictionary_selector(self):
        host = NonlinearTet10(straight_tet(), LinearElastic3D(30e9, .2))
        for material in [{"model": "elastic", "E": 200e9},
                         {"model": "steel", "E": 200e9, "fy": 400e6, "H": 2e9}]:
            definition = self.definition([.02, .02, .02], [.12, .02, .02])
            definition["material"] = material
            definition["host_element_id"] = 7
            bars = build_embedded_bars([definition], [host], [7])
            self.assertEqual(len(bars), 1)
            self.assertTrue(hasattr(bars[0][1].material, "integrate_scalar"))

    def test_ambiguous_interior_overlap_and_zero_length_bar_rejected(self):
        host = NonlinearTet10(straight_tet(), LinearElastic3D(30e9, .2))
        duplicate = NonlinearTet10(straight_tet(), LinearElastic3D(30e9, .2))
        definition = self.definition([.02, .02, .02], [.12, .02, .02])
        with self.assertRaisesRegex(ValueError, "overlap"):
            build_embedded_bars([definition], [host, duplicate], [7, 8])
        zero = self.definition([.02, .02, .02], [.02, .02, .02])
        with self.assertRaises(ValueError):
            build_embedded_bars([zero], [host], [7])


if __name__ == "__main__":
    unittest.main()
