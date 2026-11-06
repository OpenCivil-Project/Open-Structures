"""Spatial irreversible AT1 fracture on existing Tet10 displacement meshes.

Four corner phase DOFs use bounded linear barycentric interpolation. The
reference-volume fracture energy is 3*Gc/8 * integral(d/l+l*|grad d|^2).
At each accepted load increment alternate fixed-phase mechanical equilibrium
and the convex phase box QP, with the PREVIOUS ACCEPTED phase as lower bound.
The actual current tensile energy drives the QP; no maximum-energy history or
local tensile damage is added. Both mechanical equilibrium and phase KKT must
converge before any phase or steel history is committed. This computes a
diffuse fracture field, not an explicit displacement jump or contact surface.
"""

from copy import deepcopy
from dataclasses import dataclass
import warnings

import numpy as np
from scipy.optimize import minimize
from scipy.sparse import coo_matrix, csc_matrix
from scipy.sparse.linalg import MatrixRankWarning, spsolve

from .materials import LinearElastic3D, MaterialResponse
from .nonlinear_element import NonlinearTet10
from .nonlinear_solver import NonlinearSolidSolver, _IncrementFailure
from .phase_field_material import PhaseFieldMaterial3D
from .tet10 import shape_gradients


@dataclass
class PhaseFieldOptions:
    max_alternations: int = 200
    max_qp_iterations: int = 3000
    relative_kkt_tolerance: float = 1e-8
    absolute_kkt_tolerance: float = 1e-12
    phase_tolerance: float = 1e-8
    require_resolved_mesh: bool = True

    def __post_init__(self):
        for name in ("max_alternations", "max_qp_iterations"):
            value = getattr(self, name)
            if isinstance(value, bool) or int(value) != value or value < 1:
                raise ValueError(f"Invalid phase option {name}")
            setattr(self, name, int(value))
        for name in ("relative_kkt_tolerance", "absolute_kkt_tolerance", "phase_tolerance"):
            if not np.isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"Phase option {name} must be finite and positive")
        if not isinstance(self.require_resolved_mesh, (bool, np.bool_)):
            raise ValueError("require_resolved_mesh must be a boolean")


def phase_kkt(A, b, phase, lower, options):
    """Infinity norm of the bound-constrained phase KKT violation, in Joules."""
    Ad = np.asarray(A @ phase)
    gradient = Ad-b
    projected = gradient.copy()
    lower_active = phase <= lower+2e-12
    upper_active = phase >= 1-2e-12
    projected[lower_active] = np.minimum(gradient[lower_active], 0.)
    projected[upper_active] = np.maximum(gradient[upper_active], 0.)
    projected[lower >= 1-2e-12] = 0.
    scale = max(float(np.max(np.abs(b))), float(np.max(np.abs(Ad))), np.finfo(float).tiny)
    tolerance = options.absolute_kkt_tolerance+options.relative_kkt_tolerance*scale
    return float(np.max(np.abs(projected))), float(tolerance)


