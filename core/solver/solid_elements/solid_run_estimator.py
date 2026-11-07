"""Observed virgin-tangent timing with isolated state and scoped CPU limits."""

from copy import deepcopy
from dataclasses import asdict
import os
from pathlib import Path
import time

import numpy as np
from scipy.sparse.linalg import splu

from core.solver.solid_elements.solid_run_control import SolidRunControl, measure
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_run_metadata import source_hash, mesh_hash
from core.solver.solid_elements.linear_backends import solid_thread_limits, select_backend, FallbackBackend
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, NewtonOptions


def estimate_solid_run(mf_path, case_name='DEAD', mesh_size=.15, existing_dm=None,
                      reinforcement=None, settings=None, run_control=None,
                      use_case_controls=True, source_identity=None,
                      backend_validation=None, profile_path=None):
    """Measure one assembly and one constrained direct factorization, without commit.

    Krylov requests use a labelled SciPy factorization reference, since a Krylov
    iteration does not factor the physical tangent. Optional direct choices use
    the same availability and complete-real-beam gates as the analysis engine.
    """
    settings=SolidRunSettings(**settings) if isinstance(settings,dict) else settings or SolidRunSettings()
    if not isinstance(settings,SolidRunSettings): raise TypeError('settings must be SolidRunSettings or a dictionary')
    control=run_control or SolidRunControl()
    identity=os.fspath(source_identity or mf_path)
    profile_owned=settings.profile and not control.profiling
    if profile_owned: control.start_profile()
    try:
        with control.activate():
            with solid_thread_limits(settings.cpu_threads,log=control.log) as threads:
                estimate=_measure_virgin(mf_path,case_name,mesh_size,existing_dm,
                    reinforcement,settings,control,use_case_controls,identity,backend_validation)
            estimate['threads']=deepcopy(threads)
        estimate.update(requested_settings=settings.metadata(),source_identity=identity,
                        source_sha256=source_hash(identity),source_snapshot_sha256=source_hash(mf_path))
        return estimate
    except Exception:
        control.termination_reason='estimate_error'
        raise
    finally:
        if profile_owned:
            destination=profile_path or str(Path(identity).with_suffix(''))+'_solid_estimate.json'
            control.finish_profile(destination)
        if 'estimate' in locals():
            estimate['observer']=control.metadata()


