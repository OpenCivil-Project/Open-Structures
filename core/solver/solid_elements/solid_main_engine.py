import sys
import os
import time
from pathlib import Path
from dataclasses import asdict
import numpy as np

current_dir = os.path.dirname(os.path.abspath(__file__))
solver_dir  = os.path.dirname(current_dir)                          

if not __package__:
    for directory in (current_dir, solver_dir, os.path.dirname(os.path.dirname(solver_dir))):
        if directory not in sys.path:
            sys.path.append(directory)

if __package__:
    from .error_definitions import SolverException
    from .solid_data_manager import SolidDataManager
    from .solid_assembler import SolidAssembler
else:
    from error_definitions import SolverException
    from solid_data_manager import SolidDataManager
    from solid_assembler import SolidAssembler


def _mesh_frame_model(dm, mesh_size, element_type='Tet10'):
    if element_type == 'Hex8 B-bar':
        from core.solver.solid_elements.hex8_mesher import StructuredHex8Mesher
        StructuredHex8Mesher(dm, mesh_size=mesh_size).mesh_all()
        return
    # Native solid meshes do not need Gmsh or the frame-to-volume bridge.
    if __package__:
        from .solid_mesher import SolidMesher, patch_data_manager
    else:
        from solid_mesher import SolidMesher, patch_data_manager
    patch_data_manager(dm)
    SolidMesher(dm, mesh_size=mesh_size).mesh_all()


def _configure_selected_assembly(solver, settings, observer):
    from core.solver.solid_elements.assembly_acceleration import configure_assembly
    if settings.element_type == 'Tet10':
        return configure_assembly(solver, settings, observer)
    from core.solver.solid_elements.hex8_batch import BatchedHex8Evaluator
    solver._batch_evaluator = BatchedHex8Evaluator(solver)
    solver.solid_assembly_metadata = {'requested_workers': 1, 'effective_workers': 1,
        'requested_numba': False, 'effective_numba': False,
        'chunk_size': solver._batch_evaluator.chunk_size, 'fallback_reason': None,
        'path': 'BatchedHex8Evaluator', 'arithmetic': 'NumPy',
        'scalar_fallback': 'complete Hex8 element/bar order on unsupported or exceptional input'}
    observer.log('Assembly: serial Hex8 B-bar NumPy; eight Gauss points; original order')
    return dict(solver.solid_assembly_metadata)

def run_mesh_only(mf_path, case_name="DEAD", mesh_size=0.15, run_control=None, settings=None):
    from core.solver.solid_elements.solid_run_settings import SolidRunSettings
    settings = SolidRunSettings(**settings) if isinstance(settings, dict) else settings or SolidRunSettings()
    if run_control is None:
        return _run_mesh_only(mf_path, case_name, mesh_size, settings=settings)
    with run_control.activate():
        return _run_mesh_only(mf_path, case_name, mesh_size, run_control, settings)


def _run_mesh_only(mf_path, case_name="DEAD", mesh_size=0.15, run_control=None, settings=None):
    """
    Runs only steps 1 and 2 of the pipeline (Data Manager + Mesher).
    No assembly, no solving — just produces a meshed dm for preview.

    Args:
        mf_path   : path to .mf model file
        case_name : load case name (needed by DataManager)
        mesh_size : target edge length for Gmsh tet mesh (metres)

    Returns:
        (success, dm)
        success : bool
        dm      : SolidDataManager with .nodes and .elements populated, or None on failure
    """
    from core.solver.solid_elements.solid_run_settings import SolidRunSettings
    settings = settings or SolidRunSettings()
    import builtins
    print = run_control.log if run_control is not None else builtins.print
    print("=" * 60)
    print("OPENCIVIL — SOLID MESH PREVIEW")
    print(f"Target : {os.path.basename(mf_path)}")
    print(f"Case   : {case_name}   Mesh size: {mesh_size}m")
    print("=" * 60)

    print("[1/2] Initializing Data Manager...")
    try:
        dm = SolidDataManager(mf_path)
        dm.process_all(case_name=case_name)
        print(f"      {len(dm.raw['nodes'])} frame nodes, "
              f"{len(dm.raw.get('elements', []))} frame elements.")
    except (FileNotFoundError, ValueError) as e:
        _fail(str(e))
        return False, None
    except Exception as e:
        _fail(f"Data Manager error: {e}")
        return False, None

    print(f"[2/2] Meshing frame elements -> {settings.element_type} solid...")
    try:
        if not dm.elements:
            _mesh_frame_model(dm, mesh_size, settings.element_type)
        print(f"      {len(dm.nodes)} solid nodes, "
              f"{len(dm.elements)} {settings.element_type} elements, "
              f"{dm.total_dofs} DOFs.")
    except Exception as e:
        _fail(f"Mesher error: {e}")
        return False, None

    print("=" * 60)
    print("MESH PREVIEW READY")
    print("=" * 60)

    return True, dm

