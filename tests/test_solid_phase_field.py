"""Independent spatial AT1 phase, equilibrium and irreversibility benchmarks."""

from copy import deepcopy
import math
from types import SimpleNamespace
import unittest

import numpy as np
from numpy.testing import assert_allclose
from scipy.sparse import csc_matrix

from core.solver.solid_elements.nonlinear_solver import NewtonOptions, NonlinearConvergenceError, _IncrementFailure
from core.solver.solid_elements.phase_field_material import PhaseFieldMaterial3D
from core.solver.solid_elements.phase_field_solver import (
    PhaseFieldOptions, PhaseFieldSolidSolver, solve_phase_box_qp,
)
from solid_test_support import block_mesh, surface_load


def single_tetrahedron():
    corners = np.array([[.2, 0., 0.], [0., .2, 0.], [0., 0., .2], [0., 0., 0.]])
    edges = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
    coords = np.vstack((corners, [(corners[a]+corners[b])/2 for a, b in edges]))
    dm = SimpleNamespace(nodes=[dict(id=i+1, idx=i, coords=p, restraints=[False]*6)
                                for i, p in enumerate(coords)],
                         elements=[dict(id=1, node_indices=list(range(10)), coords=coords,
                                        material={"E": 1e6, "nu": 0.})], total_dofs=30, raw={"nodes": []})
    dm.build_load_vector = lambda: np.zeros(30)
    return dm


def homogeneous_setup():
    material = PhaseFieldMaterial3D(1e6, 0., 1., .5, 1e-6)
    dm = block_mesh(lengths=(.2, .1, .1), material={"E": 1e6, "nu": 0.})
    prescribed = {}
    for node in dm.nodes:
        if node["coords"][0] == 0:
            prescribed[3*node["idx"]] = 0.
    origin = next(n["idx"] for n in dm.nodes if np.all(n["coords"] == 0))
    prescribed[3*origin+1] = prescribed[3*origin+2] = 0.
    extra = next(n["idx"] for n in dm.nodes if np.array_equal(n["coords"], [0., .1, 0.]))
    prescribed[3*extra+2] = 0.
    reference = surface_load(dm, lambda p: p[0] == .2, lambda p: [1., 0., 0.])
    control = reference/float(reference[0::3].sum())
    return dm, material, prescribed, reference, control


