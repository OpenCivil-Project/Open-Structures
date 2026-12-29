import sys
import os
import traceback
import json
import numpy as np
import copy
from PyQt6.QtCore import QThread, pyqtSignal
import os
import glob

def purge_old_project_files(input_path):
    """
    Wipes old analysis files to prevent ghost load cases in UI dialogs.
    Only targets files sharing the exact base name of the current .mf file.
    """
    base_path = input_path.replace(".mf", "")
    
    search_patterns = [
        f"{base_path}_*_results.json",
        f"{base_path}_*_matrices.json"
    ]
    
    for pattern in search_patterns:
        for file_to_delete in glob.glob(pattern):
            try:
                os.remove(file_to_delete)
                print(f"Purged old result: {file_to_delete}")
            except PermissionError:
                print(f"Warning: Could not delete {file_to_delete}. It might be open in Excel or a text editor.")
            except Exception as e:
                print(f"Warning: Error deleting {file_to_delete}: {e}")

current_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.dirname(current_dir)
if root_dir not in sys.path: sys.path.append(root_dir)
# Keep the legacy solver aliases available in their previous search order without
# importing every engine. In particular, progress must resolve before a solve.
solver_dir = os.path.join(root_dir, "core", "solver")
for search_path in (
    os.path.join(solver_dir, "linear_static"),
    os.path.join(solver_dir, "modal"),
    solver_dir,
    os.path.join(solver_dir, "RSA"),
    os.path.join(root_dir, "core"),
    os.path.join(solver_dir, "LTHA"),
    os.path.join(solver_dir, "buckling"),
):
    if search_path not in sys.path:
        sys.path.append(search_path)
from core.model import StructuralModel


# Keep these public callables so existing callers and worker tests can replace
# an engine. Local imports also remain visible to the frozen build collector.
def run_linear_static_analysis(*args, **kwargs):
    from core.solver.linear_static.main_engine import run_linear_static_analysis as run
    return run(*args, **kwargs)


def run_modal_analysis(*args, **kwargs):
    from core.solver.modal.modal_engine import run_modal_analysis as run
    return run(*args, **kwargs)


def RSAEngine(*args, **kwargs):
    from core.solver.RSA.rsa_engine import RSAEngine as engine
    return engine(*args, **kwargs)


def run_ltha_analysis(*args, **kwargs):
    from core.solver.LTHA.ltha_engine import run_ltha_analysis as run
    return run(*args, **kwargs)


def run_buckling_analysis(*args, **kwargs):
    from core.solver.buckling.buckling_engine import run_buckling_analysis as run
    return run(*args, **kwargs)


def run_nonlinear_analysis(*args, **kwargs):
    from core.solver.linear_static.nonlinear_engine import run_nonlinear_analysis as run
    return run(*args, **kwargs)


def _opensees_static(input_path, output_path, name, progress):
    """The OpenSees runner owns the preload chain in its target domain."""
    ok = run_nonlinear_analysis(input_path, output_path, name, progress_callback=progress)
    try:
        with open(output_path, encoding="utf-8") as stream:
            result = json.load(stream)
    except (OSError, ValueError) as exc:
        return False, "failed", f"{name}: OpenSees did not write readable results: {exc}"
    info = result.get("info") or {}
    if ok and result.get("status") == "SUCCESS":
        preloads = [v["case"] for v in info.get("verified_cases",()) if v["role"]=="internal preload" and v["status"]=="balanced"]
        note = " Internal preload verified: "+", ".join(preloads)+"." if preloads else ""
        return True, "complete", f"{name}: analysis complete; static equilibrium checked."+note
    failure = next(iter(info.get("failed_steps") or []), {})
    if not isinstance(failure, dict):
        failure = {"reason": str(failure)}
    location = str(failure.get("case") or name)
    if location != name:
        location += f" (preload for {name})"
    for key in ("member", "element", "step", "component"):
        if key in failure:
            location += f", {key} {failure[key]}"
    reason = failure.get("reason") or failure.get("message") or result.get("error") or failure
    outcome = info.get("analysis_outcome", "failed")
    return False, outcome, f"{location}: {outcome}. {reason}"


def _format_th_result(output_path, name, ok):
    with open(output_path, encoding="utf8") as stream:
        result = json.load(stream)
    outcome = result["info"]["analysis_outcome"]
    message = f"{name}: {outcome}"
    if result["status"] == "INCOMPLETE":
        message += f" at t = {result['info']['stopped_time_s']:.3f} s; partial history saved"
    return ok, outcome, message + ". " + (result.get("error") or "")


def _native_th(worker, output, name, progress):
    from core.solver.LTHA.native_th_engine import run_native_time_history
    ok = run_native_time_history(
        worker.input_path, output, name, progress, cancel_check=worker.isInterruptionRequested
    )
    return _format_th_result(output, name, ok)


def _opensees_th(worker, output, name, progress):
    from core.opensees_port.os_time_history import run_opensees_time_history
    with open(worker.input_path, encoding="utf-8-sig") as stream:
        raw = json.load(stream)
    if (raw.get("info") or {}).get("analysis_engine") != "opensees":
        raise ValueError("Time History requires the OpenSees analysis engine.")
    marker = getattr(worker, "transient_marker", None)
    if marker:
        open(marker, "a").close()
    try:
        ok = run_opensees_time_history(raw, output, name, progress, cancel_check=worker.isInterruptionRequested)
    finally:
        if marker and os.path.exists(marker):
            os.remove(marker)
    return _format_th_result(output, name, ok)


def _opensees_th_chain(worker, output_map, terminal_name, progress):
    from core.opensees_port.os_time_history import run_opensees_time_history_chain
    with open(worker.input_path, encoding="utf-8-sig") as stream:
        raw = json.load(stream)
    if (raw.get("info") or {}).get("analysis_engine") != "opensees":
        raise ValueError("Time History requires the OpenSees analysis engine.")
    marker = getattr(worker, "transient_marker", None)
    if marker:
        open(marker, "a").close()
    try:
        results_ok = run_opensees_time_history_chain(
            raw, output_map, terminal_name, progress, cancel_check=worker.isInterruptionRequested
        )
    finally:
        if marker and os.path.exists(marker):
            os.remove(marker)
    return {
        cname: _format_th_result(out_path, cname, bool(results_ok.get(cname, False)))
        for cname, out_path in output_map.items()
    }


def run_staged_analysis(*args, **kwargs):
    from core.solver.staged_analysis import run_staged_analysis as run
    return run(*args, **kwargs)