def run_solid_analysis(mf_path, case_name="DEAD", mesh_size=0.15,
                       existing_dm=None, launch_viewer=False,
                       nonlinear=False, nonlinear_options=None,
                       reinforcement=None, load_factors=None,
                       prescribed_displacements=None, result_path=None,
                       progress_callback=None, use_case_controls=True,
                       phase_field_material=None, phase_options=None,
                       settings=None, run_control=None, source_identity=None, backend_validation=None):
    """Run the legacy pipeline with optional observation and saved-case overrides.

    The original return tuple and caller defaults are retained. ``source_identity``
    identifies the original editable model when the worker reads a temporary copy.
    """
    from core.solver.solid_elements.solid_run_control import SolidRunControl, measure
    from core.solver.solid_elements.solid_run_settings import SolidRunSettings
    from core.solver.solid_elements.solid_run_metadata import source_hash, mesh_hash, save_run_metadata
    from core.solver.solid_elements.linear_backends import solid_thread_limits, OpenBLASRestorationError
    from core.solver.solid_elements.solid_result_io import save_result
    if settings is None:
        settings = SolidRunSettings()
    elif isinstance(settings, dict):
        settings = SolidRunSettings(**settings)
    if not isinstance(settings, SolidRunSettings):
        raise TypeError('settings must be SolidRunSettings or a dictionary')
    control = run_control or SolidRunControl(progress_callback)
    if run_control is not None and progress_callback is not None and control.callback is None:
        control.callback = progress_callback
    identity = os.fspath(source_identity or mf_path)
    source_before = source_hash(identity)
    source_snapshot_sha256 = source_hash(mf_path)
    if settings.profile:
        control.start_profile()
    with control.activate():
        thread_metadata = {'requested': settings.cpu_threads, 'limit': None, 'applied': False}
        try:
            with solid_thread_limits(settings.cpu_threads, log=control.log) as thread_metadata:
                outcome = _run_solid_analysis(
                    mf_path, case_name, mesh_size, existing_dm, launch_viewer,
                    nonlinear, nonlinear_options, reinforcement, load_factors,
                    prescribed_displacements, result_path, control.log, use_case_controls,
                    phase_field_material, phase_options, settings, control, identity, backend_validation)
        except Exception as exc:
            # Worker/backend exceptions outside the inner nonlinear block use
            # the same accepted-state export and profiler finalizer below.
            dm = getattr(control, 'data_manager', None) or existing_dm
            if dm is not None:
                solver = getattr(dm, 'solid_solver', None)
                result = getattr(solver, 'result', None) if getattr(solver, 'run_control', None) is control else None
                dm.solid_result = result
                dm.solid_error = str(exc)
                if result is not None:
                    result.steps = list(control.accepted_snapshots)
                    result.converged = False
                    result.completion = 'incomplete'
            control.log(f'Solid worker error: {exc}')
            if isinstance(exc, OpenBLASRestorationError):
                control.termination_reason = 'backend_error'
            outcome = False, dm, [], None
        success, dm, _, _ = outcome
        if control.termination_reason is None:
            control.termination_reason = 'complete' if success else 'error'
        backend_metadata = None
        if dm is not None:
            linear_backend = getattr(getattr(dm, 'solid_solver', None), 'linear_backend', None)
            if linear_backend is not None:
                try:
                    # Capture while factorization/fallback diagnostics still
                    # exist; cleanup may release those objects or itself fail.
                    try:
                        backend_metadata = linear_backend.metadata()
                    finally:
                        linear_backend.cleanup()
                except Exception as exc:
                    control.termination_reason = 'backend_error'
                    dm.solid_error = f'{getattr(dm, "solid_error", None) or ""}; backend cleanup failed: {exc}'.strip('; ')
                    result = getattr(dm, 'solid_result', None) or getattr(dm.solid_solver, 'result', None)
                    if result is not None:
                        result.steps = list(control.accepted_snapshots)
                        result.accepted_step_count = len(result.steps)
                        result.converged = False
                        result.completion = 'incomplete'
                        dm.solid_result = result
                    success = False
                    outcome = False, dm, [], None
                    control.log(dm.solid_error)
        profile_target = result_path or os.path.splitext(identity)[0]+'_solid_results.json'
        sidecar_path = str(Path(profile_target).with_suffix('.run.json'))
        metadata = getattr(dm, 'solid_run_metadata', {}) if dm is not None else {}
        metadata['threads'] = thread_metadata
        assembly_metadata = getattr(getattr(dm, 'solid_solver', None), 'solid_assembly_metadata', None)
        if assembly_metadata is not None:
            metadata['assembly'] = dict(assembly_metadata)
        if backend_metadata is not None:
            metadata['linear_backend'] = backend_metadata
            metadata['backend'] = backend_metadata.get('effective_backend', backend_metadata['backend'])
        metadata.update(element_type=settings.element_type, requested_settings=settings.metadata(), preset=settings.preset,
                        source_identity=identity, source_sha256=source_before,
                        source_snapshot_sha256=source_snapshot_sha256,
                        source_sha256_after=source_hash(identity),
                        mesh_sha256=mesh_hash(dm) if dm is not None else None,
                        **control.metadata())
        metadata['run_metadata_path'] = sidecar_path if result_path is not None or settings.profile else None
        metadata['primary_result_export'] = {'requested': result_path is not None,
                                            'path': os.fspath(result_path) if result_path is not None else None,
                                            'written': False, 'error': None}
        metadata['profile_export'] = {'requested': settings.profile, 'written': False, 'error': None}
        # Profiling stays active through primary serialization. The compact
        # terminal sidecar carries actual primary-result/profile I/O totals;
        # its own write is deliberately excluded to avoid self-referential data.
        final_note = ('Final exclusive timings, profile paths and export status are in the '
                      'additive .run.json sidecar. Its small terminal metadata write is '
                      'excluded from the measured I/O bucket.')
        metadata['timing_notes'].append(final_note)
        if dm is not None:
            dm.solid_run_metadata = metadata
            result = getattr(dm, 'solid_result', None)
            if result is not None:
                result.completion = 'complete' if success else 'incomplete'
            if result_path is not None and (nonlinear or result is not None or
                    getattr(dm, 'raw', {}).get('solid_analysis', {}).get('nonlinear', False)):
                failed = result or {'converged': False, 'completion': 'incomplete',
                                    'element_results': [], 'steps': [], 'load_factor': 0.0}
                try:
                    with measure('io'):
                        save_result(result_path, dm, failed, metadata=metadata)
                    metadata['primary_result_export']['written'] = True
                except Exception as exc:
                    dm.solid_error = f'{getattr(dm, "solid_error", None) or ""}; result export failed: {exc}'.strip('; ')
                    control.log(dm.solid_error)
                    metadata['primary_result_export']['error'] = str(exc)
                    control.termination_reason = 'io_error'
                    if result is not None:
                        result.converged = False
                        result.completion = 'incomplete'
                    success = False
                    outcome = False, dm, [], None
        try:
            with measure('io'):
                control.finish_profile(profile_target)
            metadata['profile_export']['written'] = bool(control.profile_paths)
        except Exception as exc:
            control.log(f'Profile export failed: {exc}')
            metadata['profile_export']['error'] = str(exc)
        metadata.update(control.metadata())
        metadata['timing_notes'].append(final_note)
        metadata['completion'] = 'complete' if success else 'incomplete'
        if result_path is not None or settings.profile:
            try:
                save_run_metadata(sidecar_path, metadata, profile_target)
            except Exception as exc:
                control.log(f'Final run metadata export failed: {exc}')
                metadata['run_metadata_export_error'] = str(exc)
        control.report()
    return outcome