def _measure_virgin(mf_path,case_name,mesh_size,existing_dm,reinforcement,settings,
                   control,use_case_controls,identity,backend_validation):
    from core.solver.solid_elements.solid_main_engine import SolidDataManager,_mesh_frame_model,_saved_case_plans
    started=time.perf_counter()
    dm=deepcopy(existing_dm) if existing_dm is not None else SolidDataManager(mf_path)
    if existing_dm is None:
        with measure('io'): dm.process_all(case_name=case_name)
        if not dm.elements: _mesh_frame_model(dm,mesh_size,settings.element_type)
    mesh_seconds=time.perf_counter()-started
    config=getattr(dm,'raw',{}).get('solid_analysis',{})
    plans=[settings.resolve_plan(plan,case_name) for plan in _saved_case_plans(dm,case_name,settings)] if use_case_controls and dm.raw.get('elements') else []
    plan=plans[-1] if plans else None
    geometry=plan.geometric_nonlinearity if plan is not None else bool(settings.geometric_nonlinearity)
    quadrature='eight' if settings.element_type == 'Hex8 B-bar' else settings.quadrature or config.get('quadrature','keast14' if geometry else 'four')
    if reinforcement is None and getattr(dm,'raw',{}).get('elements'):
        from core.solver.solid_elements.frame_reinforcement import frame_reinforcement_definitions
        reinforcement=frame_reinforcement_definitions(dm)
    options=plan.options if plan is not None else settings.resolve_options(NewtonOptions(**config.get('options',{})))
    solver_type=NonlinearSolidSolver
    if settings.element_type == 'Hex8 B-bar':
        from .hex8_solver import NonlinearHex8Solver
        solver_type=NonlinearHex8Solver
    solver=solver_type(dm,quadrature=quadrature,options=options,
        reinforcement=reinforcement,geometric_nonlinearity=geometry,
        run_settings=settings,run_control=control)
    from .solid_main_engine import _configure_selected_assembly
    _configure_selected_assembly(solver,settings,control)
    boundary=solver._boundary_values(None); free=solver._free_mask(boundary)
    initial=np.zeros(solver.total_dofs)
    for dof,value in boundary.items(): initial[dof]=value
    control.log(f'Estimate pre-solve: nodes {len(dm.nodes)}; elements {len(dm.elements)}; '
        f'free/total DOFs {np.count_nonzero(free)}/{solver.total_dofs}; embedded segments {len(solver.bars)}; '
        f'formulation {"total_lagrangian" if geometry else "small_strain"}; quadrature {quadrature}; '
        f'effective Newton options {asdict(options)}')
    started=time.perf_counter()
    with solver._attempt_context(0.,0.): stiffness=solver.assemble(initial)[0]
    assembly_seconds=time.perf_counter()-started
    requested_backend=settings.backend
    iterative_reference=requested_backend in ('cg','minres','gmres')
    backend=None
    if iterative_reference:
        control.log(f'Estimate backend: requested {requested_backend}; measuring a SciPy SuperLU direct '
                    'factorization reference because Krylov does not factor the physical tangent.')
    if requested_backend != 'legacy':
        backend=FallbackBackend(select_backend('scipy' if iterative_reference else requested_backend,
            log=control.log,registry=backend_validation,source_sha256=source_hash(identity),mesh_sha256=mesh_hash(dm),
            cached_ordering=settings.cached_ordering,tolerance=settings.iterative_tolerance,use_pyamg=settings.use_pyamg))
    started=time.perf_counter(); metadata=None
    try:
        if np.any(free):
            constrained=solver._free_tangent(stiffness,free)
            with measure('factorization'):
                factorization=splu(constrained) if backend is None else backend.numeric_factorization(
                    constrained,solver._backend_boundary_key(boundary,free))
                active=None if backend is None else backend._fallback or backend.selected
                lu=factorization if active is None else getattr(active,'_factor',None)
                if hasattr(lu,'U'):
                    pivots=np.abs(lu.U.diagonal())
                    if not np.all(np.isfinite(pivots)) or pivots.min()<=100*np.finfo(float).eps*pivots.max():
                        raise ValueError('Cannot estimate run time: constrained virgin tangent is rank deficient')
        factorization_seconds=time.perf_counter()-started
        metadata=backend.metadata() if backend is not None else {'backend':'legacy_scipy',
            'effective_backend':'scipy','factorizations':int(np.any(free)),
            'note':'Virgin constrained SciPy splu reference; run Legacy load-control spsolve includes back-substitution.'}
    finally:
        if backend is not None: backend.cleanup()
    seconds_per_iteration=assembly_seconds+factorization_seconds
    steps=sum(len(item.load_factors) for item in plans) if plans else settings.steps or 10
    estimate={'nodes':len(dm.nodes),'elements':len(dm.elements),'free_dofs':int(np.count_nonzero(free)),
        'total_dofs':solver.total_dofs,'embedded_segments':len(solver.bars),'quadrature':quadrature,
        'geometry':'total_lagrangian' if geometry else 'small_strain','assembly':dict(solver.solid_assembly_metadata),
        'mesh_sha256':mesh_hash(dm),'mesh_seconds':mesh_seconds,'assembly_seconds':assembly_seconds,
        'factorization_seconds':factorization_seconds,'seconds_per_iteration':seconds_per_iteration,
        'nominal_steps':steps,'assumed_iterations_per_step':settings.target_iterations,
        'estimated_seconds':seconds_per_iteration*steps*settings.target_iterations,'rough_estimate':True,
        'requested_backend':requested_backend,'measured_backend':metadata.get('effective_backend',metadata['backend']),
        'linear_backend':metadata,'krylov_factorization_reference':iterative_reference,
        'effective_settings':{'options':asdict(options),'geometry':'total_lagrangian' if geometry else 'small_strain',
                              'quadrature':quadrature,'damage_viscosity':settings.damage_viscosity},
        'assumptions':'Virgin tangent; one assembly and one constrained direct factorization per iteration. '
                      'Back-substitution is excluded. Cracking, backtracking, cutbacks, recovery and I/O can increase wall time.'}
    control.log(f'Run-time estimate: measured {seconds_per_iteration:.6f}s per iteration; rough '
        f'{estimate["estimated_seconds"]:.1f}s for {steps} nominal steps and '
        f'{settings.target_iterations} assumed iterations per step. {estimate["assumptions"]}')
    return estimate
