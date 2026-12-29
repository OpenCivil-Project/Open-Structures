import os
from core.model import StructuralModel
from core.solver.linear_static.main_engine import run_linear_static_analysis
from core.solver.modal.modal_engine import run_modal_analysis
import json
from core.solver.RSA.rsa_engine import RSAEngine
from core.model_history import HistoryStore, atomic_save_model

_active_model = None

def _save_project_model(model):
    """Record project saves; solver-only copies remain outside this history."""
    filepath = model.active_model_path
    history = HistoryStore(filepath)
    try:
        if os.path.isfile(filepath):
            history.record_file("Existing saved model")
    except Exception as error:
        print(f"History unavailable: {error}")
    atomic_save_model(model, filepath)
    try:
        history.record_file("Saved from script")
    except Exception as error:
        print(f"Model saved, but history could not be recorded: {error}")

def wipe():
    """Clears the current model from memory (Essential for scripting)."""
    global _active_model
    _active_model = None
    print(" -> Model wiped from memory.")

def project(name, base_dir):
    """Creates a new OpenCivil project and sets it as the active model."""
    global _active_model
    
    _active_model = StructuralModel(name=name)
    
    proj_dir = os.path.normpath(os.path.join(base_dir, name))
    os.makedirs(proj_dir, exist_ok=True)
    
    model_path = os.path.join(proj_dir, f"{name}.mf")
    
    _active_model.active_project_dir = proj_dir
    _active_model.active_model_path = model_path
    
    _save_project_model(_active_model)
    print(f" -> Project '{name}' ready at: {proj_dir}")

def open_model(filepath):
    """Loads an existing .mf file into the active model."""
    global _active_model
    
    filepath = os.path.normpath(filepath)
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"Error: File not found: {filepath}")
        
    proj_name = os.path.splitext(os.path.basename(filepath))[0]
    model = StructuralModel(name=proj_name)
    model.load_from_file(filepath)
    
    proj_dir = os.path.dirname(os.path.abspath(filepath))
    model.active_project_dir = proj_dir
    model.active_model_path = filepath
    _active_model = model
    
    print(f" -> Loaded '{_active_model.name}' | Nodes: {len(_active_model.nodes)}, Elements: {len(_active_model.elements)}")

def save():
    """Saves the active model to its file path."""
    global _active_model
    if _active_model is None or not hasattr(_active_model, 'active_model_path'):
        raise RuntimeError("No active project to save. Run 'project()' first.")
    
    _save_project_model(_active_model)
    print(f" -> Saved to: {_active_model.active_model_path}")

def get_active_model():
    """Internal helper function used by other API files to get the current model."""
    global _active_model
    if _active_model is None:
        raise RuntimeError("No active model! Call 'project()' or 'open_model()' first.")
    return _active_model

def solve(case_name):
    """Solve the script's active model, preserving the legacy API return value."""
    if _active_model is None:
        raise RuntimeError("No active project to solve. Run 'project()' first.")
    solve_model(_active_model, case_name)