def solve_phase_box_qp(A, b, lower, initial=None, options=None):
    """Minimize .5*d.T*A*d-b.T*d, lower<=d<=1; verify KKT independently.

    L-BFGS-B supplies a feasible candidate, then exact sparse active-set
    polishing removes optimizer stopping/roundoff dependence. The optimizer's
    success flag never substitutes for the independently evaluated KKT bound.
    """
    options = options or PhaseFieldOptions()
    A = csc_matrix(A)
    b, lower = np.asarray(b, dtype=float), np.asarray(lower, dtype=float)
    n = len(b)
    if A.shape != (n, n) or lower.shape != (n,) or n == 0:
        raise ValueError("Phase quadratic dimensions are inconsistent")
    if not np.all(np.isfinite(A.data)) or not np.all(np.isfinite([b, lower])) or np.any((lower < 0) | (lower > 1)):
        raise ValueError("Phase quadratic and bounds must be finite and admissible")
    asymmetry = A-A.T
    if asymmetry.nnz and np.max(np.abs(asymmetry.data)) > 1e-12*max(np.max(np.abs(A.data)), 1.):
        raise ValueError("Phase quadratic must be symmetric")
    phase = lower.copy() if initial is None else np.clip(np.asarray(initial, dtype=float), lower, 1.)
    if phase.shape != (n,) or not np.all(np.isfinite(phase)):
        raise ValueError("Phase initial guess is invalid")
    error, tolerance = phase_kkt(A, b, phase, lower, options)
    if error <= tolerance:
        return phase, {"kkt_norm": error, "kkt_tolerance": tolerance, "iterations": 0}
    scale = max(float(np.max(np.abs(b))), float(np.max(np.abs(A @ phase))), np.finfo(float).tiny)
    def objective(d):
        Ad = A @ d
        return float((.5*d @ Ad-b @ d)/scale), (Ad-b)/scale
    result = minimize(objective, phase, jac=True, method="L-BFGS-B",
                      bounds=list(zip(lower, np.ones(n))),
                      options={"gtol": tolerance/scale*.1, "ftol": 0.,
                               "maxiter": options.max_qp_iterations, "maxls": 50})
    phase = np.clip(result.x, lower, 1.)
    iterations = int(result.nit)
    for polish in range(options.max_qp_iterations):
        gradient = A @ phase-b
        snap_lower = (phase-lower < 2e-12) & (gradient >= 0)
        snap_upper = (1-phase < 2e-12) & (gradient <= 0)
        phase[snap_lower] = lower[snap_lower]
        phase[snap_upper] = 1.
        error, tolerance = phase_kkt(A, b, phase, lower, options)
        if error <= tolerance:
            return phase, {"kkt_norm": error, "kkt_tolerance": tolerance,
                           "iterations": iterations+polish}
        gradient = A @ phase-b
        active = (((phase <= lower+2e-12) & (gradient >= 0))
                  | ((phase >= 1-2e-12) & (gradient <= 0)) | (lower == 1))
        free = ~active
        candidate = phase.copy()
        with warnings.catch_warnings():
            warnings.simplefilter("error", MatrixRankWarning)
            try:
                candidate[free] = spsolve(A[free, :][:, free],
                    b[free]-A[free, :][:, active] @ phase[active])
            except (MatrixRankWarning, RuntimeError, ValueError) as exc:
                raise _IncrementFailure(f"Singular phase free Hessian: {exc}") from exc
        direction = np.clip(candidate, lower, 1.)-phase
        descent = float(gradient @ direction)
        if not np.all(np.isfinite(direction)) or descent >= 0:
            diagonal = A.diagonal()
            if np.any(diagonal <= 0):
                raise _IncrementFailure("Phase Hessian lacks a positive diagonal for projected descent")
            direction = np.clip(phase-gradient/diagonal, lower, 1.)-phase
            descent = float(gradient @ direction)
        curvature = float(direction @ (A @ direction))
        if descent >= 0 or not np.isfinite(curvature) or curvature < -1e-12:
            raise _IncrementFailure("Phase QP could not produce a feasible descent direction")
        alpha = min(1., -descent/curvature) if curvature > 0 else 1.
        phase = np.clip(phase+alpha*direction, lower, 1.)
    raise _IncrementFailure(f"Phase QP did not converge: KKT {error:.6g}, tolerance {tolerance:.6g}")