def _run_solid_analysis(mf_path, case_name="DEAD",
                       mesh_size=0.15,
                       existing_dm=None,
                       launch_viewer=False,
                       nonlinear=False, nonlinear_options=None,
                       reinforcement=None, load_factors=None,
                       prescribed_displacements=None, result_path=None,
                       progress_callback=None, use_case_controls=True,
                       phase_field_material=None, phase_options=None,
                       settings=None, run_control=None, source_identity=None, backend_validation=None):
    """
    Full solid FEM pipeline.

    Args:
        mf_path       : path to .mf model file
        case_name     : load case name to run (default "DEAD")
        mesh_size     : target edge length for the Gmsh tet mesh (metres)
        existing_dm   : if provided (already meshed SolidDataManager),
                        steps 1+2 are skipped entirely — no re-meshing.
                        Pass the dm returned by run_mesh_only().
        launch_viewer : if True, opens SolidResultsViewer window after solve
        nonlinear     : opt in to the independent continuum nonlinear solver
        nonlinear_options : NewtonOptions or a dictionary of its fields
        reinforcement : optional perfect-bond bar segment definitions
        load_factors  : quasi-static path factors; default ten increments
        prescribed_displacements : global DOF -> final value or path callback
        result_path   : optional nonlinear result JSON, including point histories
        progress_callback : optional (message, percent) accepted/rejected-step notifications
        use_case_controls : reuse existing static case loads/controls/continuation
        phase_field_material : optional PhaseFieldMaterial3D for spatial AT1 fracture
        phase_options : optional PhaseFieldOptions (mesh resolution/KKT controls)

    Returns:
        (success, dm, stress_results, U)
        success        : bool
        dm             : SolidDataManager (has .nodes, .elements)
        stress_results : list of dicts {id, stress, von_mises}  or [] on failure
    """

    print = run_control.log
    print("=" * 60)
    print("OPENCIVIL — SOLID FEM ENGINE")
    print(f"Target : {os.path.basename(source_identity or mf_path)}")
    print(f"Case   : {case_name}   Mesh size: {mesh_size}m")
    if existing_dm is not None:
        print("  (Reusing existing mesh — skipping steps 1 & 2)")
    print("=" * 60)

    start = time.time()

    if existing_dm is not None:
        dm = existing_dm
        print("[1/5] Data Manager  — skipped (reusing existing mesh)")
        print("[2/5] Mesher        — skipped (reusing existing mesh)")
    else:
        print("[1/5] Initializing Data Manager...")
        try:
            dm = SolidDataManager(mf_path)
            dm.process_all(case_name=case_name)
            print(f"      {len(dm.raw['nodes'])} frame nodes, "
                  f"{len(dm.raw.get('elements', []))} frame elements.")
        except (FileNotFoundError, ValueError) as e:
            _fail(str(e))
            return False, None, [], None
        except Exception as e:
            _fail(f"Data Manager error: {e}")
            return False, None, [], None

        print(f"[2/5] Meshing frame elements -> {settings.element_type} solid...")
        try:
            if not dm.elements:
                _mesh_frame_model(dm, mesh_size, settings.element_type)
            print(f"      {len(dm.nodes)} solid nodes, "
                  f"{len(dm.elements)} {settings.element_type} elements, "
                  f"{dm.total_dofs} DOFs.")
        except Exception as e:
            _fail(f"Mesher error: {e}")
            return False, None, [], None

    if hasattr(dm, 'solid_result'):
        dm.solid_result = None
    if hasattr(dm, 'solid_solver'):
        dm.solid_solver = None
    dm.solid_error = None
    dm.solid_run_metadata = {}
    run_control.data_manager = dm
    config = getattr(dm, 'raw', {}).get('solid_analysis', {})
    nonlinear = bool(nonlinear or config.get('nonlinear', False) or phase_field_material is not None or settings.element_type == 'Hex8 B-bar')
    mesh_types = {element.get('element_type', 'Tet10') for element in dm.elements}
    if settings.element_type == 'Hex8 B-bar':
        if phase_field_material is not None or config.get('phase_field'):
            raise ValueError('Hex8 B-bar does not support AT1')
        if (dm.raw.get('solid_elements') or not dm.raw.get('elements') or
                getattr(dm,'mesh_formulation',None) != 'Hex8 B-bar small-strain'):
            raise ValueError('Hex8 B-bar requires its structured straight rectangular frame mesh; native meshes are unsupported')
        if mesh_types != {'Hex8 B-bar'}:
            raise ValueError('Hex8 B-bar requires a structured homogeneous Hex8 mesh')
    elif 'Hex8 B-bar' in mesh_types:
        raise ValueError('Tet10 selection cannot reuse a Hex8 or mixed mesh')
    if use_case_controls and getattr(dm, 'raw', {}).get('elements'):
        case = next((c for c in dm.raw.get('load_cases', []) if c.get('name') == case_name), None)
        if case is None or case.get('type', 'Linear Static') not in ('Linear Static', 'Nonlinear Static'):
            dm.solid_error = 'Solid continuum analysis requires an existing Linear Static or Nonlinear Static case'
            _fail(dm.solid_error)
            return False, dm, [], None
        if not nonlinear and case.get('type') == 'Nonlinear Static':
            dm.solid_error = ('The selected Nonlinear Static case requires the nonlinear solid '
                              'equilibrium engine; choose it even for an elastic continuum material')
            _fail(dm.solid_error)
            return False, dm, [], None
    if nonlinear:
        if __package__:
            from .nonlinear_solver import NonlinearSolidSolver, NewtonOptions, NonlinearConvergenceError
            from .solid_result_io import save_result
        else:
            from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, NewtonOptions, NonlinearConvergenceError
            from core.solver.solid_elements.solid_result_io import save_result
        try:
            options = nonlinear_options
            if options is None:
                options = NewtonOptions(**config.get('options', {}))
            elif isinstance(options, dict):
                options = NewtonOptions(**options)
            if load_factors is None:
                load_factors = config.get('load_factors')
            if prescribed_displacements is None:
                prescribed_displacements = {}
                for item in getattr(dm, 'raw', {}).get('solid_prescribed_displacements', []):
                    index = dm.node_id_to_idx[item['node_id']]
                    for component, key in enumerate(('ux', 'uy', 'uz')):
                        if key in item:
                            prescribed_displacements[index*3+component] = float(item[key])
            if reinforcement is None and getattr(dm, 'raw', {}).get('elements'):
                from core.solver.solid_elements.frame_reinforcement import frame_reinforcement_definitions
                reinforcement = frame_reinforcement_definitions(dm)
            plans = []
            if use_case_controls and getattr(dm, 'raw', {}).get('elements'):
                plans = _saved_case_plans(dm, case_name, settings)
            from core.solver.solid_elements.solid_run_metadata import plan_metadata, material_parameters
            dm.solid_run_metadata = {
                'saved_values': [plan_metadata(plan) for plan in plans],
                'effective_settings': [], 'backend': 'legacy_scipy',
                'material_assumptions': list(settings.material_assumptions),
                'threads': 'existing limits unchanged',
                'export_timing_note': 'File metadata precedes its own serialization; the additive .run.json '
                                      'sidecar stores final primary-result/profile I/O totals.'}
            from core.solver.solid_elements.solid_run_presets import preset_acceleration_provenance
            dm.solid_run_metadata['preset_acceleration_provenance'] = preset_acceleration_provenance(settings.preset)
            plans = [settings.resolve_plan(plan, case_name) for plan in plans]
            if settings.target_displacement is not None and not plans:
                raise ValueError('A target displacement override requires a saved displacement-control case')
            options = settings.resolve_options(options)
            if settings.steps is not None and not plans:
                load_factors = np.arange(1, settings.steps+1, dtype=float)/settings.steps
            path_factors = [load_factors if load_factors is not None else plan.load_factors for plan in plans]
            if not path_factors:
                path_factors = [load_factors if load_factors is not None else np.linspace(.1, 1., 10)]
            run_control.configure_path([list(factors) for factors in path_factors])
            if settings.stepping_method != 'legacy' and phase_field_material is not None:
                raise ValueError('Adaptive stepping currently requires the continuum Newton solver, not AT1')
            if settings.damage_viscosity and phase_field_material is not None:
                raise ValueError('Damage viscosity requires the concrete continuum law, not AT1')
            if settings.damage_viscosity:
                print(f'Viscous concrete: damage_viscosity {settings.damage_viscosity:.6g}; '
                      'fixed absolute normalized increment per attempt. Damage and response depend on step size. '
                      'Dissipation uses backward-Euler endpoint energy times accepted damage change; '
                      'inviscid dissipation is reported only as an envelope reference.')
            result, case_results = None, []
            linear_backend = None
            if settings.backend != 'legacy':
                if phase_field_material is not None:
                    raise ValueError('Selectable solid linear backends currently require the continuum Newton solver, not AT1')
                from core.solver.solid_elements.linear_backends import select_backend, FallbackBackend
                from core.solver.solid_elements.solid_run_metadata import source_hash, mesh_hash, save_run_metadata
                linear_backend = FallbackBackend(select_backend(settings.backend, log=run_control.log,
                    registry=backend_validation, source_sha256=source_hash(source_identity or mf_path),
                    mesh_sha256=mesh_hash(dm), cached_ordering=settings.cached_ordering,
                    tolerance=settings.iterative_tolerance, use_pyamg=settings.use_pyamg))
            if phase_field_material is not None and (settings.assembly_workers != 1 or settings.use_numba):
                raise ValueError('Opt-in threaded/JIT assembly requires the continuum Newton solver, not AT1')
            # The same mesh, material parameters and accepted histories are
            # used for all predecessor cases. Frame hinges/solvers are unused.
            for plan in plans or [None]:
                geometry = plan.geometric_nonlinearity if plan is not None else False
                if settings.geometric_nonlinearity is not None:
                    geometry = settings.geometric_nonlinearity
                case_options = options if nonlinear_options is not None or plan is None else plan.options
                case_factors = load_factors if load_factors is not None or plan is None else plan.load_factors
                quadrature = 'eight' if settings.element_type == 'Hex8 B-bar' else settings.quadrature or config.get('quadrature', 'keast14' if geometry else 'four')
                case_name_run = plan.name if plan is not None else case_name
                run_control.begin_case(case_name_run)
                if phase_field_material is not None:
                    from core.solver.solid_elements.phase_field_solver import PhaseFieldSolidSolver, PhaseFieldOptions
                    resolved_phase_options = phase_options
                    if isinstance(resolved_phase_options, dict):
                        resolved_phase_options = PhaseFieldOptions(**resolved_phase_options)
                    solver = PhaseFieldSolidSolver(
                        dm, phase_field_material, quadrature=settings.quadrature or config.get('quadrature', 'keast14'),
                        options=case_options, reinforcement=reinforcement,
                        phase_options=resolved_phase_options,
                        formulation='total_lagrangian' if geometry else 'small_strain')
                else:
                    solver_type = NonlinearSolidSolver
                    if settings.element_type == 'Hex8 B-bar':
                        from core.solver.solid_elements.hex8_solver import NonlinearHex8Solver
                        solver_type = NonlinearHex8Solver
                    solver = solver_type(
                        dm, quadrature=quadrature,
                        options=case_options, reinforcement=reinforcement,
                        geometric_nonlinearity=geometry, run_control=run_control, linear_backend=linear_backend, run_settings=settings)
                from core.solver.solid_elements.solid_newton_globalization import requested_newton_changes
                if phase_field_material is not None and requested_newton_changes(case_options):
                    raise ValueError('Opt-in Newton correction/globalization choices are not supported with AT1')
                dm.solid_solver = solver
                solver.run_control = run_control
                if phase_field_material is None:
                    from core.solver.solid_elements.assembly_acceleration import configure_assembly
                    _configure_selected_assembly(solver, settings, run_control)
                boundary = solver._boundary_values(prescribed_displacements)
                free = solver._free_mask(boundary)
                print(f'Pre-solve: nodes {len(dm.nodes)}; elements {len(dm.elements)}; '
                      f'free/total DOFs {np.count_nonzero(free)}/{dm.total_dofs}; '
                      f'embedded segments {len(solver.bars)}; formulation '
                      f'{"total_lagrangian" if geometry else "small_strain"}; '
                      f'quadrature {solver.elements[0].kinematics.quadrature}')
                print(f'Requested overrides: {settings.metadata()}')
                print(f'Effective Newton options: {asdict(case_options)}')
                effective = plan_metadata(plan, quadrature) if plan is not None else {
                    'name': case_name_run, 'options': asdict(case_options), 'quadrature': quadrature,
                    'geometry': 'total_lagrangian' if geometry else 'small_strain',
                    'load_factors': list(case_factors) if case_factors is not None else list(np.linspace(.1, 1., 10))}
                explicit_sampling = any(getattr(settings,key) is not None for key in
                    ('results_saved','min_saved_states','max_saved_states'))
                storage_plan = plan if plan is not None and (nonlinear_options is None or explicit_sampling) else None
                if storage_plan is None and explicit_sampling:
                    from types import SimpleNamespace
                    storage_plan = SimpleNamespace(results_saved=settings.results_saved or
                        ('Multiple States' if case_options.store_history else 'Final State Only'),
                        min_saved_states=settings.min_saved_states or 1,
                        max_saved_states=0 if settings.max_saved_states is None else settings.max_saved_states,
                        save_positive_disp_only=False)
                effective['options'] = asdict(case_options)
                effective['load_factors'] = list(case_factors) if case_factors is not None else list(np.linspace(.1,1.,10))
                effective['saved_state_selection_applied'] = storage_plan is not None
                effective['results_saved'] = storage_plan.results_saved if storage_plan is not None else (
                    'Multiple States' if case_options.store_history else 'Final State Only')
                effective['min_saved_states'] = storage_plan.min_saved_states if storage_plan is not None else None
                effective['max_saved_states'] = storage_plan.max_saved_states if storage_plan is not None else None
                effective['element_type'] = settings.element_type
                effective['backend'] = linear_backend.name if linear_backend is not None else 'legacy_scipy'
                effective['cpu_threads'] = settings.cpu_threads
                effective['control_method'] = settings.control_method
                if settings.control_method != 'displacement':
                    effective['pseudo_time_definition'] = ('Fixed normalized attempted arc radius; '
                        'terminal attempt uses remaining normalized control distance')
                effective['damage_viscosity'] = settings.damage_viscosity
                effective['stepping_method'] = settings.stepping_method
                effective['material_viscosity_overrides'] = getattr(solver,'material_viscosity_overrides',[])
                effective['assembly'] = getattr(solver, 'solid_assembly_metadata', None)
                dm.solid_run_metadata['effective_settings'].append(effective)
                dm.solid_run_metadata['material_parameters'] = material_parameters(solver)
                if plan is not None:
                    print(f"Solid case: {plan.name}; {plan.load_application}; {plan.kinematics}")
                if plan is not None and plan.control_vector is not None:
                    if settings.control_method != 'displacement':
                        from core.solver.solid_elements.solid_arc_length import solve_arc_length, ArcLengthOptions
                        result = solve_arc_length(solver, plan.reference_load, plan.control_vector,
                            plan.target_displacement, initial_result=result,
                            control_tolerance=plan.control_tolerance,
                            prescribed_displacements=prescribed_displacements,
                            progress_callback=progress_callback, settings=ArcLengthOptions(
                                kind=settings.control_method, initial_fraction=settings.initial_fraction,
                                maximum_fraction=settings.maximum_fraction,
                                minimum_fraction=settings.minimum_step or case_options.minimum_step,
                                target_iterations=settings.target_iterations,
                                maximum_steps=settings.arc_maximum_steps,
                                constraint_tolerance=settings.arc_constraint_tolerance,
                                load_weight=settings.arc_load_weight))
                    else:
                        result = solver.solve_displacement_control(
                            reference_load=plan.reference_load,
                            control_vector=plan.control_vector,
                            target_displacement=plan.target_displacement,
                            control_tolerance=plan.control_tolerance,
                            prescribed_displacements=prescribed_displacements,
                            load_factors=case_factors, initial_result=result,
                            progress_callback=progress_callback)
                else:
                    if settings.control_method != 'displacement':
                        raise ValueError('Arc length requires an existing displacement-control case')
                    if result is not None:
                        raise ValueError('Continuing into a load-control solid case is not supported; use an existing displacement-control case')
                    result = solver.solve(
                        load_vector=plan.reference_load if plan is not None else None,
                        prescribed_displacements=prescribed_displacements,
                        load_factors=case_factors, progress_callback=progress_callback)
                result.accepted_step_count = len(result.steps)
                for step in result.steps:
                    step['case_name'] = case_name_run
                diagnostics = [{k: step[k] for k in step if k not in
                               ('displacements', 'reactions', 'external_loads', 'element_results',
                                'reinforcement_results', 'phase_node_indices', 'phase_values')}
                               for step in result.steps]
                if storage_plan is not None:
                    from core.solver.solid_elements.frame_case import select_saved_steps
                    # Final-only storage still supplies an actual accepted
                    # snapshot to the viewer, never a diagnostics-only record.
                    if result.steps:
                        result.steps[-1].update(
                            displacements=result.displacements.tolist(),
                            reactions=result.reactions.tolist(),
                            element_results=result.element_results,
                            reinforcement_results=result.reinforcement_results)
                    result.steps = select_saved_steps(storage_plan, result.steps)
                case_results.append({'name': case_name_run, 'result': result,
                                     'accepted_step_count': result.accepted_step_count,
                                     'step_diagnostics': diagnostics,
                                     'failed_attempts': list(solver.failed_attempts),
                                     'adaptive_history': getattr(solver,'adaptive_history',None)})
            dm.solid_case_results = case_results
            if len(case_results) > 1:
                result.steps = [step for item in case_results for step in item['result'].steps]
                result.accepted_step_count = sum(item['accepted_step_count'] for item in case_results)
            dm.solid_result = result
            dm.solid_run_metadata.update({'quadrature': solver.elements[0].kinematics.quadrature,
                                      'options': asdict(solver.options),
                                      'failed_attempts': solver.failed_attempts,
                                      'case_chain': [item['name'] for item in case_results],
                                      'case_diagnostics': [{'name': item['name'], 'steps': item['step_diagnostics'],
                                                           'failed_attempts': item['failed_attempts'],
                                                           'adaptive_history': item['adaptive_history']}
                                                          for item in case_results],
                                      'material_models': sorted({type(el.material).__name__ for el in solver.elements}),
                                      'concrete_formulation': ('spatial_AT1_spectral_strain_energy' if phase_field_material is not None
                                          else 'viscous_spectral_strain_energy_split' if any(type(el.material).__name__ == 'ViscoConcreteDamage3D' for el in solver.elements)
                                          else 'spectral_strain_energy_split' if any(type(el.material).__name__ == 'ConcreteDamage3D'
                                                                                  for el in solver.elements) else None)})
            if launch_viewer:
                _launch_viewer(dm, result.element_results, result.displacements)
            return True, dm, result.element_results, result.displacements
        except Exception as exc:
            from core.solver.solid_elements.solid_run_control import SolidRunStopped
            dm.solid_result = getattr(exc, 'partial_result', None) or getattr(getattr(dm, 'solid_solver', None), 'result', None)
            dm.solid_error = str(exc)
            prior = locals().get('case_results', [])
            if dm.solid_result is None and prior:
                dm.solid_result = prior[-1]['result']
            if dm.solid_result is not None:
                partial = dm.solid_result
                # These are independently retained accepted snapshots, rather
                # than successful-export sampling or any uncommitted trial.
                partial.steps = list(run_control.accepted_snapshots)
                partial.converged = False
                partial.completion = 'incomplete'
                partial.accepted_step_count = len(partial.steps)
            dm.solid_case_results = prior
            reason = 'stopped' if isinstance(exc, SolidRunStopped) else 'non_convergence' if isinstance(exc, NonlinearConvergenceError) else 'error'
            run_control.termination_reason = reason
            metadata = getattr(dm, 'solid_run_metadata', {})
            metadata['adaptive_history'] = getattr(getattr(dm,'solid_solver',None),'adaptive_history',None)
            metadata.update(error=str(exc), requested_case=case_name,
                            failed_attempts=getattr(getattr(dm, 'solid_solver', None), 'failed_attempts', []),
                            case_chain=[item['name'] for item in prior])
            dm.solid_run_metadata = metadata
            print(f'Nonlinear solid analysis incomplete ({reason}): {exc}')
            return False, dm, [], None

    if settings.backend != 'legacy':
        dm.solid_error = 'Selectable solid linear backends currently require the continuum nonlinear solver'
        _fail(dm.solid_error)
        return False, dm, [], None
    print("[3/5] Assembling global stiffness matrix...")
    try:
        asm  = SolidAssembler(dm)
        K, P = asm.assemble_system()

        sparsity = 1.0 - K.nnz / (dm.total_dofs ** 2)
        print(f"      Non-zeros: {K.nnz}  |  Sparsity: {sparsity*100:.1f}%")
    except Exception as e:
        import traceback
        traceback.print_exc()
        _fail(f"Assembler error: {e}")
        return False, None, [], None

    print("[4/5] Solving...")
    try:
        U, R = asm.solve()

        max_u = float(np.max(np.abs(U)))
        print(f"      Solution converged. Max displacement: {max_u:.4e} m")

        if max_u > 1e6:
            print("  ⚠️  Warning: huge displacements detected — check units or BCs.")

    except SolverException as se:
        _fail(se.get_message())
        return False, None, [], None
    except Exception as e:
        _fail(f"Solver error: {e}")
        return False, None, [], None

    print("[5/5] Computing element stresses...")
    try:
        stress_results = asm.compute_element_stresses(U)

        vm_vals = [val for s in stress_results for val in s['von_mises']]
        print(f"      Von Mises — min: {min(vm_vals):.4e} Pa  "
              f"max: {max(vm_vals):.4e} Pa")
    except Exception as e:
        _fail(f"Stress recovery error: {e}")
        return False, dm, [], None

    elapsed = time.time() - start
    print("=" * 60)
    print(f"SOLID ANALYSIS COMPLETE — {elapsed:.2f}s")
    print("=" * 60)

    if launch_viewer:
        _launch_viewer(dm, stress_results, U)

    return True, dm, stress_results, U