def solve_model(model, case_name):
    """Run existing API solver routes against an explicitly supplied model.

    This never changes the script session. Nonlinear, LTHA and native buckling
    require desktop prerequisite orchestration and are not supported here yet.
    Return backend success; select result files only after a successful run.
    """
    if model is None:
        raise RuntimeError("No active model to solve.")
    
    if case_name not in model.load_cases:
        raise ValueError(f"Error: Load case '{case_name}' not found. Define it first.")
        
    case = model.load_cases[case_name]
    supported = case.case_type in ("Linear Static", "Modal", "Response Spectrum", "Staged Analysis")
    supported = supported or (case.case_type == "Buckling" and
                             getattr(model, "analysis_engine", "native") == "opensees")
    if not supported:
        raise NotImplementedError(
            f"Standalone solve for '{case.case_type}' is not supported yet; "
            "use the desktop analysis workflow for its prerequisites.")
    for label, name in (("Model name", model.name), ("Case name", case_name)):
        if (not isinstance(name, str) or not name.strip() or
                any(char in "/\\" or ord(char) < 32 for char in name)):
            raise ValueError(f"{label} must not contain path separators or control characters")
    model_path = getattr(model, "active_model_path", None) or getattr(model, "file_path", None)
    if not model_path:
        raise RuntimeError("Save the model to a project before solving.")
    model.active_model_path = model_path
    project_dir = getattr(model, "active_project_dir", None) or os.path.dirname(os.path.abspath(model_path))
    model.active_project_dir = project_dir
    
    out_path = os.path.join(project_dir, f"{model.name}_{case_name}_results.json")
    # Invalidate static result selection before saving/running: a failed save
    # or backend can leave a previous successful file at out_path.
    model.active_results_path = None
    if case.case_type == "Modal":
        model.active_modal_results_path = None
    
    _save_project_model(model)
    
    print(f"\n -> Solving Case: '{case_name}' [{case.case_type}]...")

    solve_input_path = model.active_model_path
    solve_out_path = out_path
    mesh_info = None
    if (
        case.case_type in ("Linear Static", "Modal")
        and hasattr(model, "has_solver_mesh")
        and model.has_solver_mesh()
    ):
        mesh_info = model.write_solver_copy(model.active_model_path)
        if mesh_info:
            solve_input_path = mesh_info["dest_path"]
            solve_out_path = os.path.join(mesh_info["work_dir"], os.path.basename(out_path))

    def _finalize_mesh_output(ok):
        if not mesh_info:
            return
        from app.solver_mesh_remap import remap_results_file, finalize_mesh_dir
        import shutil
        if ok and os.path.exists(solve_out_path):
            remap_results_file(solve_out_path, list(model.nodes.keys()), dest_dir=project_dir)
            if os.path.exists(out_path):
                os.remove(out_path)
            shutil.move(solve_out_path, out_path)
        finalize_mesh_dir(mesh_info["work_dir"], mesh_info["dest_path"])
    
    if case.case_type == "Linear Static":
        success = run_linear_static_analysis(
            solve_input_path, solve_out_path, target_case_name=case_name)
        _finalize_mesh_output(success)
        if success:
            model.active_results_path = out_path
            print(f"\u2705 SUCCESS! Static results saved to:\n   {out_path}")
        else:
            print("\u274C LINEAR STATIC FAILED. Check the output logs.")
        return bool(success)
        
    elif case.case_type == "Staged Analysis":
        from core.solver.staged_analysis import run_staged_analysis
        success = run_staged_analysis(model.active_model_path, out_path, case_name)
        if success:
            model.active_results_path = out_path
            print(f"SUCCESS! Staged results saved to:\n   {out_path}")
        else:
            print("STAGED ANALYSIS FAILED. Accepted earlier stages remain in the result file.")
        return bool(success)

    elif case.case_type == "Modal":
                                                                        
        success = run_modal_analysis(solve_input_path, solve_out_path, target_case_name=case_name)
        _finalize_mesh_output(success)
        
        if success:
            model.active_modal_results_path = out_path
            model.active_results_path = out_path
            print(f"\u2705 MODAL SUCCESS! Results saved to:\n   {out_path}")
        else:
            print("\u274C MODAL FAILED. Check the output logs.")
        return bool(success)
            
    elif case.case_type == "Buckling" and getattr(model, "analysis_engine", "native") == "opensees":
        from core.opensees_port.os_buckling import run_opensees_buckling
        with open(model.active_model_path, "r", encoding="utf-8") as source:
            data = json.load(source)
        success = run_opensees_buckling(data, out_path, case_name)
        if success:
            model.active_results_path = out_path
            print(f"OpenSees buckling results saved to:\n   {out_path}")
        return bool(success)

    elif case.case_type == "Response Spectrum":
                                                        
        modal_path = getattr(model, 'active_modal_results_path', None)
        if not modal_path or not os.path.exists(modal_path):
            raise FileNotFoundError(
                f"\n❌ ERROR: Modal results not found for RSA case '{case_name}'. "
                "\nPlease run 'oc.solve(\"<YOUR_MODAL_CASE>\")' before running Response Spectrum Analysis."
            )
            
        print(" -> Initializing RSA Engine...")
        
        engine = RSAEngine(modal_results_path=modal_path, model_data=model.__dict__)
        
        direction_map = {"U1": "X", "U2": "Y", "U3": "Z"}
        direction_code = case.rsa_loads[0][0]              
        direction = direction_map.get(direction_code, "X")
        func_name = case.rsa_loads[0][1]                            
        
        results = engine.run(
            function_name=func_name, 
            direction=direction, 
            modal_comb=case.modal_comb, 
            damping_ratio=case.modal_damping
        )
        
        with open(out_path, 'w') as f:
            json.dump(results, f, indent=4)
        model.active_results_path = out_path
            
        print(f"✅ RSA SUCCESS! Dynamic envelope saved to:\n   {out_path}")
        
        return True
