import sys
import os
import time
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


def _mesh_frame_model(dm, mesh_size):
    # Native solid meshes do not need Gmsh or the frame-to-volume bridge.
    if __package__:
        from .solid_mesher import SolidMesher, patch_data_manager
    else:
        from solid_mesher import SolidMesher, patch_data_manager
    patch_data_manager(dm)
    SolidMesher(dm, mesh_size=mesh_size).mesh_all()

def run_mesh_only(mf_path, case_name="DEAD", mesh_size=0.15):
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

    print("[2/2] Meshing frame elements → Tet10 solid...")
    try:
        if not dm.elements:
            _mesh_frame_model(dm, mesh_size)
        print(f"      {len(dm.nodes)} solid nodes, "
              f"{len(dm.elements)} Tet10 elements, "
              f"{dm.total_dofs} DOFs.")
    except Exception as e:
        _fail(f"Mesher error: {e}")
        return False, None

    print("=" * 60)
    print("MESH PREVIEW READY")
    print("=" * 60)

    return True, dm

def run_solid_analysis(mf_path, case_name="DEAD",
                       mesh_size=0.15,
                       existing_dm=None,
                       launch_viewer=False,
                       nonlinear=False, nonlinear_options=None,
                       reinforcement=None, load_factors=None,
                       prescribed_displacements=None, result_path=None,
                       progress_callback=None):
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
        nonlinear     : opt in to the independent small-strain material solver
        nonlinear_options : NewtonOptions or a dictionary of its fields
        reinforcement : optional perfect-bond bar segment definitions
        load_factors  : quasi-static path factors; default ten increments
        prescribed_displacements : global DOF -> final value or path callback
        result_path   : optional nonlinear result JSON, including point histories
        progress_callback : optional (message, percent) accepted/rejected-step notifications

    Returns:
        (success, dm, stress_results, U)
        success        : bool
        dm             : SolidDataManager (has .nodes, .elements)
        stress_results : list of dicts {id, stress, von_mises}  or [] on failure
    """

    print("=" * 60)
    print("OPENCIVIL — SOLID FEM ENGINE")
    print(f"Target : {os.path.basename(mf_path)}")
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

        print("[2/5] Meshing frame elements → Tet10 solid...")
        try:
            if not dm.elements:
                _mesh_frame_model(dm, mesh_size)
            print(f"      {len(dm.nodes)} solid nodes, "
                  f"{len(dm.elements)} Tet10 elements, "
                  f"{dm.total_dofs} DOFs.")
        except Exception as e:
            _fail(f"Mesher error: {e}")
            return False, None, [], None

    if hasattr(dm, 'solid_result'):
        dm.solid_result = None
    if hasattr(dm, 'solid_solver'):
        dm.solid_solver = None
    dm.solid_error = None
    config = getattr(dm, 'raw', {}).get('solid_analysis', {})
    nonlinear = bool(nonlinear or config.get('nonlinear', False))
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
            solver = NonlinearSolidSolver(dm, quadrature=config.get('quadrature', 'four'),
                                          options=options, reinforcement=reinforcement)
            dm.solid_solver = solver
            result = solver.solve(prescribed_displacements=prescribed_displacements,
                                  load_factors=load_factors, progress_callback=progress_callback)
            dm.solid_result = result
            if result_path is not None:
                save_result(result_path, dm, result,
                            metadata={'quadrature': config.get('quadrature', 'four'),
                                      'options': asdict(options),
                                      'failed_attempts': solver.failed_attempts,
                                      'concrete_formulation': 'spectral_strain_energy_split'})
            if launch_viewer:
                _launch_viewer(dm, result.element_results, result.displacements)
            return True, dm, result.element_results, result.displacements
        except NonlinearConvergenceError as exc:
            dm.solid_result = exc.partial_result
            dm.solid_error = str(exc)
            _fail(f'Nonlinear solid analysis: {exc}')
            return False, dm, [], None
        except Exception as exc:
            dm.solid_error = str(exc)
            _fail(f'Nonlinear solid analysis: {exc}')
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
                                    reinforcement_results=reinforcement_results)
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