def _saved_case_plans(dm, case_name, settings):
    """Plan on a copied raw case list when geometry overrides the whole chain."""
    from copy import copy, deepcopy
    from core.solver.solid_elements.frame_case import plan_solid_case, resolve_case_chain
    planning_dm = dm
    if settings.geometric_nonlinearity is not None:
        planning_dm = copy(dm)
        planning_dm.raw = deepcopy(dm.raw)
        for case in planning_dm.raw.get('load_cases', []):
            if case.get('type', 'Linear Static') in ('Linear Static', 'Nonlinear Static'):
                # Plan saved controls independently of the overridden geometry.
                # A saved Linear Static predecessor still has its one increment;
                # its effective continuum geometry is applied to the copied plan.
                case['geom_nonlin'] = 'None'
    plans = [plan_solid_case(planning_dm, case['name'])
             for case in resolve_case_chain(planning_dm.raw, case_name)]
    if planning_dm is not dm:
        for plan in plans:
            original = next(case for case in dm.raw['load_cases'] if case['name'] == plan.name)
            plan.requested_geometry = original.get('geom_nonlin', 'None')
            plan.geometric_nonlinearity = plan.requested_geometry != 'None'
            plan.kinematics = 'total_lagrangian' if plan.geometric_nonlinearity else 'small_strain'
            if plan.geometric_nonlinearity:
                notes = getattr(plan, 'notes', [])
                notes.insert(0, f'Saved {plan.requested_geometry} request uses total-Lagrangian Tet10 continuum kinematics, '
                             'not the protected frame formulation. Reference-strain material laws retain their stated limits.')
                plan.notes = notes
    return plans