class _PhaseFieldElementMixin:
    def configure_phase(self, owner, phase_indices, corner_indices):
        self.phase_owner = owner
        self.phase_indices = np.asarray(phase_indices, dtype=int)
        self.phase_corner_indices = list(corner_indices)
        p = self.kinematics.quadrature_points
        self.phase_shape = np.column_stack((p, 1-p.sum(axis=1)))
        reference_gradients = np.array([[1., 0., 0., -1.],
                                        [0., 1., 0., -1.], [0., 0., 1., -1.]])
        J = np.stack([shape_gradients(q) @ self.kinematics.coords for q in p])
        self.phase_gradients = np.linalg.solve(J, np.broadcast_to(reference_gradients, (len(p), 3, 4)))

    def material_response(self, strain, q):
        corners = self.phase_owner.phase_trial[self.phase_indices]
        # Affine anchor form preserves an exactly constant phase (including
        # d=1) without a dot-product roundoff overshoot of the admissible bound.
        phase = float(corners[3]+self.phase_shape[q, :3] @ (corners[:3]-corners[3]))
        response = self.material.evaluate(strain, phase)
        state = {"phase": phase, "phase_corner_values": corners.tolist()}
        outputs = response.outputs
        outputs.update({"phase": phase, "tensile_damage": 1-response.degradation,
                        "compression_damage": 0., "crack_indicator": float(phase >= .95),
                        "fracture_model": "AT1 spectral strain phase field",
                        "compression_model": "elastic_spectral_branch",
                        "compression_damage_supported": False,
                        "concrete_plasticity_supported": False})
        return MaterialResponse(response.stress, response.tangent, state, outputs)

    def commit(self, response):
        corners = np.asarray(response.trial_states[0]["phase_corner_values"], dtype=float)
        old = self.phase_owner.phase_committed[self.phase_indices]
        if np.any(corners < old-2e-12):
            raise ValueError("Cannot commit healed irreversible fracture phase")
        super().commit(response)
        self.phase_owner.phase_committed[self.phase_indices] = corners

    def result_record(self, element_id, response=None):
        response = response or self.committed_response
        record = super().result_record(element_id, response)
        record["phase_field"] = {"corner_indices": self.phase_corner_indices,
                                 "corner_values": deepcopy(response.trial_states[0]["phase_corner_values"]),
                                 "interpolation": "Tet4 barycentric", "model": "AT1"}
        record["phase"] = [point["phase"] for point in record["integration_points"]]
        return record


class PhaseFieldTet10(_PhaseFieldElementMixin, NonlinearTet10):
    pass


