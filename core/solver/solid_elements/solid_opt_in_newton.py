"""Separate opt-in Newton attempts; the legacy attempt bodies remain unchanged."""
import numpy as np

from core.solver.solid_elements.nonlinear_solver import _IncrementFailure
from core.solver.solid_elements.total_lagrangian import InvalidDeformationError
from core.solver.solid_elements.result_snapshots import SnapshotStep, DeferredList
from core.solver.solid_elements.solid_run_control import count
from core.solver.solid_elements.solid_newton_corrections import NewtonCorrectionModel
from core.solver.solid_elements.solid_newton_globalization import (CubicBacktracking,
    ResidualMerit, extra_convergence, stabilized_secant_tangent)


def load_increment(solver, initial, target, source, boundary_values):
    return _attempt(solver,initial,target,boundary_values,load=solver._load_vector(source,target))


def displacement_increment(solver, initial, initial_factor, reference, baseline,
                           control, target, boundary_values, control_tolerance):
    return _attempt(solver,initial,target,boundary_values,reference=reference,baseline=baseline,
                    control=control,initial_factor=initial_factor,control_tolerance=control_tolerance)


def _attempt(solver,initial,target,boundary_values,load=None,reference=None,baseline=None,
             control=None,initial_factor=0.,control_tolerance=None):
    options=solver.options
    controlled=control is not None
    free=solver._free_mask(boundary_values)
    u=initial.copy()
    factor=float(initial_factor)
    for dof,value in boundary_values.items():
        prescribed=value if controlled else value(target) if callable(value) else target*value
        if not np.isfinite(prescribed):
            raise ValueError('Prescribed solid path returned a nonfinite value')
        u[dof]=prescribed
    logger=getattr(getattr(solver,'run_control',None),'log',None) or (lambda message:None)
    requested_method=getattr(options,'newton_method','full')
    model=NewtonCorrectionModel(requested_method,getattr(options,'newton_refresh_interval',3),
        getattr(options,'broyden_memory',5),getattr(solver,'linear_backend',None),logger)
    criterion=getattr(options,'convergence_criterion','legacy')
    scheme=getattr(options,'line_search_scheme','legacy')
    merit_mode=getattr(options,'residual_merit','legacy')
    force_reference=reference if controlled else load
    force_reference_scale=max(float(np.linalg.norm(force_reference)),
                              float(np.linalg.norm(baseline)) if controlled else 0.,1.)
    qscale=max(abs(float(target)),abs(float(control @ initial)),1e-12) if controlled else None
    boundary_key=(free.tobytes(),tuple((dof,('callback',id(value)) if callable(value) else float(value))
                                     for dof,value in sorted(boundary_values.items())))
    history=[]; control_history=[]; alpha_history=[]
    last_correction=0.; last_du=np.zeros(np.count_nonzero(free)); assembly=None
    stagnation=0; secant_attempts=0; backtracks=0
    for iteration in range(options.max_iterations+1):
        try:
            if assembly is None: assembly=solver.assemble(u)
            stiffness,force,responses,bar_responses=assembly
        except InvalidDeformationError as failure:
            raise _IncrementFailure(str(failure)) from failure
        actual_load=baseline+factor*reference if controlled else load
        residual=actual_load-force
        rf=residual[free]
        error=float(target-control @ u) if controlled else 0.
        residual_norm=float(np.linalg.norm(rf))
        force_scale=max(float(np.linalg.norm(actual_load)),float(np.linalg.norm(force[~free])),1.)
        force_tolerance=options.absolute_force_tolerance+options.relative_force_tolerance*force_scale
        displacement_tolerance=options.absolute_displacement_tolerance+options.relative_displacement_tolerance*max(
            float(np.linalg.norm(u)),1e-12)
        energy_error=abs(float(last_du @ rf))
        work_scale=max(abs(float(u @ force)),abs(float(u @ actual_load)),1e-12)
        energy_tolerance=getattr(options,'absolute_energy_tolerance',1e-12)+getattr(
            options,'relative_energy_tolerance',1e-8)*work_scale
        history.append(residual_norm)
        if controlled: control_history.append(abs(error))
        physical_equilibrium=(residual_norm<=force_tolerance and
                              (not controlled or abs(error)<=control_tolerance))
        if physical_equilibrium and extra_convergence(criterion,iteration,last_correction,
                displacement_tolerance,energy_error,energy_tolerance):
            step=SnapshotStep(load_factor=factor if controlled else float(target),iterations=iteration,
                external_loads=DeferredList(actual_load),residual_norm=residual_norm,
                force_tolerance=force_tolerance,correction_norm=last_correction,
                displacement_tolerance=displacement_tolerance,residual_history=history,
                convergence_criterion=criterion,energy_error=energy_error,energy_tolerance=energy_tolerance,
                line_search_alpha_history=alpha_history,
                newton_statistics={'requested_method':requested_method,'effective_method':model.method,
                    'factorization_refreshes':model.factorizations,'full_newton_restarts':model.restarts,
                    'secant_attempts':secant_attempts,'backtracking_rejections':backtracks,
                    'line_search_scheme':scheme,'residual_merit':merit_mode})
            if controlled:
                step.update(control_displacement=float(control @ u),target_control_displacement=float(target),
                    control_residual=error,control_tolerance=control_tolerance,
                    control_residual_history=control_history)
                return u,factor,force-actual_load,responses,bar_responses,step
            step['path_factor']=float(target)
            return u,force-load,responses,bar_responses,step
        if iteration==options.max_iterations: break
        tangent=solver._free_tangent(stiffness,free)
        ref=reference[free] if controlled else None
        ctrl=control[free] if controlled else None
        merit=ResidualMerit(merit_mode,tangent,force_reference[free],force_reference_scale,qscale)
        old_merit=merit.value(rf,error)
        count('newton_iterations')
        try:
            if model.needs_refresh(iteration): model.refresh(tangent,iteration,ref,ctrl,boundary_key)
            correction,delta=model.correction(rf,error if controlled else None)
        except (RuntimeError,ValueError) as failure:
            if model.method=='full':
                raise _IncrementFailure(f'Invalid opt-in Newton correction: {failure}') from failure
            model.restart_full(f'invalid reused correction: {failure}')
            try:
                model.refresh(tangent,iteration,ref,ctrl,boundary_key)
                correction,delta=model.correction(rf,error if controlled else None)
            except (RuntimeError,ValueError) as full_failure:
                raise _IncrementFailure(f'Invalid restarted full-Newton correction: {full_failure}') from full_failure
        accepted_trial=None
        used_secant=False
        # Try the requested correction, then a current full-Newton restart if
        # needed, and finally one explicitly enabled stabilized correction.
        for attempt_kind in ('requested','full','secant'):
            if attempt_kind=='full':
                if model.method=='full': continue
                model.restart_full('backtracking failed with the reused correction model')
                try:
                    model.refresh(tangent,iteration,ref,ctrl,boundary_key)
                    correction,delta=model.correction(rf,error if controlled else None)
                except (RuntimeError,ValueError):
                    continue
            elif attempt_kind=='secant':
                if not getattr(options,'secant_fallback',False): continue
                secant_attempts+=1
                fallback=NewtonCorrectionModel('full',log=logger)
                try:
                    stabilized,shift=stabilized_secant_tangent(tangent)
                    logger(f'Secant fallback: diagonal-normalized symmetric correction tangent; '
                           f'dimensionless Gershgorin shift {shift:.9g}; '
                           'physical force/control residuals remain mandatory')
                    fallback.refresh(stabilized,iteration,ref,ctrl,boundary_key)
                    correction,delta=fallback.correction(rf,error if controlled else None)
                except (RuntimeError,ValueError) as failure:
                    logger(f'Secant fallback unavailable: {failure}; reduce the increment if full Newton fails')
                    continue
            if not np.all(np.isfinite(correction)) or not np.isfinite(delta):
                if model.method!='full': model.restart_full('nonfinite reused correction')
                continue
            direction=tangent @ correction-(ref*delta if controlled else 0.)
            slope=merit.slope(rf,direction,error,float(ctrl @ correction) if controlled else 0.)
            search=CubicBacktracking(.5*old_merit**2,slope) if scheme=='cubic' else None
            armijo_slope=search.slope if search is not None else slope
            alpha=1.
            for _ in range(options.line_search_steps if options.line_search else 1):
                candidate=u.copy(); candidate[free]+=alpha*correction
                candidate_factor=factor+alpha*delta
                try:
                    candidate_assembly=solver.assemble(candidate)
                except (ValueError if controlled else InvalidDeformationError):
                    alpha=search.next(alpha,float('inf')) if search is not None else alpha*.5
                    backtracks+=1
                    continue
                candidate_load=baseline+candidate_factor*reference if controlled else load
                candidate_residual=(candidate_load-candidate_assembly[1])[free]
                candidate_error=float(target-control @ candidate) if controlled else 0.
                candidate_norm=float(np.linalg.norm(candidate_residual))
                candidate_merit=merit.value(candidate_residual,candidate_error)
                decrease=(.5*candidate_merit**2 <= .5*old_merit**2+1e-4*alpha*armijo_slope
                          if search is not None else candidate_merit <= (1.-1e-4*alpha)*old_merit)
                equilibrium=(candidate_norm<=force_tolerance and
                             (not controlled or abs(candidate_error)<=control_tolerance))
                if np.isfinite(candidate_merit) and (not options.line_search or decrease or equilibrium):
                    accepted_trial=(candidate,candidate_factor,candidate_assembly,alpha,
                                    correction,delta,candidate_merit)
                    used_secant=attempt_kind=='secant'
                    break
                alpha=search.next(alpha,.5*candidate_merit**2) if search is not None else alpha*.5
                backtracks+=1
            if accepted_trial is not None: break
        if accepted_trial is None:
            raise _IncrementFailure('Opt-in Newton backtracking and enabled correction fallbacks failed; reduce the increment')
        candidate,candidate_factor,candidate_assembly,alpha,correction,delta,new_merit=accepted_trial
        actual_du=alpha*correction
        actual_delta=alpha*delta
        last_du=actual_du.copy(); last_correction=float(np.linalg.norm(actual_du))
        alpha_history.append(float(alpha))
        if used_secant:
            model.restart_full('accepted stabilized correction; refresh physical tangent')
        else:
            model.accepted_trial(actual_du,actual_delta,(candidate_assembly[1]-force)[free],ref,ctrl)
        ratio=new_merit/max(old_merit,np.finfo(float).tiny)
        stagnation=stagnation+1 if ratio>=.95 else 0
        if stagnation>=2 and model.method!='full':
            model.restart_full('two consecutive residual merits stagnated or increased')
            stagnation=0
        u=candidate; factor=candidate_factor; assembly=candidate_assembly
    raise _IncrementFailure(f'Opt-in solid Newton failed after {options.max_iterations} iterations; '
                            f'force residual {history[-1]:.6g}; control residual {control_history[-1] if controlled else 0.:.6g}')