def estimate_solid_run(mf_path, case_name='DEAD', mesh_size=0.15,
                       existing_dm=None, reinforcement=None, settings=None,
                       run_control=None, use_case_controls=True, source_identity=None,
                       backend_validation=None, profile_path=None):
    from core.solver.solid_elements.solid_run_estimator import estimate_solid_run as measure_run
    return measure_run(mf_path,case_name,mesh_size,existing_dm,reinforcement,settings,
                       run_control,use_case_controls,source_identity,backend_validation,profile_path)


def run_submodel_analysis(mf_path, selected_ids, case_name="DEAD", mesh_size=0.15, launch_viewer=False):
    """
    Runs the specialized Local Solid Submodel pipeline on selected elements.
    """
    print("=" * 60)
    print("OPENCIVIL — SOLID SUBMODEL ENGINE")
    print(f"Targeting Elements: {selected_ids}")
    print("=" * 60)

    start = time.time()
    results_path = mf_path.replace(".mf", f"_{case_name}_results.json")

    if not os.path.exists(results_path):
        _fail(f"Linear static results not found at {results_path}. Run main solver first!")
        return False, None, [], None

    try:
        print("[1/5] Initializing Data Manager & Linear Results...")
        if __package__:
            from .solid_mesher import SolidMesher, patch_data_manager
        else:
            from solid_mesher import SolidMesher, patch_data_manager

        dm = SolidDataManager(mf_path)
        dm.process_all(case_name=case_name)
        patch_data_manager(dm)

        matrices_path = mf_path.replace(".mf", f"_{case_name}_matrices.json")
        if os.path.exists(matrices_path):
            dm.prep_submodel_boundaries_force_based(
                selected_ids, results_path, matrices_path
            )
        else:
            print(f"  Warning: {os.path.basename(matrices_path)} not found.")
            print(f"  Falling back to displacement-based submodeling.")
            dm.prep_submodel_boundaries(selected_ids, results_path)

        print("[2/5] Meshing Submodel Selection...")
        mesher = SolidMesher(dm, mesh_size=mesh_size)
        mesher.mesh_subset(selected_ids)

        print("[3/5] Assembling Local Stiffness Matrix...")
        asm = SolidAssembler(dm)
        K, P = asm.assemble_system()

        print("[4/5] Solving with Imposed Boundaries...")
        U, R = asm.solve()

        print("[5/5] Computing Element Stresses...")
        stress_results = asm.compute_element_stresses(U)

        elapsed = time.time() - start
        print("=" * 60)
        print(f"SUBMODEL ANALYSIS COMPLETE — {elapsed:.2f}s")
        print("=" * 60)

        if launch_viewer:
            _launch_viewer(dm, stress_results, U)

        return True, dm, stress_results, U

    except Exception as e:
        import traceback
        traceback.print_exc()
        _fail(f"Submodel Error: {e}")
        return False, None, [], None
    