def _order_for_chaining(run_sequence, load_cases):
    """
    Stable reorder of run_sequence so that any Nonlinear Static case with
    a 'continue_from_case' dependency runs AFTER the case it depends on.
    Everything else keeps its original relative order (Kahn's algorithm
    over just the dependency edges; cases with no dependency are treated
    as already-satisfied and emitted in their original order).

    A cycle (A continues from B, B continues from A -- directly or via a
    longer chain) or a dependency on a case that isn't in run_sequence at
    all raises immediately: silently ignoring it would mean the "chained"
    case actually runs with prior_case_state=None, which the engine
    already rejects with a clear error -- better to catch it here with
    the full chain visible.
    """
    from core.opensees_port.os_case_scope import time_history_subtype
    deps = {}
    for name in run_sequence:
        case_obj = load_cases.get(name)
        c_type = getattr(case_obj, 'case_type', None)
        is_nl_th = (c_type == "Time History" and time_history_subtype(case_obj) == "Nonlinear")
        if c_type != "Nonlinear Static" and not is_nl_th:
            continue
        dep = getattr(case_obj, 'continue_from_case', None)
        if dep:
            deps[name] = dep

    ordered = []
    visiting = set()
    visited = set()

    def _visit(name, chain):
        if name in visited:
            return
        if name in visiting:
            raise ValueError(
                f"Load Case Chaining cycle detected: {' -> '.join(chain + [name])}. "
                f"A case cannot (even indirectly) continue from itself."
            )
        dep = deps.get(name)
        if dep is not None:
            if dep not in run_sequence:
                raise ValueError(
                    f"Load Case '{name}' is set to continue from '{dep}', but "
                    f"'{dep}' is not part of this batch run."
                )
            visiting.add(name)
            _visit(dep, chain + [name])
            visiting.discard(name)
        visited.add(name)
        ordered.append(name)

    for name in run_sequence:
        _visit(name, [])

    return ordered

def _collect_chain_ancestors(case_name, load_cases, path=None):
    """
    Standalone-run equivalent of _order_for_chaining: walks
    'continue_from_case' pointers BACKWARD from case_name to find every
    prerequisite Nonlinear Static case that must run first, regardless
    of what order cases happen to sit in load_cases (a dict has no
    inherent run order, so this never depends on it). Mirrors the
    existing "Response Spectrum silently runs its Modal case first"
    pattern used elsewhere in this file.

    Returns ancestors OLDEST-FIRST (run them in this order, then run
    case_name itself last). Does not include case_name. Raises
    ValueError on a cycle or a dependency that doesn't exist.
    """
    if path is None:
        path = [case_name]

    case_obj = load_cases.get(case_name)
    if case_obj is None:
        raise ValueError(f"Load Case '{case_name}' not found in the model.")

    dep = getattr(case_obj, 'continue_from_case', None)
    if not dep:
        return []
    if dep not in load_cases:
        raise ValueError(f"Load Case '{case_name}' continues from '{dep}', which does not exist.")
    if dep in path:
        raise ValueError(f"Load Case Chaining cycle detected: {' -> '.join(path + [dep])}.")

    return _collect_chain_ancestors(dep, load_cases, path + [dep]) + [dep]