class SpatialPhaseFieldTests(unittest.TestCase):
    def test_seeded_dc_baseline_is_phase_equilibrated_before_any_increment_commit(self):
        class RejectFirstIncrement(PhaseFieldSolidSolver):
            def _displacement_increment(self, *args, **kwargs):
                raise _IncrementFailure("Independent probe immediately after baseline acceptance")
        dm = single_tetrahedron()
        material = PhaseFieldMaterial3D(1e6, 0., 1., .5)
        solver = RejectFirstIncrement(dm, material, initial_phase={0: 1.},
            options=NewtonOptions(max_cutbacks=0))
        reference = np.zeros(30)
        reference[0] = 1.
        held = {i: 0. for i in range(1, 30)}
        with self.assertRaises(NonlinearConvergenceError) as failure:
            solver.solve_displacement_control(reference, reference, .0001,
                prescribed_displacements=held, load_factors=[1.])
        self.assertIsNotNone(failure.exception.partial_result)
        # Independently solve the zero-strain AT1 Hessian on this 0.2m tetra:
        # A=alpha*[I,-1;-1^T,3], b=-alpha*0.02*ones, d0=1 gives this
        # interior free solution. The unrelaxed seed [1,0,0,0] is not KKT.
        assert_allclose(solver.phase_committed, [1., .92, .92, .94], rtol=0, atol=2e-10)
        assert_allclose(solver.phase_trial, solver.phase_committed, rtol=0, atol=0)
        self.assertEqual(failure.exception.partial_result.steps, [])

    def test_fully_fractured_constant_phase_preserves_bound_at_every_point(self):
        dm = single_tetrahedron()
        for rule in ("keast14", "duffy5"):
            solver = PhaseFieldSolidSolver(dm, PhaseFieldMaterial3D(1e6, 0., 1., .5),
                quadrature=rule, initial_phase=[1.]*4)
            response = solver.assemble(np.zeros(30))[2][0]
            self.assertEqual([p["phase"] for p in response.integration_points], [1.]*len(response.integration_points))

    def test_total_lagrangian_fixed_spatial_phase_force_tangent_from_potential(self):
        dm = single_tetrahedron()
        material = PhaseFieldMaterial3D(1e6, .2, 1., .5)
        solver = PhaseFieldSolidSolver(dm, material, formulation="total_lagrangian")
        solver.phase_trial = np.array([.15, .65, .45, .25])
        gradient = np.array([[.03, .01, -.005], [-.01, .02, .007], [.006, -.004, -.015]])
        coords = dm.elements[0]["coords"]
        displacement = (coords @ gradient.T+np.array([.01, -.02, .003])).ravel()
        K, force, responses, _ = solver.assemble(displacement)
        h = 1e-7
        finite_tangent = np.zeros((30, 30))
        finite_force = np.zeros(30)
        for j in range(30):
            delta = np.eye(30)[j]*h
            _, plus_force, plus, _ = solver.assemble(displacement+delta)
            _, minus_force, minus, _ = solver.assemble(displacement-delta)
            finite_tangent[:, j] = (plus_force-minus_force)/(2*h)
            plus_energy = sum(p["stored_energy"]*p["weight"] for p in plus[0].integration_points)
            minus_energy = sum(p["stored_energy"]*p["weight"] for p in minus[0].integration_points)
            finite_force[j] = (plus_energy-minus_energy)/(2*h)
        assert_allclose(force, finite_force, rtol=2e-6, atol=2e-7)
        assert_allclose(K.toarray(), finite_tangent, rtol=3e-6, atol=.003)
        assert_allclose(K.toarray(), K.toarray().T, rtol=2e-13, atol=1e-8)
        self.assertEqual(responses[0].integration_points[0]["strain_measure"], "green_lagrange")

    def test_total_lagrangian_quadrature_against_exact_degree_six_potential(self):
        dm = single_tetrahedron()
        material = PhaseFieldMaterial3D(1e6, 0., 1., .5, 1e-6)
        coords = dm.elements[0]["coords"]
        linear = np.array([.02, .03, .01])
        quadratic = np.array([.3, .2, .1])
        displacement = (coords*linear+coords**2*quadratic).ravel()
        def multiply(left, right):
            result = {}
            for a, x in left.items():
                for b, y in right.items():
                    exponent = tuple(i+j for i, j in zip(a, b))
                    result[exponent] = result.get(exponent, 0.)+x*y
            return result
        one_minus_phase = {(0, 0, 0): .8, (1, 0, 0): -.5, (0, 1, 0): -1., (0, 0, 1): -.2}
        g = {a: (1-material.residual_stiffness)*v for a, v in multiply(one_minus_phase, one_minus_phase).items()}
        g[(0, 0, 0)] += material.residual_stiffness
        W = {}
        for axis, (a, b) in enumerate(zip(linear, quadratic)):
            first = tuple(int(i == axis) for i in range(3))
            second = tuple(2*int(i == axis) for i in range(3))
            green = {(0, 0, 0): ((1+a)**2-1)/2, first: 2*b*(1+a), second: 2*b*b}
            for exponent, value in multiply(green, green).items():
                W[exponent] = W.get(exponent, 0.)+material.E*value/2
        potential = multiply(g, W)
        exact = sum(value*.2**(sum(exponent)+3)*math.prod(math.factorial(e) for e in exponent)
                    /math.factorial(sum(exponent)+3) for exponent, value in potential.items())
        energies = {}
        for rule in ("keast14", "duffy5", "duffy6"):
            solver = PhaseFieldSolidSolver(dm, material, quadrature=rule, formulation="total_lagrangian")
            solver.phase_trial = .2+coords[:4] @ np.array([.5, 1., .2])
            responses = solver.assemble(displacement)[2]
            energies[rule] = sum(p["stored_energy"]*p["weight"] for p in responses[0].integration_points)
        assert_allclose([energies["duffy5"], energies["duffy6"]], exact, rtol=3e-13, atol=1e-12)
        self.assertLess(abs(energies["keast14"]-exact)/exact, 1e-4)
        self.assertGreater(abs(energies["keast14"]-exact), abs(energies["duffy5"]-exact)*100)
        print(f"TL phase quadrature: exact potential {exact:.12g} J; "
              f"Keast14 relative error {abs(energies['keast14']-exact)/exact:.12g}; "
              f"Duffy5 relative error {abs(energies['duffy5']-exact)/exact:.12g}")

    def test_convex_box_qp_independent_active_bound_solution_and_kkt(self):
        A = csc_matrix([[2., -1., 0.], [-1., 2., -1.], [0., -1., 2.]])
        b = np.array([-.7, 1.8, .1])
        lower = np.array([.2, 0., .4])
        phase, info = solve_phase_box_qp(A, b, lower)
        # Solution lower-active d0=.2, upper-active d1=1, d2=(.1+1)/2.
        assert_allclose(phase, [.2, 1., .55], rtol=0, atol=1e-10)
        gradient = A @ phase-b
        self.assertGreaterEqual(gradient[0], 0.)
        self.assertLessEqual(gradient[1], 0.)
        self.assertLess(abs(gradient[2]), 1e-10)
        self.assertLessEqual(info["kkt_norm"], info["kkt_tolerance"])

    def test_homogeneous_at1_onset_and_displacement_control_post_peak_analytical_curve(self):
        dm, material, held, reference, control = homogeneous_setup()
        solver = PhaseFieldSolidSolver(dm, material)
        critical = np.sqrt(3*material.Gc/(8*material.E*material.length_scale*(1-material.residual_stiffness)))
        target_strain = 1.8*critical
        result = solver.solve_displacement_control(reference, control, .2*target_strain,
            load_factors=[.5/1.8, 1/1.8, 1.3/1.8, 1.], prescribed_displacements=held)
        self.assertTrue(result.converged)
        for step in result.steps:
            strain = step["control_displacement"]/.2
            phase = max(0., 1-critical**2/strain**2)
            g = (1-material.residual_stiffness)*(1-phase)**2+material.residual_stiffness
            assert_allclose(step["phase_values"], phase, rtol=0, atol=3e-8)
            assert_allclose(step["load_factor"], g*material.E*strain, rtol=3e-7, atol=1e-6)
            self.assertLessEqual(step["phase_kkt_norm"], step["phase_kkt_tolerance"])
            self.assertLessEqual(step["residual_norm"], step["force_tolerance"])
            self.assertLessEqual(abs(step["control_residual"]), step["control_tolerance"])
        self.assertGreater(result.steps[1]["load_factor"], result.steps[-1]["load_factor"])

    def test_irreversible_unload_compression_closure_and_checkpoint_reload(self):
        dm, material, held, reference, control = homogeneous_setup()
        solver = PhaseFieldSolidSolver(dm, material)
        critical = np.sqrt(3*material.Gc/(8*material.E*material.length_scale*(1-material.residual_stiffness)))
        opening = solver.solve_displacement_control(reference, control, .2*1.5*critical,
            load_factors=[.5, 1.], prescribed_displacements=held)
        checkpoint = solver.capture_state()
        phase = solver.phase_committed.copy()
        closure = solver.solve_displacement_control(reference, control, -.2*.5*critical,
            load_factors=[.5, 1.], prescribed_displacements=held, initial_result=opening)
        assert_allclose(solver.phase_committed, phase, rtol=0, atol=1e-12)
        total_force = sum(closure.external_loads[0::3])
        assert_allclose(total_force, -.5*critical*material.E*.01, rtol=3e-7, atol=1e-6)
        independent = PhaseFieldSolidSolver(dm, material)
        reload = independent.solve_displacement_control(reference, control, .2*1.5*critical,
            load_factors=[1.], prescribed_displacements=held, initial_state=checkpoint)
        assert_allclose(reload.displacements, opening.displacements, rtol=2e-8, atol=1e-11)
        assert_allclose(independent.phase_committed, phase, rtol=0, atol=1e-12)
        for record in reload.element_results:
            self.assertEqual(len(record["phase_field"]["corner_indices"]), 4)
            self.assertEqual(len(record["phase_field"]["corner_values"]), 4)

    def test_invalid_shared_corner_checkpoint_restores_accepted_phase_and_histories(self):
        dm, material, held, reference, control = homogeneous_setup()
        solver = PhaseFieldSolidSolver(dm, material)
        accepted = solver.solve_displacement_control(reference, control, .0001,
            load_factors=[1.], prescribed_displacements=held)
        checkpoint = solver.capture_state()
        original_phase = solver.phase_committed.copy()
        original_states = deepcopy([e.committed_states for e in solver.elements])
        # One integration point carries a corner field inconsistent with its
        # neighbour. The persisted history must never partly replace a valid run.
        checkpoint["element_states"][0][0]["phase_corner_values"][0] = .5
        with self.assertRaisesRegex(ValueError, "inconsistent across shared corners"):
            solver.solve_displacement_control(reference, control, .0002,
                load_factors=[1.], prescribed_displacements=held, initial_state=checkpoint)
        self.assertIs(solver.result, accepted)
        assert_allclose(solver.phase_committed, original_phase, rtol=0, atol=0)
        self.assertEqual([e.committed_states for e in solver.elements], original_states)

    def test_failed_coupled_iteration_rolls_back_phase_and_embedded_steel(self):
        dm = block_mesh(lengths=(.2, .1, .1))
        material = PhaseFieldMaterial3D(1e6, 0., 1., .5, 1e-6)
        bars = [{"id": "actual-steel", "start": [0., .035, .045], "end": [.2, .035, .045],
                 "area": 1e-4, "material": {"model": "steel", "E": 2e6, "fy": 2000., "H": 10000.}}]
        solver = PhaseFieldSolidSolver(dm, material, reinforcement=bars,
            options=NewtonOptions(max_cutbacks=0), phase_options=PhaseFieldOptions(max_alternations=1))
        prescribed = {3*n["idx"]+j: (.002*n["coords"][0] if j == 0 else 0.)
                      for n in dm.nodes for j in range(3)}
        with self.assertRaises(NonlinearConvergenceError):
            solver.solve(np.zeros(dm.total_dofs), prescribed, [1.])
        assert_allclose(solver.phase_committed, np.zeros(len(solver.phase_node_indices)), rtol=0, atol=0)
        assert_allclose(solver.phase_trial, solver.phase_committed, rtol=0, atol=0)
        self.assertTrue(all(state is None for _, bar in solver.bars for state in bar.committed_states))
        self.assertTrue(all(state is None for element in solver.elements for state in element.committed_states))

    def test_stationary_at1_crack_profile_surface_energy_and_mesh_convergence(self):
        Gc, length = 100., .1
        errors = []
        for divisions in (8, 16, 32):
            dm = block_mesh((divisions, 1, 1), lengths=(4*length, .01, .01))
            material = PhaseFieldMaterial3D(30e9, 0., Gc, length)
            solver = PhaseFieldSolidSolver(dm, material)
            # Exact AT1 stationary profile d=(1-|x|/(2*l))_+^2 has unit
            # crack-surface density after normalization cw=8/3. Piecewise
            # linear interpolation yields analytical error 1/(2*n^2).
            values = np.array([(1-abs(dm.nodes[i]["coords"][0]-2*length)/(2*length))**2
                               for i in solver.phase_node_indices])
            energy_per_area = solver.fracture_energy(values)/(.01*.01)
            assert_allclose(energy_per_area, Gc*(1+1/(2*divisions**2)), rtol=3e-13, atol=1e-9)
            errors.append(abs(energy_per_area/Gc-1))
        self.assertLess(errors[-1], .0005)
        assert_allclose(np.array(errors[:-1])/errors[1:], [4., 4.], rtol=1e-9)

    def test_phase_resolution_guard_and_explicit_study_override(self):
        dm = block_mesh(lengths=(1., 1., 1.))
        material = PhaseFieldMaterial3D(1000., 0., 1., .1)
        with self.assertRaisesRegex(ValueError, "Unresolved fracture length"):
            PhaseFieldSolidSolver(dm, material)
        solver = PhaseFieldSolidSolver(dm, material,
            phase_options=PhaseFieldOptions(require_resolved_mesh=False))
        self.assertGreater(solver.max_phase_edge, material.length_scale)

    def test_notched_plate_spatial_fracture_grows_beyond_accepted_seed(self):
        dm = block_mesh((4, 4, 1), lengths=(.3, .3, .02))
        material = PhaseFieldMaterial3D(1e6, 0., 1., .11, 1e-6)
        corner_indices = {i for e in dm.elements for i in e["node_indices"][:4]}
        seed = {i: 1. for i in corner_indices
                if np.isclose(dm.nodes[i]["coords"][0], .15) and dm.nodes[i]["coords"][1] <= .15+1e-12}
        solver = PhaseFieldSolidSolver(dm, material, initial_phase=seed)
        critical = np.sqrt(3/(8*material.E*material.length_scale*(1-material.residual_stiffness)))
        held = {}
        for node in dm.nodes:
            x, y, z = node["coords"]
            if x == 0: held[3*node["idx"]] = 0.
            if x == .3: held[3*node["idx"]] = .3*critical*.8
            # Thin symmetric planar benchmark: transverse displacement is
            # suppressed through thickness; width contraction remains free.
            held[3*node["idx"]+2] = 0.
        origin = next(n["idx"] for n in dm.nodes if np.all(n["coords"] == 0))
        held[3*origin+1] = 0.
        result = solver.solve(np.zeros(dm.total_dofs), held, [0., .5, 1.])
        initial = np.array(result.steps[0]["phase_values"])
        final = np.array(result.steps[-1]["phase_values"])
        ahead = np.array([dm.nodes[i]["coords"][1] > .15+1e-12 for i in solver.phase_node_indices])
        self.assertGreater(np.max(final[ahead]-initial[ahead]), .02)
        self.assertGreater(result.steps[-1]["fracture_energy"], result.steps[0]["fracture_energy"]*1.01)
        self.assertTrue(np.all(final >= initial-1e-12))
        self.assertLess(np.ptp(final), 1.+1e-12)
        self.assertGreater(np.ptp(final), .1)
        for step in result.steps:
            self.assertLessEqual(step["phase_kkt_norm"], step["phase_kkt_tolerance"])
            self.assertLessEqual(step["residual_norm"], step["force_tolerance"])


if __name__ == "__main__":
    unittest.main()