def _launch_viewer(dm, stress_results, U_full):
    """Launches SolidResultsViewer in a PyQt6 window."""
    try:
        from PyQt6.QtWidgets import QApplication
        if __package__:
            from .solid_results_viewer import SolidResultsViewer
        else:
            from solid_results_viewer import SolidResultsViewer

        app = QApplication.instance() or QApplication(sys.argv)
        solid_result = getattr(dm, 'solid_result', None)
        reinforcement_results = getattr(solid_result, 'reinforcement_results', None)
        viewer = SolidResultsViewer(dm, stress_results, U_full=U_full,
                                    reinforcement_results=reinforcement_results,
                                    steps=getattr(solid_result, 'steps', None))
        viewer.show()

        if not QApplication.instance():
            sys.exit(app.exec())
        else:
            app.exec()

    except ImportError as e:
        print(f"  Viewer unavailable (missing dependency): {e}")
    except Exception as e:
        print(f"  Viewer error: {e}")

def _fail(msg):
    import builtins
    from core.solver.solid_elements.solid_run_control import _active_control
    observer = _active_control.get()
    print = observer.log if observer is not None else builtins.print
    print("\n" + "!" * 60)
    print(f"SOLID ANALYSIS FAILED: {msg}")
    print("!" * 60 + "\n")

if __name__ == "__main__":
    mf = sys.argv[1] if len(sys.argv) > 1 else "test.mf"

    success, dm, results, displacement = run_solid_analysis(
        mf_path       = mf,
        case_name     = "DEAD",
        mesh_size     = 0.15,
        launch_viewer = True
    )

    if not success:
        sys.exit(1)
