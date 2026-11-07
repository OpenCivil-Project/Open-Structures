"""Separate spherical/cylindrical arc-length controller for mechanical solids.

Every attempt evaluates physical internal forces from the last committed state.
The crossing candidate is discarded: a terminal displacement-controlled solve
starts at the preceding accepted checkpoint and lands at the exact target.
"""
from dataclasses import dataclass
from .viscous_concrete import attempt_path_increment
import time

import numpy as np
from scipy.sparse import bmat, csc_matrix, diags
from scipy.sparse.linalg import splu

from core.solver.solid_elements.nonlinear_solver import (
    NonlinearSolidResult, NonlinearConvergenceError, _IncrementFailure)
from core.solver.solid_elements.result_snapshots import (
    DeferredList, SnapshotStep, element_snapshots, bar_snapshots, independent_records)
from core.solver.solid_elements.solid_run_control import SolidRunControl, count, measure
from core.solver.solid_elements.total_lagrangian import InvalidDeformationError


@dataclass(frozen=True)
class ArcLengthOptions:
    kind: str = "spherical"
    initial_fraction: float = .01
    maximum_fraction: float = .05
    minimum_fraction: float = 1e-4
    target_iterations: int = 6
    maximum_steps: int = 2000
    constraint_tolerance: float = 1e-8
    load_weight: float | None = None

    def __post_init__(self):
        if self.kind not in ("spherical", "cylindrical"):
            raise ValueError("Arc length must be spherical or cylindrical")
        if not 0 < self.minimum_fraction <= self.initial_fraction <= self.maximum_fraction <= 1:
            raise ValueError("Arc length requires minimum <= initial <= maximum fraction <= one")
        if not all(np.isfinite(value) for value in (
                self.initial_fraction, self.maximum_fraction, self.minimum_fraction)):
            raise ValueError("Arc-length fractions must be finite")
        for name in ("target_iterations", "maximum_steps"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if not np.isfinite(self.constraint_tolerance) or self.constraint_tolerance <= 0:
            raise ValueError("Arc-length constraint tolerance must be positive")
        if self.load_weight is not None and (not np.isfinite(self.load_weight) or self.load_weight <= 0):
            raise ValueError("Spherical load weight must be finite and positive, in metres per lambda")


def _bordered_correction(solver, tangent, residual, reference, gradient, factor_gradient, error):
    diagonal = np.abs(tangent.diagonal())
    scale = np.sqrt(np.maximum(diagonal, max(float(diagonal.max()), 1.)*1e-14))
    inverse = 1./scale
    D = diags(inverse)
    p, c = reference*inverse, gradient*inverse
    pn, cn = float(np.linalg.norm(p)), float(np.linalg.norm(c))
    if pn == 0 or cn == 0:
        raise _IncrementFailure("Degenerate arc-length predictor/constraint")
    bordered = bmat([[D @ tangent @ D, csc_matrix((-p/pn)[:, None])],
                     [csc_matrix((c/cn)[None, :]), csc_matrix([[factor_gradient/(cn*pn)]])]], format="csc")
    rhs = np.r_[residual*inverse, float(error)/cn]
    try:
        backend = getattr(solver, "linear_backend", None)
        if backend is None:
            with measure("factorization"):
                lu = splu(bordered)
            with measure("back_substitution"):
                solution = lu.solve(rhs)
        else:
            backend.numeric_factorization(bordered, ("arc", tuple(np.flatnonzero(gradient))))
            solution = backend.solve(rhs)
    except Exception as error:
        raise _IncrementFailure(f"Arc-length bordered tangent failed: {error}") from error
    if not np.all(np.isfinite(solution)):
        raise _IncrementFailure("Nonfinite arc-length correction")
    return solution[:-1]*inverse, float(solution[-1]/pn)


def _assemble_trial(solver, displacement):
    try:
        return solver.assemble(displacement)
    except InvalidDeformationError as failure:
        raise _IncrementFailure(f'Invalid arc-length deformation trial: {failure}') from failure


def _attempt(solver, initial, initial_factor, baseline, reference, control, free, direction,
             radius, metric, load_metric, orientation, settings):
    tangent = solver._free_tangent(solver.assemble(initial)[0], free)
    if direction is None:
        row, lambda_row, sign = control[free], 0., orientation
    else:
        row, lambda_row, sign = metric*direction[0], load_metric**2*direction[1], 1.
    predictor, predictor_factor = _bordered_correction(
        solver, tangent, np.zeros(np.count_nonzero(free)), reference[free], row, lambda_row, 1.)
    norm = np.sqrt(float(np.dot(metric*predictor, predictor))+load_metric**2*predictor_factor**2)
    if not np.isfinite(norm) or norm == 0:
        raise _IncrementFailure("Degenerate arc-length predictor")
    factor = initial_factor+sign*radius/norm*predictor_factor
    u = initial.copy()
    u[free] += predictor*(sign*radius/norm)
    physical = solver.options
    residual_history, constraint_history = [], []
    for iteration in range(physical.max_iterations+1):
        stiffness, force, responses, bars = _assemble_trial(solver, u)
        load = baseline+factor*reference
        residual = load-force
        du, dl = u[free]-initial[free], factor-initial_factor
        constraint = float(np.dot(metric*du, du)+load_metric**2*dl**2-radius**2)
        force_scale = max(float(np.linalg.norm(load)), float(np.linalg.norm(force[~free])), 1.)
        force_tolerance = physical.absolute_force_tolerance+physical.relative_force_tolerance*force_scale
        force_norm = float(np.linalg.norm(residual[free]))
        constraint_norm = abs(constraint)/radius**2
        residual_history.append(force_norm)
        constraint_history.append(constraint_norm)
        if force_norm <= force_tolerance and constraint_norm <= settings.constraint_tolerance:
            return (u, factor, force-load, responses, bars, SnapshotStep({
                "iterations": iteration, "residual_norm": force_norm,
                "force_tolerance": force_tolerance, "lambda": factor,
                "external_loads": DeferredList(load), "arc_radius": radius,
                "arc_constraint_residual": constraint_norm, "arc_kind": settings.kind,
                "residual_history": residual_history,
                "control_residual_history": constraint_history,
                "arc_constraint_history": constraint_history,
            }))
        if iteration == physical.max_iterations:
            break
        count("newton_iterations")
        correction, delta_factor = _bordered_correction(
            solver, solver._free_tangent(stiffness, free), residual[free], reference[free],
            2*metric*du, 2*load_metric**2*dl, -constraint)
        merit = np.hypot(force_norm/force_scale, constraint/radius**2)
        for backtrack in range(physical.line_search_steps if physical.line_search else 1):
            alpha = .5**backtrack
            candidate = u.copy()
            candidate[free] += alpha*correction
            candidate_factor = factor+alpha*delta_factor
            with measure("line_search_overhead"):
                try:
                    candidate_force = solver.assemble(candidate)[1]
                except (ValueError, RuntimeError):
                    continue
            candidate_residual = baseline+candidate_factor*reference-candidate_force
            change = candidate[free]-initial[free]
            candidate_constraint = float(np.dot(metric*change, change)+load_metric**2*(candidate_factor-initial_factor)**2-radius**2)
            candidate_merit = np.hypot(np.linalg.norm(candidate_residual[free])/force_scale,
                                      candidate_constraint/radius**2)
            if not physical.line_search or candidate_merit < merit:
                u, factor = candidate, candidate_factor
                break
        else:
            raise _IncrementFailure("Arc-length backtracking failed on physical residual/constraint")
    raise _IncrementFailure("Arc-length Newton iteration limit reached")


def solve_arc_length(solver, reference_load, control_vector, target_displacement, *,
                     settings=None, initial_result=None, initial_state=None,
                     initial_load_vector=None, prescribed_displacements=None,
                     control_tolerance=None, progress_callback=None):
    settings = settings or ArcLengthOptions()
    # AT1 requires a coupled mechanical/phase controller and is explicitly gated.
    if any(cls.__name__ == "PhaseFieldSolidSolver" for cls in type(solver).__mro__):
        raise ValueError("Arc length does not support AT1 phase-field solids")
    options = solver.options
    if (getattr(options, 'newton_method', 'full') != 'full' or
            getattr(options, 'line_search_scheme', 'legacy') != 'legacy' or
            getattr(options, 'residual_merit', 'legacy') != 'legacy' or
            getattr(options, 'convergence_criterion', 'legacy') not in ('legacy', 'force') or
            getattr(options, 'secant_fallback', False)):
        raise ValueError('Arc length requires full Newton, physical force convergence, and halving search')
    target = float(target_displacement)
    if not np.isfinite(target):
        raise ValueError("Arc-length displacement target must be finite")
    observer = solver.run_control
    initial = initial_state if initial_state is not None else initial_result
    q0 = 0. if initial is None else float(np.asarray(control_vector) @ np.asarray(solver._result_field(initial, "displacements")))
    initializer = SolidRunControl(lambda *args: None)
    try:
        solver.run_control = initializer
        with initializer.activate(), attempt_path_increment(0.):
            solver.solve_displacement_control(reference_load, control_vector, q0,
                initial_result=initial_result, initial_state=initial_state,
                initial_load_vector=initial_load_vector,
                prescribed_displacements=prescribed_displacements,
                control_tolerance=control_tolerance, load_factors=[0.])
    finally:
        solver.run_control = observer
    result = solver.result
    result.steps = []
    u, factor = result.displacements.copy(), 0.
    baseline = result.external_loads.copy()
    reference, control = np.asarray(reference_load, dtype=float), np.asarray(control_vector, dtype=float)
    boundary = solver._boundary_values(prescribed_displacements)
    free = solver._free_mask(boundary)
    q0 = float(control @ u)
    if target == q0:
        return result
    tolerance = control_tolerance if control_tolerance is not None else (
        solver.options.absolute_displacement_tolerance+solver.options.relative_displacement_tolerance*max(abs(target), abs(q0), 1e-12))
    # Include translational DOFs; the legacy MPC masters carry rotational units.
    all_metric = np.ones(solver.total_dofs)
    for link in getattr(solver.dm, "rigid_links", []):
        start = link["master_dof_start"]
        all_metric[start+3:start+6] = 0.
    metric = all_metric[free]
    with attempt_path_increment(0.):
        initial_tangent = solver._free_tangent(solver.assemble(u)[0], free)
    predictor, predictor_factor = _bordered_correction(solver,
        initial_tangent, np.zeros(np.count_nonzero(free)),
        reference[free], control[free], 0., 1.)
    norm = np.sqrt(float(np.dot(metric*predictor, predictor)))
    if norm == 0 or not np.isfinite(norm):
        raise ValueError("Arc-length predictor has zero translational displacement metric")
    initial_lambda_scale = max(float(np.linalg.norm(baseline))/float(np.linalg.norm(reference)), 1.)
    spherical_scale = settings.load_weight or abs(target-q0)*norm/initial_lambda_scale
    load_metric = spherical_scale if settings.kind == "spherical" else 0.
    unit_radius = abs(target-q0)*np.sqrt(norm**2+load_metric**2*predictor_factor**2)
    radius = unit_radius*settings.initial_fraction
    orientation = 1. if target > q0 else -1.
    direction = None
    steps = []
    while len(steps) < settings.maximum_steps:
        if observer is not None:
            observer.checkpoint()
        count("attempts")
        started = time.perf_counter()
        try:
            with attempt_path_increment(radius/unit_radius):
                outcome = _attempt(solver, u, factor, baseline, reference, control, free, direction,
                                   radius, metric, load_metric, orientation, settings)
            candidate, candidate_factor = outcome[:2]
            attempt_time = radius/unit_radius
            q = float(control @ candidate)
            if (q-target)*(q0-target) <= 0 or abs(q-target) <= tolerance:
                # Do not commit the crossing material trials.
                attempt_time = abs(target-float(control @ u))/abs(target-q0)
                with attempt_path_increment(abs(target-float(control @ u))/abs(target-q0)):
                    from core.solver.solid_elements.solid_terminal_control import terminal_control_tolerance
                    terminal_tolerance=terminal_control_tolerance(tolerance,target,float(control @ u))
                    outcome = solver._displacement_increment(u, factor, reference, baseline,
                        control, target, boundary, terminal_tolerance)
                outcome[-1]["arc_terminal_displacement_control"] = True
                outcome[-1]['terminal_control_tolerance']=terminal_tolerance
        except _IncrementFailure as failure:
            solver.failed_attempts.append({"from": result.path_factor,
                "target": result.path_factor+radius/unit_radius, "arc_radius": radius,
                "reason": str(failure)})
            if observer is not None:
                observer.rejected()
                observer.log(f"Arc length rejected radius {radius:.9g}: {failure}")
                observer.checkpoint()
            radius *= .5
            if radius < unit_radius*settings.minimum_fraction:
                result.converged = False
                result.completion = "incomplete"
                raise NonlinearConvergenceError("Arc length reached minimum radius", result) from failure
            continue
        displacement, new_factor, reactions, responses, bars, step = outcome
        direction = (displacement[free]-u[free], float(new_factor-factor))
        for element, response in zip(solver.elements, responses):
            element.commit(response)
        for (_, bar), response in zip(solver.bars, bars):
            bar.commit(response)
        u, factor = displacement, float(new_factor)
        path = float((control @ u-q0)/(target-q0))
        step.update(path_factor=path, control_displacement=float(control @ u))
        step["lambda"] = factor
        step.setdefault("arc_kind", settings.kind)
        step.setdefault("arc_radius", radius)
        step["arc_load_weight"] = load_metric
        step["pseudo_time_increment"] = attempt_time
        with measure("snapshots"):
            records = element_snapshots(solver.elements, solver.element_ids)
            bar_records = bar_snapshots(solver.bars, solver.element_ids)
            if solver.options.store_history:
                step.update(displacements=DeferredList(u), reactions=DeferredList(reactions),
                            element_results=independent_records(records),
                            reinforcement_results=independent_records(bar_records))
            steps.append(step)
            result = NonlinearSolidResult(u.copy(), reactions.copy(), records, bar_records,
                list(steps), True, factor, baseline+factor*reference, path,
                float(control @ u), solver._state_signature())
            solver.result = result
            if observer is not None:
                observer.accepted(result, step, time.perf_counter()-started)
        if progress_callback is not None:
            try:
                progress_callback(f"Arc length accepted path {path:.9g}; lambda {factor:.9g}", min(90, 10+int(max(path, 0)*80)))
            except Exception:
                pass
        if observer is not None:
            observer.checkpoint()
        if step.get("arc_terminal_displacement_control"):
            return result
        if step["iterations"] < settings.target_iterations:
            radius = min(radius*1.5, unit_radius*settings.maximum_fraction)
        elif step["iterations"] > settings.target_iterations*1.5:
            radius = max(radius*.5, unit_radius*settings.minimum_fraction)
    result.converged = False
    result.completion = "incomplete"
    raise NonlinearConvergenceError("Arc length reached accepted-step limit before target", result)