class SolverWorker(QThread):
    signal_finished = pyqtSignal(bool, str)
    signal_progress = pyqtSignal(str, int)                    

    def __init__(self, input_path, output_path, case_type="Linear Static", case_name="DEAD"):
        super().__init__()
        self.input_path = input_path
        self.output_path = output_path
        self.case_type = case_type
        self.case_name = case_name 

    def run(self):
        try:
            self.signal_progress.emit("Preparing analysis engine...", 1)
            print(f"Worker: Starting {self.case_type} Engine on {self.input_path} (Case: {self.case_name})...")
            success = False
                                                                            
            self.batch_failed_steps = []
                                                                          
            self.batch_case_failures = []
            if self.case_type == "Time History":
                from progress import make_callback
                with open(self.input_path, encoding="utf-8-sig") as stream:
                    eng = (json.load(stream).get("info") or {}).get("analysis_engine", "native")
                cb = make_callback(self.signal_progress.emit)
                if eng == "opensees":
                    ok, outcome, message = _opensees_th(self, self.output_path, self.case_name, cb)
                else:
                    ok, outcome, message = _native_th(self, self.output_path, self.case_name, cb)
                # The first signal argument tells the desktop whether it can open results.
                self.signal_finished.emit(ok or outcome in ("incomplete", "collapse_limit_reached", "cancelled"), message)
                return

            # A single OpenSees static job writes its own result and replays
            # preload in memory. Keep independently requested sibling results.
            single_os = False
            if self.case_type == "Nonlinear Static":
                with open(self.input_path, encoding="utf-8-sig") as stream:
                    single_os = (json.load(stream).get("info") or {}).get("analysis_engine") == "opensees"
            if single_os:
                from progress import make_callback
                ok, _, message = _opensees_static(self.input_path, self.output_path, self.case_name,
                                                   make_callback(self.signal_progress.emit))
                self.signal_finished.emit(ok, message)
                return
            print("Worker: Deleting old analysis files...")
            purge_old_project_files(self.input_path)

            if self.case_type == "Batch Run": 
                from progress import make_callback
                cb = make_callback(self.signal_progress.emit)
                cb("Worker: Initializing Global Batch Runner...", 5)
                
                temp_model = StructuralModel("Temp")
                try:
                    temp_model.load_from_file(self.input_path)
                except Exception as e:
                    raise Exception(f"Failed to load model data: {e}")

                from core.staged_analysis import validate_staged_combination_dependencies
                validate_staged_combination_dependencies(temp_model.load_cases, temp_model.load_combos)

                base_path = self.input_path.replace(".mf", "")
                
                static_cases = []
                modal_cases = []
                other_cases = []
                
                if hasattr(temp_model, 'load_cases') and temp_model.load_cases:
                    for c_name, c_obj in temp_model.load_cases.items():
                        c_type = getattr(c_obj, 'case_type', 'Linear Static')
                        if c_type == "Linear Static":
                            static_cases.append(c_name)
                        elif c_type == "Modal":
                            modal_cases.append(c_name)
                        else:
                            other_cases.append(c_name)
                        
                run_sequence = static_cases + modal_cases + other_cases

                try:
                    run_sequence = _order_for_chaining(run_sequence, temp_model.load_cases)
                except ValueError as e:
                    raise Exception(f"Load Case Chaining error: {e}")

                total_cases = len(run_sequence)
                if total_cases == 0: total_cases = 1 

                case_states = {}
                excluded_from_combos = {}
                self.batch_case_details = {}
                completed_th = set()
                from core.opensees_port.os_case_scope import time_history_subtype

                for idx, base_case_name in enumerate(run_sequence):
                    base_case_obj = temp_model.load_cases.get(base_case_name)
                    c_type = getattr(base_case_obj, 'case_type', 'Linear Static')
                    
                    progress_val = 10 + int((idx / total_cases) * 40)
                    cb(f"Batch Runner: Solving '{base_case_name}' ({c_type})...", progress_val)
                    
                    case_output_path = f"{base_path}_{base_case_name}_results.json"
                    
                    if c_type == "Linear Static":
                        run_linear_static_analysis(self.input_path, case_output_path, base_case_name, progress_callback=cb)
                    elif c_type == "Staged Analysis":
                        stage_success = run_staged_analysis(
                            self.input_path, case_output_path, base_case_name, progress_callback=cb,
                            cancel_check=self.isInterruptionRequested)
                        if not stage_success:
                            self.batch_case_failures.append({"case": base_case_name,
                                                             "message": "Staged sequence stopped; accepted stages are retained."})
                            raise RuntimeError(f"Staged sequence '{base_case_name}' stopped; later batch cases were not run.")

                    elif c_type == "Time History":
                        if getattr(temp_model, "analysis_engine", "native") != "opensees":
                            ok, outcome, message = _native_th(self, case_output_path, base_case_name, cb)
                            self.batch_case_details[base_case_name] = {"status": outcome, "message": message}
                            excluded_from_combos[base_case_name] = f"{base_case_name}: transient case"
                            if not ok:
                                self.batch_case_failures.append({
                                    "case": base_case_name,
                                    "message": message,
                                    "transient_history": outcome in ("incomplete", "cancelled"),
                                })
                            cb(message, progress_val)
                            if outcome == "cancelled":
                                self.signal_finished.emit(True, message)
                                return
                            continue
                        if base_case_name in completed_th:
                            continue
                        batch_chain = [base_case_name]
                        if time_history_subtype(base_case_obj) == "Nonlinear":
                            cur_tail = base_case_name
                            while True:
                                nxt = next(
                                    (
                                        cand for cand in run_sequence[idx + 1 :]
                                        if cand not in completed_th
                                        and cand not in batch_chain
                                        and getattr(temp_model.load_cases.get(cand), "case_type", None) == "Time History"
                                        and time_history_subtype(temp_model.load_cases.get(cand)) == "Nonlinear"
                                        and getattr(temp_model.load_cases.get(cand), "continue_from_case", None) == cur_tail
                                    ),
                                    None,
                                )
                                if nxt is None:
                                    break
                                batch_chain.append(nxt)
                                cur_tail = nxt
                        output_map = {c: f"{base_path}_{c}_results.json" for c in batch_chain}
                        chain_results = _opensees_th_chain(self, output_map, batch_chain[-1], cb)
                        cancelled_msg = None
                        for c_item in batch_chain:
                            completed_th.add(c_item)
                            ok, outcome, message = chain_results[c_item]
                            self.batch_case_details[c_item] = {"status": outcome, "message": message}
                            # A dynamic history has no single simultaneous static combination state.
                            excluded_from_combos[c_item] = f"{c_item}: transient case"
                            if not ok:
                                self.batch_case_failures.append({
                                    "case": c_item,
                                    "message": message,
                                    "transient_history": outcome in ("incomplete", "cancelled", "collapse_limit_reached"),
                                })
                            cb(message, progress_val)
                            if outcome == "cancelled" and cancelled_msg is None:
                                cancelled_msg = message
                        if cancelled_msg is not None:
                            self.signal_finished.emit(True, cancelled_msg)
                            return
                        continue
                    elif c_type == "Nonlinear Static":
                        if getattr(temp_model, "analysis_engine", "native") == "opensees":
                            ok, outcome, message = _opensees_static(self.input_path, case_output_path, base_case_name, cb)
                            self.batch_case_details[base_case_name] = {"status":outcome,"message":message}
                            if not ok:
                                self.batch_case_failures.append({"case": base_case_name, "message": message})
                            if outcome != "complete":
                                excluded_from_combos[base_case_name] = message
                            cb(message, progress_val)
                            continue
                        try:
                            ancestors = _collect_chain_ancestors(base_case_name, temp_model.load_cases)
                        except ValueError as e:
                            self.batch_case_failures.append({"case": base_case_name, "message": str(e)})
                            cb(f"      ERROR: '{base_case_name}' skipped - {e}", progress_val)
                            continue

                        chain_failed = False
                        for anc_name in ancestors:
                            if anc_name not in case_states:
                                anc_output_path = f"{base_path}_{anc_name}_results.json"
                                anc_dep = getattr(temp_model.load_cases.get(anc_name), 'continue_from_case', None)
                                anc_prior = case_states.get(anc_dep) if anc_dep else None
                                cb(f"Batch Runner: Running prerequisite case '{anc_name}' for '{base_case_name}'...", progress_val)
                                anc_success = run_nonlinear_analysis(
                                    self.input_path, anc_output_path, anc_name, progress_callback=cb,
                                    prior_case_state=anc_prior, case_states_out=case_states
                                )
                                if not anc_success:
                                    chain_failed = True
                                    break

                        if chain_failed:
                            self.batch_case_failures.append({
                                "case": base_case_name,
                                "message": f"Prerequisite chain failed to complete for '{base_case_name}'."
                            })
                            cb(f"      ERROR: '{base_case_name}' skipped - prerequisite chain failed.", progress_val)
                            continue

                        continue_from = getattr(base_case_obj, 'continue_from_case', None)
                        prior_state = case_states.get(continue_from) if continue_from else None

                        run_nonlinear_analysis(self.input_path, case_output_path, base_case_name,
                                                progress_callback=cb, prior_case_state=prior_state,
                                                case_states_out=case_states)

                        try:
                            with open(case_output_path, 'r') as f:
                                case_data = json.load(f)

                            if case_data.get("status") == "FAILED":
                                                                             
                                err = case_data.get("error", {})
                                err_msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                                self.batch_case_failures.append({"case": base_case_name, "message": err_msg})
                                cb(f"      ERROR: '{base_case_name}' did not complete - {err_msg}", progress_val)
                            else:
                                case_failed = case_data.get("info", {}).get("failed_steps", [])
                                for fs in case_failed:
                                    entry = dict(fs) if isinstance(fs, dict) else {"step": fs, "error": 0.0}
                                    entry["case"] = base_case_name
                                    self.batch_failed_steps.append(entry)
                                if case_failed:
                                    cb(f"      WARNING: '{base_case_name}' finished with {len(case_failed)} unconverged step(s).", progress_val)
                        except Exception as e:
                            print(f"Warning: could not read failed_steps for case '{base_case_name}': {e}")
                        
                    elif c_type == "Modal":
                        run_modal_analysis(self.input_path, case_output_path, progress_callback=cb)
                        
                    elif c_type == "Buckling":
                        
                        temp_static_name = f"{base_case_name}_STATIC_TEMP"
                        
                        with open(self.input_path, 'r') as f:
                            raw_data = json.load(f)

                        if raw_data.get("info", {}).get("analysis_engine", "native") == "opensees":
                            from core.opensees_port.os_buckling import run_opensees_buckling
                            run_opensees_buckling(raw_data, case_output_path, base_case_name, cb)
                            continue

                        cases = raw_data.get("load_cases", {})
                        buckling_loads = [("DEAD", 1.0)]
                        
                        if isinstance(cases, dict):
                            buckling_loads = cases.get(base_case_name, {}).get("loads", buckling_loads)
                            orig_buckling = cases.get(base_case_name)
                                                                                  
                            raw_data["load_cases"] = {
                                temp_static_name: {"name": temp_static_name, "type": "Linear Static", "loads": buckling_loads, "p_delta": False}
                            }
                            if orig_buckling: 
                                raw_data["load_cases"][base_case_name] = orig_buckling
                                
                        elif isinstance(cases, list):
                            orig_buckling = None
                            for c in cases:
                                if c.get("name") == base_case_name:
                                    buckling_loads = c.get("loads", buckling_loads)
                                    orig_buckling = c
                                    break
                                                                                  
                            raw_data["load_cases"] = [
                                {"name": temp_static_name, "type": "Linear Static", "loads": buckling_loads, "p_delta": False}
                            ]
                            if orig_buckling: 
                                raw_data["load_cases"].append(orig_buckling)

                        temp_model_path = self.input_path.replace(".mf", f"_{base_case_name}_TEMP.mf")
                        with open(temp_model_path, 'w') as f:
                            json.dump(raw_data, f, indent=4)

                        temp_res = f"{base_path}_{temp_static_name}_results.json"
                        temp_mat = f"{base_path}_{temp_static_name}_matrices.json"

                        cb("Worker: Generating pure baseline forces...", progress_val)
                        run_linear_static_analysis(temp_model_path, temp_res, temp_static_name, progress_callback=cb)
                        
                        run_buckling_analysis(temp_model_path, case_output_path, temp_res, temp_mat, case_name=base_case_name, progress_callback=cb)

                        for tmp in [temp_model_path, temp_res, temp_mat]:
                            if os.path.exists(tmp):
                                try: os.remove(tmp)
                                except: pass

                    elif c_type in ["Response Spectrum", "LTHA"]:
                        modal_case_name = "MODAL"           
                        if hasattr(base_case_obj, 'modal_case') and base_case_obj.modal_case:
                            modal_case_name = base_case_obj.modal_case
                            
                        modal_output_path = f"{base_path}_{modal_case_name}_results.json"
                        
                        cb(f"Batch Runner: Generating fresh Modal results '{modal_case_name}'...", progress_val)
                        run_modal_analysis(self.input_path, modal_output_path, target_case_name=modal_case_name, progress_callback=cb)
                        
                        if c_type == "Response Spectrum":
                            engine = RSAEngine(modal_output_path, temp_model.__dict__)
                            shear_results, disp_results, summary_items = [], [], []
                            reac_results = []
                            shell_force_results = []
                            rsa_detailed_tables = {}
                            fx_results, fy_results, fz_results = [], [], []
                            mx_results, my_results, mz_results = [], [], []

                            if hasattr(base_case_obj, 'rsa_loads') and base_case_obj.rsa_loads:
                                modal_comb = getattr(base_case_obj, 'modal_comb', 'SRSS')
                                all_rsa_directions = []
                                
                                for u_dir, func, scale in base_case_obj.rsa_loads:
                                    direction = "X"
                                    if u_dir == "U2": direction = "Y"
                                    elif u_dir == "U3": direction = "Z"
                                    
                                    damp_val = getattr(base_case_obj, 'modal_damping', 0.05)
                                    res_dict = engine.run(func, direction, modal_comb, damp_val, scale, cb)
                                    
                                    if res_dict:
                                        dir_info = res_dict.get("rsa_info", {})
                                        dir_info["direction"] = direction
                                        dir_info["scale"] = scale
                                        all_rsa_directions.append(dir_info)
                                        
                                        shear_results.append(res_dict["base_shear_coeff"])
                                        disp_results.append(res_dict["displacements"])
                                        
                                        if "reactions_max" in res_dict:
                                            reac_results.append(res_dict["reactions_max"])
                                        if res_dict.get("shell_forces"):
                                            shell_force_results.append(res_dict["shell_forces"])
                                        
                                        if "detailed_table" in res_dict: 
                                            rsa_detailed_tables[direction] = res_dict["detailed_table"]
                                            
                                        if "base_reaction" in res_dict:
                                            br = res_dict["base_reaction"]
                                            fx_results.append(br["Fx"]); fy_results.append(br["Fy"]); fz_results.append(br["Fz"])
                                            mx_results.append(br["Mx"]); my_results.append(br["My"]); mz_results.append(br["Mz"])
                                        else:
                                            fx_results.append(0.0); fy_results.append(0.0); fz_results.append(0.0)
                                            mx_results.append(0.0); my_results.append(0.0); mz_results.append(0.0)
                                            
                                        if "rsa_summary" in res_dict: 
                                            summary_items.extend(res_dict["rsa_summary"])

                                method = getattr(base_case_obj, 'dir_comb', 'SRSS')
                                final_base_shear = 0.0
                                final_displacements = {}
                                final_Fx, final_Fy, final_Fz, final_Mx, final_My, final_Mz = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
                                
                                if shear_results:
                                    if method == "SRSS":
                                        final_base_shear = np.sqrt(sum(v**2 for v in shear_results))
                                        final_Fx = np.sqrt(sum(v**2 for v in fx_results))
                                        final_Fy = np.sqrt(sum(v**2 for v in fy_results))
                                        final_Fz = np.sqrt(sum(v**2 for v in fz_results))
                                        final_Mx = np.sqrt(sum(v**2 for v in mx_results))
                                        final_My = np.sqrt(sum(v**2 for v in my_results))
                                        final_Mz = np.sqrt(sum(v**2 for v in mz_results))
                                    else:           
                                        final_base_shear = sum(abs(v) for v in shear_results)
                                        final_Fx = sum(abs(v) for v in fx_results)
                                        final_Fy = sum(abs(v) for v in fy_results)
                                        final_Fz = sum(abs(v) for v in fz_results)
                                        final_Mx = sum(abs(v) for v in mx_results)
                                        final_My = sum(abs(v) for v in my_results)
                                        final_Mz = sum(abs(v) for v in mz_results)
                                    
                                    if disp_results:
                                        ref_disps = disp_results[0]
                                        for nid in ref_disps.keys():
                                            combined_dofs = np.zeros(6)
                                            for d_dict in disp_results:
                                                if nid in d_dict:
                                                    vals = np.array(d_dict[nid])
                                                    combined_dofs += vals**2 if method == "SRSS" else np.abs(vals)
                                            if method == "SRSS": 
                                                combined_dofs = np.sqrt(combined_dofs)
                                            final_displacements[nid] = combined_dofs.tolist()

                                    final_reactions = {}
                                    if reac_results:
                                        ref_reacs = reac_results[0]
                                        for nid in ref_reacs.keys():
                                            combined_dofs = np.zeros(6)
                                            for r_dict in reac_results:
                                                if nid in r_dict:
                                                    vals = np.array(r_dict[nid])
                                                    combined_dofs += vals**2 if method == "SRSS" else np.abs(vals)
                                            if method == "SRSS":
                                                combined_dofs = np.sqrt(combined_dofs)
                                            final_reactions[nid] = combined_dofs.tolist()

                                    full_data = {
                                        "status": "SUCCESS",
                                        "info": {"type": "Response Spectrum", "case_name": base_case_name},
                                        "rsa_info": {"type": "Response Spectrum Combined", "dir_comb": method, "directions": all_rsa_directions},
                                        "base_shear_coeff": final_base_shear,
                                        "displacements": final_displacements,
                                        "base_reaction": {"Fx": final_Fx, "Fy": final_Fy, "Fz": final_Fz, "Mx": final_Mx, "My": final_My, "Mz": final_Mz},
                                        "reactions_max": final_reactions,
                                        "restrained_nodes": list(final_reactions.keys()),
                                        "rsa_detailed": rsa_detailed_tables,
                                        "rsa_summary": summary_items
                                    }
                                    if shell_force_results:
                                        from core.shell_postprocess import combine_shell_forces_directional, negate_shell_forces
                                        sf_comb = combine_shell_forces_directional(shell_force_results, method=method)
                                        full_data["shell_forces"] = sf_comb
                                        full_data["shell_forces_max"] = sf_comb
                                        full_data["shell_forces_min"] = negate_shell_forces(sf_comb)
                                        full_data["shell_forces_abs"] = sf_comb
                                    
                                    with open(case_output_path, 'w') as f:
                                        json.dump(full_data, f, indent=4)
                                        
                                    import shutil, glob
                                    search_pattern = f"{base_path}_*_matrices.json"
                                    found_matrices = glob.glob(search_pattern)
                                    rsa_matrices_path = case_output_path.replace("_results.json", "_matrices.json")
                                    if found_matrices: 
                                        shutil.copy2(found_matrices[0], rsa_matrices_path)

                        elif c_type == "LTHA":
                            cb(f"Batch Runner: Executing LTHA Engine for '{base_case_name}'...", progress_val + 5)
                            
                            ltha_cb = lambda msg, p: cb(msg, progress_val + int((p/100) * 5))
                            
                            run_ltha_analysis(
                                input_path=self.input_path,
                                modal_results_path=modal_output_path, 
                                model_data=temp_model.__dict__, 
                                output_path=case_output_path, 
                                case_name=base_case_name,
                                progress_callback=ltha_cb              
                            )
                            
                            import shutil, glob
                            search_pattern = f"{base_path}_*_matrices.json"
                            found_matrices = glob.glob(search_pattern)
                            ltha_matrices_path = case_output_path.replace("_results.json", "_matrices.json")
                            if found_matrices: 
                                try:
                                    shutil.copy2(found_matrices[0], ltha_matrices_path)
                                except Exception:
                                    pass
                            
                load_combos = getattr(temp_model, 'load_combos', {}) or {}
                
                if load_combos:
                    cb("Batch Runner: Merging results for all combinations...", 60)
                    
                    def add_math(d1, d2, scale, is_abs):
                        if d1 is None: d1 = {}
                        for k, v in d2.items():
                            if isinstance(v, dict):
                                d1[k] = add_math(d1.get(k, {}), v, scale, is_abs)
                            elif isinstance(v, list):
                                arr = np.array(v, dtype=float) * scale
                                if is_abs: arr = np.abs(arr)
                                if k in d1:
                                    d1[k] = (np.array(d1[k], dtype=float) + arr).tolist()
                                else:
                                    d1[k] = arr.tolist()
                            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                                val = float(v) * scale
                                if is_abs: val = abs(val)
                                d1[k] = d1.get(k, 0.0) + val
                        return d1

                    def env_math(d_target, d_new, scale, is_max_env):
                        """Takes the envelope (maximum or minimum) between existing values and new scaled values."""
                        if d_target is None: d_target = {}
                        for k, v in d_new.items():
                            if isinstance(v, dict):
                                d_target[k] = env_math(d_target.get(k, {}), v, scale, is_max_env)
                            elif isinstance(v, list):
                                arr = np.array(v, dtype=float) * scale
                                if k in d_target:
                                    existing = np.array(d_target[k], dtype=float)
                                    if is_max_env:
                                        d_target[k] = np.maximum(existing, arr).tolist()
                                    else:
                                        d_target[k] = np.minimum(existing, arr).tolist()
                                else:
                                    d_target[k] = arr.tolist()
                            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                                val = float(v) * scale
                                if k in d_target:
                                    d_target[k] = max(d_target[k], val) if is_max_env else min(d_target[k], val)
                                else:
                                    d_target[k] = val
                        return d_target

                    def combine_envs(d_stat, d_env, sign):
                        res = {}
                        all_keys = set(d_stat.keys()) | set(d_env.keys())
                        for k in all_keys:
                            vs = d_stat.get(k)
                            ve = d_env.get(k)
                            if isinstance(vs, dict) or isinstance(ve, dict):
                                res[k] = combine_envs(vs or {}, ve or {}, sign)
                            elif isinstance(vs, list) or isinstance(ve, list):
                                arr_s = np.array(vs, dtype=float) if vs else 0.0
                                arr_e = np.array(ve, dtype=float) if ve else 0.0
                                res[k] = (arr_s + sign * arr_e).tolist()
                            else:
                                val_s = vs if vs is not None else 0.0
                                val_e = ve if ve is not None else 0.0
                                res[k] = val_s + sign * val_e
                        return res

                    pending_combos = list(temp_model.load_combos.items())
                    total_combos = len(pending_combos)
                    processed_count = 0
                    
                    while pending_combos:
                        progress_made = False
                        
                        for combo_name, combo_obj in pending_combos[:]:                      
                                                                                                     
                            deps_resolved = True
                            for base_case_name, _ in combo_obj.cases:
                                base_case_clean = str(base_case_name).strip()
                                                                                              
                                if any(str(p_name).strip() == base_case_clean for p_name, _ in pending_combos):
                                    deps_resolved = False
                                    break
                                    
                            if not deps_resolved:
                                continue                                                             
                                
                            combo_name_clean = str(combo_name).strip()
                            excluded = [str(name).strip() for name, _ in combo_obj.cases
                                        if str(name).strip() in excluded_from_combos]
                            if excluded:
                                reason = "Combination skipped: " + "; ".join(excluded_from_combos[key] for key in excluded)
                                excluded_from_combos[combo_name_clean] = reason
                                self.batch_case_failures.append({"case":combo_name_clean,"message":reason})
                                pending_combos.remove((combo_name, combo_obj))
                                processed_count += 1
                                progress_made = True
                                continue
                            merge_prog = 60 + int((processed_count / total_combos) * 35)
                            cb(f"Batch Runner: Merging Combo '{combo_name_clean}'...", merge_prog)
                            
                            c_type = getattr(combo_obj, 'combo_type', 'Linear Add')
                            has_rsa = False
                            
                            static_accum = {}
                            env_accum = {}
                            max_env_accum = {}
                            min_env_accum = {}
                            sf_static_accum = {}
                            sf_env_accum = {}
                            sf_max_env_accum = {}
                            sf_min_env_accum = {}
                            constant_data = {}
                            math_keys = ["displacements", "reactions", "base_reaction", "element_forces"]
                            from core.shell_postprocess import (
                                combine_shell_forces_linear, combine_shell_forces_envelope
                            )

                            for raw_base_name, scale in combo_obj.cases:
                                base_case_clean = str(raw_base_name).strip()
                                case_file = f"{base_path}_{base_case_clean}_results.json"
                                
                                files_to_process = []
                                if os.path.exists(case_file):
                                    files_to_process.append((case_file, scale))
                                else:
                                    max_file = f"{base_path}_{base_case_clean} (Max)_results.json"
                                    min_file = f"{base_path}_{base_case_clean} (Min)_results.json"
                                    if os.path.exists(max_file): files_to_process.append((max_file, scale))
                                    if os.path.exists(min_file): files_to_process.append((min_file, scale))
                                    
                                if not files_to_process:
                                    print(f"Worker Warning: Missing results for '{base_case_clean}', skipping in combo '{combo_name_clean}'.")
                                    continue
                                    
                                for f_path, f_scale in files_to_process:
                                    with open(f_path, 'r') as f:
                                        res = json.load(f)
                                    
                                    is_rsa = res.get("info", {}).get("type") in ["Response Spectrum", "Response Spectrum Combined"]
                                    if is_rsa: has_rsa = True

                                    if is_rsa and "reactions_max" in res:
                                        res["reactions"] = res.pop("reactions_max")
                                    
                                    for key, value in res.items():
                                        if key == "shell_forces" and isinstance(value, dict):
                                            if c_type == "Linear Add":
                                                if is_rsa:
                                                    combine_shell_forces_linear(sf_env_accum, value, abs(float(f_scale)))
                                                else:
                                                    combine_shell_forces_linear(sf_static_accum, value, float(f_scale))
                                            elif c_type == "Envelope":
                                                if is_rsa:
                                                    combine_shell_forces_envelope(sf_max_env_accum, sf_min_env_accum, value, float(f_scale))
                                                    combine_shell_forces_envelope(sf_max_env_accum, sf_min_env_accum, value, -float(f_scale))
                                                else:
                                                    combine_shell_forces_envelope(sf_max_env_accum, sf_min_env_accum, value, float(f_scale))
                                        elif key in ("shell_forces_max", "shell_forces_min", "shell_forces_abs"):
                                            continue
                                        elif key in math_keys:
                                            if c_type == "Linear Add":
                                                if is_rsa:
                                                    env_accum[key] = add_math(env_accum.get(key, {}), value, f_scale, is_abs=True)
                                                else:
                                                    static_accum[key] = add_math(static_accum.get(key, {}), value, f_scale, is_abs=False)
                                            elif c_type == "Envelope":
                                                if is_rsa:
                                                    max_env_accum[key] = env_math(max_env_accum.get(key, {}), value, f_scale, is_max_env=True)
                                                    max_env_accum[key] = env_math(max_env_accum.get(key, {}), value, -f_scale, is_max_env=True)
                                                    min_env_accum[key] = env_math(min_env_accum.get(key, {}), value, f_scale, is_max_env=False)
                                                    min_env_accum[key] = env_math(min_env_accum.get(key, {}), value, -f_scale, is_max_env=False)
                                                else:
                                                    max_env_accum[key] = env_math(max_env_accum.get(key, {}), value, f_scale, is_max_env=True)
                                                    min_env_accum[key] = env_math(min_env_accum.get(key, {}), value, f_scale, is_max_env=False)
                                        else:
                                            if key not in constant_data:
                                                constant_data[key] = copy.deepcopy(value)

                            def save_combo_file(suffix, data_dict, sf_data=None):
                                out_file = f"{base_path}_{combo_name_clean}{suffix}_results.json"
                                final_res = copy.deepcopy(constant_data)
                                final_res["status"] = "SUCCESS"
                                if "info" not in final_res: final_res["info"] = {}
                                final_res["info"]["type"] = "Load Combination" 
                                final_res["info"]["case_name"] = f"{combo_name_clean}{suffix}"

                                for mk in math_keys:
                                    if mk in data_dict:
                                        final_res[mk] = data_dict[mk]
                                if sf_data:
                                    final_res["shell_forces"] = sf_data

                                with open(out_file, 'w') as f:
                                    json.dump(final_res, f, indent=4)

                            if c_type == "Envelope":
                                save_combo_file(" (Max)", max_env_accum, sf_max_env_accum)
                                save_combo_file(" (Min)", min_env_accum, sf_min_env_accum)
                            else:             
                                def compile_linear(sign):
                                    res = {}
                                    for mk in math_keys:
                                        d_stat = static_accum.get(mk, {})
                                        d_env = env_accum.get(mk, {})
                                        if d_stat or d_env:
                                            res[mk] = combine_envs(d_stat, d_env, sign)
                                    return res

                                def compile_linear_sf(sign):
                                    out_sf = {}
                                    if sf_static_accum:
                                        combine_shell_forces_linear(out_sf, sf_static_accum, 1.0)
                                    if sf_env_accum:
                                        combine_shell_forces_linear(out_sf, sf_env_accum, float(sign))
                                    return out_sf
                                    
                                if has_rsa:
                                    save_combo_file(" (Max)", compile_linear(1), compile_linear_sf(1))
                                    save_combo_file(" (Min)", compile_linear(-1), compile_linear_sf(-1))
                                else:
                                    save_combo_file("", compile_linear(1), compile_linear_sf(1))

                            import shutil
                            if combo_obj.cases:
                                first_base_case = str(combo_obj.cases[0][0]).strip()
                                src_matrices = f"{base_path}_{first_base_case}_matrices.json"
                                combo_matrices = f"{base_path}_{combo_name_clean}_matrices.json"
                                
                                if os.path.exists(src_matrices):
                                        try:
                                            shutil.copy2(src_matrices, combo_matrices)
                                        except shutil.SameFileError:
                                            pass 

                            pending_combos.remove((combo_name, combo_obj))
                            processed_count += 1
                            progress_made = True
                            
                        if not progress_made:
                            print("Worker Warning: Circular dependency detected or missing base cases. Aborting remaining combinations.")
                            break

                    cb("Worker: Load combinations processed; see the reported case failures."
                       if excluded_from_combos else "Worker: All Load Combinations completed successfully.", 100)

                success = True

            elif self.case_type == "Modal":
                from progress import make_callback
                cb = make_callback(self.signal_progress.emit)
                success = run_modal_analysis(self.input_path, self.output_path, progress_callback=cb)

            elif self.case_type == "Staged Analysis":
                from progress import make_callback
                cb = make_callback(self.signal_progress.emit)
                success = run_staged_analysis(
                    self.input_path, self.output_path, self.case_name, progress_callback=cb,
                    cancel_check=self.isInterruptionRequested)

            elif self.case_type == "Nonlinear Static":
                from progress import make_callback
                cb = make_callback(self.signal_progress.emit)

                temp_model = StructuralModel("Temp")
                try:
                    temp_model.load_from_file(self.input_path)
                except Exception as e:
                    raise Exception(f"Failed to load model data: {e}")

                try:
                    ancestors = _collect_chain_ancestors(self.case_name, temp_model.load_cases)
                except ValueError as e:
                    raise Exception(f"Load Case Chaining error: {e}")

                case_states = {}

                base_path = self.input_path.replace(".mf", "")
                for anc_name in ancestors:
                    anc_output_path = f"{base_path}_{anc_name}_results.json"
                    cb(f"Worker: Running prerequisite Nonlinear Static case '{anc_name}'...", 5)
                    anc_dep = getattr(temp_model.load_cases.get(anc_name), 'continue_from_case', None)
                    anc_prior = case_states.get(anc_dep) if anc_dep else None
                    anc_success = run_nonlinear_analysis(
                        self.input_path, anc_output_path, anc_name, progress_callback=cb,
                        prior_case_state=anc_prior, case_states_out=case_states
                    )
                    if not anc_success:
                        raise Exception(f"Failed to generate prerequisite Nonlinear Static "
                                        f"results for '{anc_name}' (required by '{self.case_name}').")

                continue_from = getattr(temp_model.load_cases.get(self.case_name), 'continue_from_case', None)
                prior_state = case_states.get(continue_from) if continue_from else None
                success = run_nonlinear_analysis(self.input_path, self.output_path, self.case_name,
                                                  progress_callback=cb, prior_case_state=prior_state,
                                                  case_states_out=case_states)

            elif self.case_type in ["Response Spectrum", "LTHA"]:
                temp_model = StructuralModel("Temp")
                try:
                    temp_model.load_from_file(self.input_path)
                except Exception as e:
                    raise Exception(f"Failed to load model data: {e}")

                modal_case_name = "MODAL"           
                case_obj = temp_model.load_cases.get(self.case_name)
                if case_obj and hasattr(case_obj, 'modal_case') and case_obj.modal_case:
                    modal_case_name = case_obj.modal_case
                from progress import make_callback
                cb = make_callback(self.signal_progress.emit)

                modal_output_path = self.output_path.replace(f"_{self.case_name}_results.json", f"_{modal_case_name}_results.json")
                
                cb(f"Worker: Running prerequisite Modal case '{modal_case_name}'...", 5)
                modal_success = run_modal_analysis(self.input_path, modal_output_path, target_case_name=modal_case_name, progress_callback=cb)
                
                if not modal_success:
                    raise Exception(f"Failed to generate prerequisite modal results for '{modal_case_name}'.")

                if self.case_type == "Response Spectrum":
                    engine = RSAEngine(modal_output_path, temp_model.__dict__)
                    
                    shear_results = [] 
                    disp_results = []
                    reac_results = []
                    shell_force_results = []
                    rsa_detailed_tables = {} 
                    summary_items = []
                                                                
                if self.case_type == "Response Spectrum":
                    engine = RSAEngine(modal_output_path, temp_model.__dict__)
                    
                    from progress import make_callback
                    cb = make_callback(self.signal_progress.emit)
                    
                    shear_results = [] 
                    disp_results = []
                    reac_results = []
                    shell_force_results = []
                    rsa_detailed_tables = {} 
                    summary_items = []

                    fx_results = []
                    fy_results = []
                    fz_results = []

                    mx_results = []
                    my_results = []
                    mz_results = []

                    if hasattr(case_obj, 'rsa_loads') and case_obj.rsa_loads:
                        cb(f"Worker: Found {len(case_obj.rsa_loads)} load components.", 5)
                        modal_comb = getattr(case_obj, 'modal_comb', 'SRSS')
                        all_rsa_directions = []
                        
                        for u_dir, func, scale in case_obj.rsa_loads:
                            direction = "X"
                            if u_dir == "U2": direction = "Y"
                            elif u_dir == "U3": direction = "Z"
                            
                            damp_val = getattr(case_obj, 'modal_damping', 0.05)
                            
                            res_dict = engine.run(
                                function_name=func, 
                                direction=direction, 
                                modal_comb=modal_comb, 
                                damping_ratio=damp_val,
                                eq_scale=scale,
                                progress_callback=cb
                            )

                            if res_dict:
                                dir_info = res_dict.get("rsa_info", {})
                                dir_info["direction"] = direction
                                dir_info["scale"] = scale
                                all_rsa_directions.append(dir_info)

                                shear_results.append(res_dict["base_shear_coeff"])
                                disp_results.append(res_dict["displacements"])
                                
                                if "reactions_max" in res_dict:
                                    reac_results.append(res_dict["reactions_max"])
                                if res_dict.get("shell_forces"):
                                    shell_force_results.append(res_dict["shell_forces"])
                                
                                if "detailed_table" in res_dict:
                                    rsa_detailed_tables[direction] = res_dict["detailed_table"]

                                if "base_reaction" in res_dict:
                                    fx_results.append(res_dict["base_reaction"]["Fx"])
                                    fy_results.append(res_dict["base_reaction"]["Fy"])
                                    fz_results.append(res_dict["base_reaction"]["Fz"])
                                    mx_results.append(res_dict["base_reaction"]["Mx"])
                                    my_results.append(res_dict["base_reaction"]["My"])
                                    mz_results.append(res_dict["base_reaction"]["Mz"])
                                else:
                                    fx_results.append(0.0); fy_results.append(0.0); fz_results.append(0.0)
                                    mx_results.append(0.0); my_results.append(0.0); mz_results.append(0.0) 
                                
                                if "rsa_summary" in res_dict:
                                    summary_items.extend(res_dict["rsa_summary"])

                        method = getattr(case_obj, 'dir_comb', 'SRSS')
                        final_base_shear = 0.0
                        final_displacements = {}
                        final_Fx, final_Fy, final_Fz = 0.0, 0.0, 0.0
                        final_Mx, final_My, final_Mz = 0.0, 0.0, 0.0
                        
                        if shear_results:
                            if method == "SRSS":
                                final_base_shear = np.sqrt(sum(v**2 for v in shear_results))
                                final_Fx = np.sqrt(sum(v**2 for v in fx_results))
                                final_Fy = np.sqrt(sum(v**2 for v in fy_results))
                                final_Fz = np.sqrt(sum(v**2 for v in fz_results))
                                final_Mx = np.sqrt(sum(v**2 for v in mx_results))
                                final_My = np.sqrt(sum(v**2 for v in my_results))
                                final_Mz = np.sqrt(sum(v**2 for v in mz_results))
                            else:           
                                final_base_shear = sum(abs(v) for v in shear_results)
                                final_Fx = sum(abs(v) for v in fx_results)
                                final_Fy = sum(abs(v) for v in fy_results)
                                final_Fz = sum(abs(v) for v in fz_results)
                                final_Mx = sum(abs(v) for v in mx_results)
                                final_My = sum(abs(v) for v in my_results)
                                final_Mz = sum(abs(v) for v in mz_results)
                            
                            if disp_results:
                                ref_disps = disp_results[0]
                                for nid in ref_disps.keys():
                                    combined_dofs = np.zeros(6)
                                    for run_idx, d_dict in enumerate(disp_results):
                                        if nid in d_dict:
                                            vals = np.array(d_dict[nid])
                                            if method == "SRSS":
                                                combined_dofs += vals**2
                                            else:
                                                combined_dofs += np.abs(vals)
                                                
                                    if method == "SRSS":
                                        combined_dofs = np.sqrt(combined_dofs)
                                        
                                    final_displacements[nid] = combined_dofs.tolist()

                            final_reactions = {}
                            if reac_results:
                                ref_reacs = reac_results[0]
                                for nid in ref_reacs.keys():
                                    combined_dofs = np.zeros(6)
                                    for r_dict in reac_results:
                                        if nid in r_dict:
                                            vals = np.array(r_dict[nid])
                                            combined_dofs += vals**2 if method == "SRSS" else np.abs(vals)
                                    if method == "SRSS":
                                        combined_dofs = np.sqrt(combined_dofs)
                                    final_reactions[nid] = combined_dofs.tolist()

                            try:
                                with open(self.output_path, 'r') as f:
                                    full_data = json.load(f)
                            except:
                                full_data = {}

                            full_data["status"] = "SUCCESS"
                            
                            full_data["info"] = {
                                "type": "Response Spectrum",
                                "case_name": self.case_name
                            }
                            
                            full_data["rsa_info"] = {
                                "type": "Response Spectrum Combined",
                                "dir_comb": method,
                                "directions": all_rsa_directions
                            }
                            
                            full_data["base_shear_coeff"] = final_base_shear
                            full_data["displacements"] = final_displacements
                            full_data["base_reaction"] = {
                                "Fx": final_Fx, "Fy": final_Fy, "Fz": final_Fz,
                                "Mx": final_Mx, "My": final_My, "Mz": final_Mz                                                  
                            }
                            full_data["rsa_detailed"] = rsa_detailed_tables
                            full_data["rsa_summary"] = summary_items
                            full_data["reactions_max"] = final_reactions
                            full_data["restrained_nodes"] = list(final_reactions.keys())
                            if shell_force_results:
                                from core.shell_postprocess import combine_shell_forces_directional, negate_shell_forces
                                sf_comb = combine_shell_forces_directional(shell_force_results, method=method)
                                full_data["shell_forces"] = sf_comb
                                full_data["shell_forces_max"] = sf_comb
                                full_data["shell_forces_min"] = negate_shell_forces(sf_comb)
                                full_data["shell_forces_abs"] = sf_comb
                            
                            with open(self.output_path, 'w') as f:
                                json.dump(full_data, f, indent=4)
                                
                            import shutil
                            import glob
                            
                            base_model_path = self.input_path.replace(".mf", "")
                            search_pattern = f"{base_model_path}_*_matrices.json"
                            
                            found_matrices = glob.glob(search_pattern)
                            rsa_matrices_path = self.output_path.replace("_results.json", "_matrices.json")
                            
                            if found_matrices:                                                                          
                                shutil.copy2(found_matrices[0], rsa_matrices_path)
                                print(f"Worker: Successfully linked element matrices from {os.path.basename(found_matrices[0])}")
                            else:
                                print(f"Worker Warning: Could not find any static matrices matching '{search_pattern}'. Spy Dialogs may be empty.")
                                
                            success = True
                        else:
                            success = False
                    else:
                        print("Error: No RSA loads defined.")
                        success = False

                elif self.case_type == "LTHA":
                    success = run_ltha_analysis(
                        input_path=self.input_path,
                        modal_results_path=modal_output_path,
                        model_data=temp_model.__dict__,
                        output_path=self.output_path,
                        case_name=self.case_name,
                    )

            elif self.case_type == "Buckling":
                from progress import make_callback
                cb = make_callback(self.signal_progress.emit)

                base_path = self.input_path.replace(".mf", "")
                temp_static_name = f"{self.case_name}_STATIC_TEMP"
                
                with open(self.input_path, 'r') as f:
                    raw_data = json.load(f)

                if raw_data.get("info", {}).get("analysis_engine", "native") == "opensees":
                    from core.opensees_port.os_buckling import run_opensees_buckling
                    success = run_opensees_buckling(raw_data, self.output_path, self.case_name, cb)
                else:

                    cases = raw_data.get("load_cases", {})
                    buckling_loads = [("DEAD", 1.0)]
                
                    if isinstance(cases, dict):
                        buckling_loads = cases.get(self.case_name, {}).get("loads", buckling_loads)
                        orig_buckling = cases.get(self.case_name)
                                           
                        raw_data["load_cases"] = {
                            temp_static_name: {"name": temp_static_name, "type": "Linear Static", "loads": buckling_loads, "p_delta": False}
                        }
                        if orig_buckling:
                            raw_data["load_cases"][self.case_name] = orig_buckling
                        
                    elif isinstance(cases, list):
                        orig_buckling = None
                        for c in cases:
                            if c.get("name") == self.case_name:
                                buckling_loads = c.get("loads", buckling_loads)
                                orig_buckling = c
                                break
                                           
                        raw_data["load_cases"] = [
                            {"name": temp_static_name, "type": "Linear Static", "loads": buckling_loads, "p_delta": False}
                        ]
                        if orig_buckling:
                            raw_data["load_cases"].append(orig_buckling)

                    temp_model_path = self.input_path.replace(".mf", f"_{self.case_name}_TEMP.mf")
                    with open(temp_model_path, 'w') as f:
                        json.dump(raw_data, f, indent=4)

                    temp_res = f"{base_path}_{temp_static_name}_results.json"
                    temp_mat = f"{base_path}_{temp_static_name}_matrices.json"

                    cb("Worker: Generating pure baseline forces...", 20)
                    run_linear_static_analysis(temp_model_path, temp_res, temp_static_name, progress_callback=cb)
                
                    cb("Worker: Solving Eigenvalues...", 60)
                    success = run_buckling_analysis(temp_model_path, self.output_path, temp_res, temp_mat, case_name=self.case_name, progress_callback=cb)

                    for tmp in [temp_model_path, temp_res, temp_mat]:
                        if os.path.exists(tmp):
                            try: os.remove(tmp)
                            except: pass

            else:
                from progress import make_callback
                cb = make_callback(self.signal_progress.emit)
                success = run_linear_static_analysis(self.input_path, self.output_path, self.case_name, progress_callback=cb)
            
            if success:
                # A batch can produce usable independent cases even when one
                # OpenSees case or a dependent combination was rejected.
                if self.case_type == "Batch Run" and self.batch_case_failures and getattr(temp_model, "analysis_engine", "native") == "opensees":
                    failed_names = {f["case"] for f in self.batch_case_failures}
                    complete = [n for n in run_sequence if n not in failed_names]
                    details = [r["message"] for r in self.batch_case_details.values() if r["status"]=="complete"]
                    for failure in self.batch_case_failures:
                        failure["batch_outcome"] = "partial success" if complete else "failed"
                        failure["completed_cases"] = complete
                        failure["verified_siblings"] = details
                    partial_histories = [n for n, detail in self.batch_case_details.items()
                                         if detail["status"] in ("incomplete", "collapse_limit_reached")]
                    if partial_histories and not complete:
                        self.signal_finished.emit(True, "Incomplete Time History results: " + ", ".join(partial_histories))
                        return
                    self.signal_finished.emit(bool(complete), "Partial success: "+", ".join(complete)+
                        ". Failed: "+", ".join(sorted(failed_names)) if complete else "All requested cases failed: "+", ".join(sorted(failed_names)))
                else:
                    self.signal_finished.emit(True, "Analysis Completed Successfully.")
            else:
                self.signal_finished.emit(False, "Solver Engine returned failure status.")
                
        except Exception as e:
            err_msg = "".join(traceback.format_exception(None, e, e.__traceback__))
            print(f"Worker Error:\n{err_msg}")
            self.signal_finished.emit(False, f"Solver Crashed:\n{str(e)}")