class PhaseFieldSolidSolver(NonlinearSolidSolver):
    def __init__(self, dm, material, quadrature="keast14", options=None,
                 phase_options=None, reinforcement=None, initial_phase=None,
                 formulation="small_strain"):
        if not isinstance(material, PhaseFieldMaterial3D):
            raise TypeError("Spatial fracture requires PhaseFieldMaterial3D")
        self.phase_options = phase_options or PhaseFieldOptions()
        if not isinstance(self.phase_options, PhaseFieldOptions):
            raise TypeError("phase_options must be PhaseFieldOptions")
        self.formulation = formulation
        # Preserve the caller's DM and its current section material assignment.
        # The base validates connectivity/DOFs/bar hosting using a shallow proxy.
        from types import SimpleNamespace
        proxy = SimpleNamespace(**dm.__dict__)
        proxy.elements = [dict(data, material=LinearElastic3D(material.E, material.nu)) for data in dm.elements]
        super().__init__(proxy, quadrature, options, reinforcement,
                         geometric_nonlinearity=(formulation == "total_lagrangian"))
        self.dm = dm
        self.phase_material = material
        self.phase_node_indices = np.array(sorted({n for data in dm.elements for n in data["node_indices"][:4]}), dtype=int)
        node_to_phase = {n: i for i, n in enumerate(self.phase_node_indices)}
        self.phase_initial = np.zeros(len(self.phase_node_indices))
        if initial_phase is not None:
            if isinstance(initial_phase, dict):
                for node, value in initial_phase.items():
                    if node not in node_to_phase:
                        raise ValueError(f"Initial fracture references non-corner node index {node}")
                    self.phase_initial[node_to_phase[node]] = value
            else:
                self.phase_initial = np.asarray(initial_phase, dtype=float).copy()
        if self.phase_initial.shape != (len(node_to_phase),) or not np.all(np.isfinite(self.phase_initial)) or np.any((self.phase_initial < 0) | (self.phase_initial > 1)):
            raise ValueError("Initial fracture phase must cover corner DOFs with values in [0, 1]")
        self.phase_committed = self.phase_initial.copy()
        self.phase_trial = self.phase_initial.copy()
        if formulation == "small_strain":
            element_class = PhaseFieldTet10
        elif formulation == "total_lagrangian":
            from .total_lagrangian import TotalLagrangianTet10
            element_class = type("PhaseFieldTotalLagrangianTet10", (_PhaseFieldElementMixin, TotalLagrangianTet10), {})
        else:
            raise ValueError("Phase formulation must be small_strain or total_lagrangian")
        self.elements = [element_class(data["coords"], material, quadrature) for data in dm.elements]
        self.phase_rows, self.phase_columns = [], []
        self.phase_diffusion = []
        max_edge = 0.
        for element, data in zip(self.elements, dm.elements):
            corners = data["node_indices"][:4]
            phase_indices = [node_to_phase[n] for n in corners]
            element.configure_phase(self, phase_indices, corners)
            self.phase_rows.extend(np.repeat(phase_indices, 4))
            self.phase_columns.extend(np.tile(phase_indices, 4))
            self.phase_diffusion.append(np.einsum("qai,qaj,q->ij", element.phase_gradients,
                                                  element.phase_gradients, element.kinematics.weights))
            coordinates = element.kinematics.coords[:4]
            max_edge = max(max_edge, max(np.linalg.norm(coordinates[i]-coordinates[j])
                                        for i in range(4) for j in range(i)))
        self.max_phase_edge = max_edge
        if self.phase_options.require_resolved_mesh and max_edge > material.length_scale*(1+1e-12):
            raise ValueError(f"Unresolved fracture length: maximum corner edge {max_edge:.6g} exceeds length_scale {material.length_scale:.6g}; refine the solid mesh")
        self.phase_rows = np.asarray(self.phase_rows)
        self.phase_columns = np.asarray(self.phase_columns)
        for index, bar in self.bars:
            bar.host = self.elements[index]
            if formulation == "total_lagrangian":
                bar.geometric_nonlinearity = True

    def phase_quadratic(self, responses):
        matrices = []
        b = np.zeros(len(self.phase_node_indices))
        material = self.phase_material
        for element, response, diffusion in zip(self.elements, responses, self.phase_diffusion):
            W = np.array([point["tensile_energy"] for point in response.integration_points])
            if not np.all(np.isfinite(W)) or np.any(W < 0):
                raise _IncrementFailure("Invalid current tensile energy for AT1 phase minimization")
            weight = element.kinematics.weights
            driver = 2*(1-material.residual_stiffness)*W
            matrices.append(np.einsum("qi,qj,q->ij", element.phase_shape, element.phase_shape, driver*weight)
                            +3*material.Gc*material.length_scale/4*diffusion)
            local_b = element.phase_shape.T @ ((driver-3*material.Gc/(8*material.length_scale))*weight)
            np.add.at(b, element.phase_indices, local_b)
        n = len(b)
        A = coo_matrix((np.asarray(matrices).ravel(), (self.phase_rows, self.phase_columns)), shape=(n, n)).tocsc()
        return A, b

    def fracture_energy(self, phase=None):
        phase = self.phase_trial if phase is None else np.asarray(phase, dtype=float)
        energy = 0.
        for element, diffusion in zip(self.elements, self.phase_diffusion):
            d = phase[element.phase_indices]
            energy += float((element.phase_shape @ d) @ element.kinematics.weights)/self.phase_material.length_scale
            energy += self.phase_material.length_scale*float(d @ diffusion @ d)
        return 3*self.phase_material.Gc/8*energy

    def _alternate(self, mechanical, response_index):
        lower = self.phase_committed.copy()
        self.phase_trial = lower.copy()
        phase_change = 0.
        try:
            for alternation in range(self.phase_options.max_alternations):
                outcome = mechanical()
                responses = outcome[response_index]
                A, b = self.phase_quadratic(responses)
                error, tolerance = phase_kkt(A, b, self.phase_trial, lower, self.phase_options)
                if error <= tolerance and phase_change <= self.phase_options.phase_tolerance:
                    step = outcome[-1]
                    mechanical_energy = sum(float(sum(p["stored_energy"]*p["weight"] for p in r.integration_points)) for r in responses)
                    step.update({"phase_alternations": alternation+1, "phase_kkt_norm": error,
                                 "phase_kkt_tolerance": tolerance, "phase_change": phase_change,
                                 "phase_node_indices": self.phase_node_indices.tolist(),
                                 "phase_values": self.phase_trial.tolist(),
                                 "fracture_energy": self.fracture_energy(), "bulk_stored_energy": mechanical_energy,
                                 "maximum_phase_corner_edge": self.max_phase_edge,
                                 "fracture_length_scale": self.phase_material.length_scale,
                                 "resolved_phase_mesh": self.max_phase_edge <= self.phase_material.length_scale*(1+1e-12),
                                 "phase_quadrature": self.elements[0].kinematics.quadrature_points.shape[0]})
                    return outcome
                updated, _ = solve_phase_box_qp(A, b, lower, self.phase_trial, self.phase_options)
                phase_change = float(np.max(np.abs(updated-self.phase_trial)))
                self.phase_trial = updated
            raise _IncrementFailure(f"Coupled AT1 alternation failed: KKT {error:.6g}, tolerance {tolerance:.6g}; phase change {phase_change:.6g}")
        except Exception:
            self.phase_trial = self.phase_committed.copy()
            raise

    def _increment(self, initial, target, source, boundary_values):
        guess = initial.copy()
        def mechanical():
            nonlocal guess
            outcome = super(PhaseFieldSolidSolver, self)._increment(guess, target, source, boundary_values)
            guess = outcome[0]
            return outcome
        return self._alternate(mechanical, 2)

    def _displacement_increment(self, initial, initial_factor, reference, baseline,
                                control, target, boundary_values, control_tolerance):
        guess, factor = initial.copy(), initial_factor
        def mechanical():
            nonlocal guess, factor
            outcome = super(PhaseFieldSolidSolver, self)._displacement_increment(
                guess, factor, reference, baseline, control, target, boundary_values, control_tolerance)
            guess, factor = outcome[:2]
            return outcome
        return self._alternate(mechanical, 3)

    def _reset_phase(self):
        self.phase_committed = self.phase_initial.copy()
        self.phase_trial = self.phase_initial.copy()

    def _relax_initial_phase(self):
        """Equilibrate an imposed seed before the DC driver commits baseline.

        Its fresh mechanical baseline is zero displacement. Phase minimization
        can extend/smooth the seed but cannot decrease any imposed value. No
        steel or material history is touched before parent initial validation.
        """
        responses = [element.evaluate(np.zeros(30)) for element in self.elements]
        A, b = self.phase_quadratic(responses)
        relaxed, _ = solve_phase_box_qp(A, b, self.phase_initial, self.phase_trial, self.phase_options)
        self.phase_trial = relaxed

    def solve(self, *args, **kwargs):
        self._reset_phase()
        return super().solve(*args, **kwargs)

    def solve_displacement_control(self, reference_load, control_vector, target_displacement,
                                   load_factors=None, prescribed_displacements=None,
                                   initial_result=None, initial_state=None, initial_load_vector=None,
                                   control_tolerance=None, progress_callback=None):
        old_phase = self.phase_committed.copy()
        old_trial = self.phase_trial.copy()
        old_result = self.result
        try:
            if initial_result is None and initial_state is None:
                self._reset_phase()
                self._relax_initial_phase()
            return super().solve_displacement_control(reference_load, control_vector, target_displacement,
                load_factors, prescribed_displacements, initial_result, initial_state,
                initial_load_vector, control_tolerance, progress_callback)
        except Exception:
            # Parent initial-state validation restores its mechanical histories.
            # Keep phase coherent too; later path failures retain their accepted
            # baseline/substeps and the corresponding committed fracture field.
            if self.result is old_result:
                self.phase_committed, self.phase_trial = old_phase, old_trial
            raise

    def _state_signature(self):
        signature = super()._state_signature()
        material = self.phase_material
        signature["phase_field"] = (material.Gc, material.length_scale, material.residual_stiffness,
                                    tuple(self.phase_node_indices), self.formulation)
        return signature

    def capture_state(self):
        state = super().capture_state()
        state.update({"phase_node_indices": self.phase_node_indices.tolist(),
                      "phase_values": self.phase_committed.tolist()})
        return state

    def _restore_continuation(self, initial_result, initial_state):
        super()._restore_continuation(initial_result, initial_state)
        values = np.full(len(self.phase_node_indices), np.nan)
        for element in self.elements:
            corners = np.asarray(element.committed_states[0]["phase_corner_values"], dtype=float)
            existing = values[element.phase_indices]
            if np.any(np.isfinite(existing) & (np.abs(existing-corners) > 2e-12)):
                raise ValueError("Continued fracture field is inconsistent across shared corners")
            values[element.phase_indices] = corners
        if not np.all(np.isfinite(values)) or np.any((values < 0) | (values > 1)):
            raise ValueError("Continued fracture phase is invalid")
        self.phase_committed = values.copy()
        self.phase_trial = values.copy()
