import sys
import os
import time
import numpy as np
import json
from scipy.sparse.linalg import eigsh

current_dir = os.path.dirname(os.path.abspath(__file__))                        
solver_dir = os.path.dirname(current_dir)                                 
linear_static_dir = os.path.join(solver_dir, 'linear_static')

if current_dir not in sys.path:
    sys.path.append(current_dir)

if solver_dir not in sys.path:
    sys.path.append(solver_dir)
if linear_static_dir not in sys.path:
    sys.path.append(linear_static_dir)

from linear_static.data_manager import DataManager
from linear_static.assembler import GlobalAssembler
from linear_static.error_definitions import SolverException
from mass_assembler import GlobalMassAssembler

def _write_error(out_path, error_code, extra=""):
    """Writes the error to JSON and returns True so the UI loads the error dialog."""
    ex = SolverException(error_code, extra)
    try:
        with open(out_path, 'w') as f:
            json.dump({"status": "FAILED", "error": ex.get_details()}, f, indent=4)
    except:
        pass
    return True

def _load_fiber_hinges(dm):
    """Fiber hinges of the model as {eid_str: hinge data} (empty dict if it has none).
    hinge_loader.py lives with the nonlinear solver; find it if it is not on sys.path yet."""
    import importlib, glob
    try:
        loader = importlib.import_module('hinge_loader')
    except ImportError:
        loader = None
        for p in glob.glob(os.path.join(solver_dir, '*', 'hinge_loader.py')):
            d = os.path.dirname(p)
            if d not in sys.path:
                sys.path.append(d)
            loader = importlib.import_module('hinge_loader')
            break
        if loader is None:
            raise ImportError("hinge_loader.py not found next to the solver modules")
    return loader.build_hinge_elements(dm)

_DOF_NAMES = ("UX", "UY", "UZ", "RX", "RY", "RZ")

def _get_active_dofs(dm):
    """Analysis Options > Available Global DOFs as 6 bools (UX, UY, UZ, RX, RY, RZ).
    Same source the nonlinear engine uses; all True if the model does not define it."""
    act = getattr(dm, 'active_dofs', None)
    if act is None:
        act = (getattr(dm, 'raw', None) or {}).get('info', {}).get('active_dofs')
    if act is None or len(act) != 6:
        return [True] * 6
    return [bool(a) for a in act]

def _find_mechanism_modes(vals, t_max=100.0, rel_tol=1e-6):
    """Indices of mechanism modes: eigenvalue (omega^2) that is ~0 for a real structure.
    Two tests, either one flags a mode:
      * absolute: period T > t_max seconds. Period is in seconds in ANY consistent unit system, and no
        real structure has a 100 s mode, whereas a mechanism sits at the 1e-8 stiffness floor
        (T of hundreds to thousands of seconds). This also catches the case where ALL solved modes
        are mechanism modes (nothing real to compare against).
      * relative: omega^2 < rel_tol * the stiffest solved mode (needs >= 2 modes). Catches a
        mechanism mode that is soft but still above the absolute line next to very stiff real modes."""
    v = np.asarray(vals, dtype=float)
    if v.size == 0:
        return []
    w2_abs = (2.0 * np.pi / t_max) ** 2
    ref = float(np.max(np.abs(v))) if v.size > 1 else 0.0
    return [i for i, w in enumerate(v) if w < w2_abs or (ref > 0.0 and w < rel_tol * ref)]

def _hinge_free_parts(rep, dm, active_dofs):
    """(translation_share, rotation_share) of a hinge's weak direction on DOFs that are free in this
    analysis, each 0..1 (None if the assembler gave no direction for that part).

    A global DOF counts as free for the element if it is available in Analysis Options and is not
    restrained at BOTH end nodes. The weak mode has a translation direction and a rotation axis (GLOBAL
    unit vectors from the assembler); each share is the cos^2 of that vector on free DOFs."""
    td, ax, nodes = rep.get('weak_trans_dir'), rep.get('weak_rot_axis'), rep.get('nodes')
    free = [bool(a) for a in active_dofs]
    if nodes:
        try:
            ri, rj = dm.nodes[nodes[0]]['restraints'], dm.nodes[nodes[1]]['restraints']
            free = [free[k] and not (ri[k] and rj[k]) for k in range(6)]
        except Exception:
            pass
    t_share = None if td is None else sum(float(td[k]) ** 2 for k in range(3) if free[k])
    r_share = None if ax is None else sum(float(ax[k]) ** 2 for k in range(3) if free[3 + k])
    return t_share, r_share

def _hinge_free_share(rep, dm, active_dofs):
    """Conservative gate: the LARGER of the translation / rotation shares (either one can excite the
    weak mode, e.g. a free rotation DOF between two weak hinges), or None if direction is unknown.
    Never reports 'harmless' for a direction that is actually free."""
    parts = [p for p in _hinge_free_parts(rep, dm, active_dofs) if p is not None]
    return max(parts) if parts else None

def _judge_hinges(hinge_info, mech_modes, dm, active_dofs):
    """Decide, per fiber hinge, whether its weak direction is a real problem in THIS analysis.
    Culprit  = weak in a direction that is free (active DOF, not restrained at both ends)
               AND the reduced model really has a mechanism mode.
    Mutates each report dict: keeps the assembler's flag as 'near_mechanism_local', adds 'free_share',
    and sets 'near_mechanism' to the final verdict (this is what the UI warning reads).
    Returns (culprits, harmless) -- harmless = flagged locally but not a problem here."""
    culprits, harmless = [], []
    for r in hinge_info:
        r['near_mechanism_local'] = bool(r.get('near_mechanism'))
        r['free_share'] = None
        r['near_mechanism'] = False
        if not r['near_mechanism_local']:
            continue
        r['free_trans'], r['free_rot'] = _hinge_free_parts(r, dm, active_dofs)
        r['free_share'] = _hinge_free_share(r, dm, active_dofs)
        r['weak_text'] = _fmt_dirs(r)
        on_free_dof = r['free_share'] is None or r['free_share'] >= 1e-3
        if mech_modes and on_free_dof:
            r['near_mechanism'] = True
            culprits.append(r)
        else:
            harmless.append(r)
    return culprits, harmless

def _fmt_dirs(rep):
    """e.g. 'bending about local 2 (rotation about global Y, translation along global X)'"""
    def _g(v):
        k = int(np.argmax(np.abs(v)))
        return "XYZ"[k] if abs(v[k]) > 0.999 else "(" + ", ".join(f"{c:+.2f}" for c in v) + ")"
    def _st(share):
        return "" if share is None else (" [free]" if share >= 1e-3 else " [not available]")
    parts = []
    if rep.get('weak_rot_axis') is not None:
        parts.append(f"rotation about global {_g(rep['weak_rot_axis'])}{_st(rep.get('free_rot'))}")
    if rep.get('weak_trans_dir') is not None:
        parts.append(f"translation along global {_g(rep['weak_trans_dir'])}{_st(rep.get('free_trans'))}")
    return f"{rep.get('weak_mode', '?')} ({', '.join(parts)})" if parts else str(rep.get('weak_mode', '?'))

def run_modal_analysis(input_json_path, output_json_path, target_case_name="MODAL", progress_callback=None):
    print("="*60)
    print(f"METUFIRE MODAL ENGINE | V0.3 (Shift-Invert)")
    print(f"Target: {os.path.basename(input_json_path)}")
    print("="*60)
    
    start_time = time.time()

    if progress_callback is None:
        from progress import noop_callback
        progress_callback = noop_callback
    
    try:
        print("[1/6] Initializing Data Manager...")
        progress_callback("Loading model data...", 8)
        dm = DataManager(input_json_path)
        target_case = "MODAL"
        dm.process_all(case_name=target_case_name)
        use_os = (dm.raw.get("info", {}).get("analysis_engine", "native") == "opensees")
        if use_os:
            print("      Analysis Engine: OpenSees (eigen/static solved by OpenSees; mass, normalisation and tables shared with native)")
            n_shells = len(getattr(dm, 'shells', []) or [])
            if n_shells:
                print(f"      OpenSees Shell Elements: {n_shells}")
    except Exception as e:
        print(f"FATAL: Data Load Error: {e}")
        return _write_error(output_json_path, "E102", str(e))

    try:
        print("[2/6] Assembling System Matrices (K & M)...")
        
        assembler = GlobalAssembler(dm)

        hinge_info = []
        if use_os:
            K_full = None
        else:
            _mc = next((c for c in dm.raw['load_cases'] if c['name'] == target_case_name), None)
            if _mc and _mc.get('modal_fiber_hinges', False):
                _hinges = _load_fiber_hinges(dm)
                if _hinges:
                    assembler.modal_hinge_elements = _hinges
                    print(f"      Fiber hinge stiffness ON: {len(_hinges)} element(s) -> {list(_hinges.keys())}")
                else:
                    print("      Fiber hinge stiffness requested but the model has no usable fiber hinges -- skipped.")

            progress_callback("Assembling stiffness matrix...", 18)
                                                                                                 
            res = assembler.assemble_system()
            K_full = res[0]                    
                                                                                                            
            hinge_info = [dict(_r) for _r in getattr(assembler, 'modal_hinge_report', [])]
            for _r in hinge_info:
                _f = _r.get('fiber_vs_gross')
                if _f:
                    print(f"      Fiber hinge '{_r.get('hinge')}' (element {_r.get('element')}) initial stiffness / gross section:  "
                          f"EA {_f['as_used'][0]:.4f} | EI22 {_f['as_used'][1]:.4f} | EI33 {_f['as_used'][2]:.4f}   "
                          f"[EI22 tension side {_f['tension_side'][1]:.4f} / compression side {_f['compression_side'][1]:.4f};  "
                          f"EI33 {_f['tension_side'][2]:.4f} / {_f['compression_side'][2]:.4f}]")
        
        modal_case_def = next((c for c in dm.raw['load_cases'] if c['name'] == target_case_name), None)
        ms_name = modal_case_def.get("mass_source", "Default") if modal_case_def else "Default"
        
        mass_assembler = GlobalMassAssembler(dm)

        progress_callback("Assembling mass matrix...", 28)
        M_full = mass_assembler.build_mass_matrix(ms_name, progress_callback=progress_callback)

        if M_full.nnz == 0 or M_full.diagonal().sum() < 1e-9:
            return _write_error(output_json_path, "E105", f"Mass Source '{ms_name}' resulted in zero mass.")

        results = {
            "status": "SUCCESS",
            "info": {"type": "Modal Analysis"},
            "mode_shapes": {},
            "tables": { ... }
        }
        
    except Exception as e:
        print(f"FATAL: Matrix Assembly Error: {e}")
        return _write_error(output_json_path, "E000", f"Matrix Assembly Error: {e}")

    print("[3/6] Applying Boundary Conditions...")

    progress_callback("Applying boundary conditions...", 35)

    active_dofs = _get_active_dofs(dm)
    inactive_names = [n for n, a in zip(_DOF_NAMES, active_dofs) if not a]
    if inactive_names:
        print(f"      Analysis Options: DOFs not available -> {', '.join(inactive_names)} (removed from the modal problem)")

    has_rotated = bool(getattr(dm, 'has_rotated_nodes', False))
    if has_rotated:
        orig_active = dm.active_dofs
        dm.active_dofs = active_dofs
        is_free = dm.node_free_mask_joint()
        dm.active_dofs = orig_active
    else:
        is_free = np.ones(dm.total_dofs, dtype=bool)
        for node in dm.nodes:
            start_idx = node['idx'] * 6
            restraints = node['restraints']
            for i in range(6):
                if restraints[i] or not active_dofs[i]:
                    is_free[start_idx + i] = False
    
    free_dof_indices = np.where(is_free)[0]
    num_free_dofs = len(free_dof_indices)
    
    print(f"      Total DOFs: {dm.total_dofs}")
    print(f"      Free  DOFs: {num_free_dofs}")

    progress_callback("", 35)
    progress_callback("B E G I N   A N A L Y S I S", 35)
    progress_callback("", 35)
    progress_callback(f"NUMBER OF JOINTS                     = {len(dm.nodes):>10}", 35)
    progress_callback(f"NUMBER OF FRAME ELEMENTS             = {len(dm.elements):>10}", 35)
    progress_callback(f"NUMBER OF STIFFNESS DOFs             = {dm.total_dofs:>10}", 35)
    progress_callback(f"NUMBER OF FREE DOFs                  = {num_free_dofs:>10}", 35)
    progress_callback("", 35)

    progress_callback("", 35)

    if use_os:
        try:
            try:
                from core.opensees_port.OS_OP import opensees_modal_backend
            except ImportError:
                from OS_OP import opensees_modal_backend
            from scipy.sparse import diags
            req_modes = modal_case_def.get("num_modes", 12) if modal_case_def else 12
            if getattr(assembler, "kept_dofs", None) is not None:
                n_elim = dm.total_dofs - len(assembler.kept_dofs)
            else:
                _ax_dofs = {"Z": (0, 1, 5), "X": (1, 2, 3), "Y": (2, 0, 4)}
                n_elim = 0
                for dia_name, v in getattr(dm, "diaphragm_groups", {}).items():
                    if len(v) < 2:
                        continue
                    axis = getattr(dm, "diaphragm_axis", {}).get(dia_name, "Z")
                    p1, p2, rot = _ax_dofs.get(axis, (0, 1, 5))
                    if active_dofs[p1] and active_dofs[p2] and active_dofs[rot]:
                        k_slave = 3
                    elif not active_dofs[rot]:
                        k_slave = sum(1 for d in (p1, p2) if active_dofs[d])
                    else:
                        k_slave = 3
                    n_elim += k_slave * (len(v) - 1)
            n_free_dofs_sys = int(is_free.sum()) - n_elim
            safe_num_modes = min(req_modes, max(1, n_free_dofs_sys - 2))
            if safe_num_modes <= 0:
                return _write_error(output_json_path, "E304", f"Not enough free DOFs ({n_free_dofs_sys}).")
            if safe_num_modes < req_modes:
                print(f"Warning: Requested {req_modes} modes but model only has {n_free_dofs_sys} free DOFs. Clamped to {safe_num_modes}.")
                req_modes = safe_num_modes
            print("[4/6] Solving Eigenvalues (OpenSees)...")
            node_index = {n['id']: n['idx'] for n in dm.nodes}
            os_nodal_diag = (
                mass_assembler.nodal_only_mass_diag
                if mass_assembler.is_consistent else M_full.diagonal()
            )
            os_res = opensees_modal_backend(
                dm.raw, node_index, os_nodal_diag, is_free, req_modes,
                target_case_name, progress_callback,
                consistent_mass=mass_assembler.is_consistent,
                elem_mass_per_len=mass_assembler.element_dist_mass_per_len,
                M_full=M_full,
            )
            for w in os_res.get("unsupported", []):
                print(f"      [OpenSees conversion] {w}")
            for w in os_res.get("warnings", []):
                print(f"      [OpenSees] {w}")
            vals = os_res["vals"]
            phi_full_all = os_res["phi"] if has_rotated else None
            vecs = os_res["phi"][is_free, :]
            os_kphi = os_res["kphi"]
            os_static = os_res["static_mass"]
            M_free = M_full.tocsc()[is_free, :][:, is_free]
            m_diag_full = M_free.diagonal()
            _pos = m_diag_full[m_diag_full > 1e-10]
            min_nonzero_mass = _pos.min() * 1e-6 if len(_pos) else 1e-6
            M_free = M_free + diags((m_diag_full < 1e-10).astype(float) * min_nonzero_mass)
            has_T, kept_dofs, K_sys_free, M_sys_free_raw = False, None, None, None
            is_free_sys = is_free
            print(f"      Converged. Found {len(vals)} modes.")
        except SolverException as e:
            return _write_error(output_json_path, e.error_code, str(e))
        except Exception as e:
            print(f"FATAL: OpenSees modal error: {e}")
            return _write_error(output_json_path, "E303", f"OpenSees eigen error: {e}")
    else:
        has_T = hasattr(assembler, 'T') and assembler.T is not None
        if has_T:
            print("      Applying Diaphragm Transformation (T) to K and M...")
            T = assembler.T
            kept_dofs = assembler.kept_dofs
            K_sys = T.T @ K_full @ T
            M_sys = T.T @ M_full @ T
            is_free_sys = is_free[kept_dofs]
        else:
            K_sys = K_full
            M_sys = M_full
            is_free_sys = is_free

        K_sys_free = K_sys.tocsc()[is_free_sys, :][:, is_free_sys]
        M_sys_free_raw = M_sys.tocsc()[is_free_sys, :][:, is_free_sys]
        M_sys_free = M_sys_free_raw

        m_diag_sys = M_sys_free.diagonal()
        min_nonzero_mass = m_diag_sys[m_diag_sys > 1e-10].min() * 1e-6 if len(m_diag_sys[m_diag_sys > 1e-10]) > 0 else 1e-6
        from scipy.sparse import diags
        reg_sys = diags((m_diag_sys < 1e-10).astype(float) * min_nonzero_mass)
        M_sys_free = M_sys_free + reg_sys

        try:
            req_modes = modal_case_def.get("num_modes", 12) if modal_case_def else 12
  
            n_free_dofs_sys = K_sys_free.shape[0]
            max_safe_modes = max(1, n_free_dofs_sys - 2)
            safe_num_modes = min(req_modes, max_safe_modes)
        
            if safe_num_modes <= 0:
                return _write_error(output_json_path, "E304", f"Not enough free DOFs ({n_free_dofs_sys}) after diaphragm reduction.")
            
            if safe_num_modes < req_modes:
                print(f"Warning: Requested {req_modes} modes but reduced model only has {n_free_dofs_sys} free DOFs. Clamped to {safe_num_modes} modes.")
                req_modes = safe_num_modes

            print(f"[4/6] Solving Eigenvalues (Shift-Invert @ -0.1)...")
            sigma_shift = -0.1
        
            vals, vecs_sys = eigsh(K_sys_free, M=M_sys_free, k=req_modes, sigma=sigma_shift)
            print(f"      Converged. Found {len(vals)} modes.")

            print("      Expanding mode shapes back to full DOF space...")
            num_modes_found = len(vals)
            vecs = np.zeros((np.sum(is_free), num_modes_found))
            phi_full_all = np.zeros((dm.total_dofs, num_modes_found)) if has_rotated else None
        
            for i in range(num_modes_found):
                phi_sys = np.zeros(K_sys.shape[0])
                phi_sys[is_free_sys] = vecs_sys[:, i]
            
                phi_full = T @ phi_sys if has_T else phi_sys
                if has_rotated:
                    phi_full_all[:, i] = phi_full
                vecs[:, i] = phi_full[is_free] 
            
            M_free = M_full.tocsc()[is_free, :][:, is_free]
            m_diag_full = M_free.diagonal()
            reg_full = diags((m_diag_full < 1e-10).astype(float) * min_nonzero_mass)
            M_free = M_free + reg_full

        except Exception as e:
            err_str = str(e)
            print(f"FATAL: Eigen Solver Error: {err_str}")
            if "-9999" in err_str or "Arnoldi" in err_str:
                return _write_error(output_json_path, "E304",
                    f"Requested {req_modes} modes but the solver could not converge. "
                    f"Your model has {n_free_dofs_sys} free DOFs. "
                    f"Try reducing Number of Modes to {max(1, req_modes // 2)} or check for disconnected nodes.")
            else:
                return _write_error(output_json_path, "E303", f"ARPACK Error: {err_str}")

    mech_modes = _find_mechanism_modes(vals)
    _mode_txt = ", ".join(str(i + 1) for i in mech_modes)
    _culprits, _harmless = _judge_hinges(hinge_info, mech_modes, dm, active_dofs)
    for _r in _culprits:
        print(f"      [!] Fiber hinge '{_r.get('hinge')}' on element {_r.get('element')}: no stiffness in "
              f"{_fmt_dirs(_r)} -- that direction is free in the analysis.")
    if _culprits:
        print(f"      [!] Mode(s) {_mode_txt} are mechanism modes (near-zero frequency). Check the fiber layout.")
    for _r in _harmless:
        if _r['free_share'] is not None and _r['free_share'] < 1e-3:
            print(f"      Fiber hinge '{_r.get('hinge')}' on element {_r.get('element')}: no stiffness in "
                  f"{_fmt_dirs(_r)}, but those DOFs are restrained / not available -> no mechanism. OK.")
        elif not mech_modes:
            print(f"      Fiber hinge '{_r.get('hinge')}' on element {_r.get('element')} is weak in one local "
                  f"direction, but the solved model has no mechanism (other members carry it). OK.")
    if mech_modes and not _culprits:
        print(f"      [!] Warning: mode(s) {_mode_txt} have near-zero frequency (mechanism / unrestrained motion).")

    print("[5/6] Calculating Modal Participation...")
    
    results = {
        "status": "SUCCESS",
        "info": {"type": "Modal Analysis", "fiber_hinges": hinge_info,
                 "mechanism_modes": [i + 1 for i in mech_modes],
                 "active_dofs": active_dofs},
        "mode_shapes": {},
        "mode_reactions": {},
        "tables": {
            "periods": [],
            "participation_mass": [],
            "participation_factors": []
        }
    }

    print("      Extracting Assembled Joint Masses...")
    assembled_mass = {}
    M_diag = mass_assembler.effective_diagonal()
    
    for node in dm.nodes:
        nid = str(node['id'])
        idx = node['idx'] * 6
        m_vals = M_diag[idx : idx+6].tolist()
        assembled_mass[nid] = m_vals
        
    results["assembled_mass"] = assembled_mass

    r_x = np.zeros(dm.total_dofs); r_x[0::6] = 1.0
    r_y = np.zeros(dm.total_dofs); r_y[1::6] = 1.0
    r_z = np.zeros(dm.total_dofs); r_z[2::6] = 1.0

    M_full_csc = M_full.tocsc()
    r_x_free = r_x[is_free]
    r_y_free = r_y[is_free]
    r_z_free = r_z[is_free]

    if has_rotated:
        Q_free = dm.Q_joint[:, is_free]
        r_x_proj = np.asarray(Q_free @ (Q_free.T @ r_x)).ravel()
        r_y_proj = np.asarray(Q_free @ (Q_free.T @ r_y)).ravel()
        r_z_proj = np.asarray(Q_free @ (Q_free.T @ r_z)).ravel()
        total_mass_x = float(r_x_proj @ (M_full_csc @ r_x_proj))
        total_mass_y = float(r_y_proj @ (M_full_csc @ r_y_proj))
        total_mass_z = float(r_z_proj @ (M_full_csc @ r_z_proj))
    else:
        M_free_raw = M_full_csc[is_free, :][:, is_free]
        total_mass_x = float(r_x_free @ (M_free_raw @ r_x_free))
        total_mass_y = float(r_y_free @ (M_free_raw @ r_y_free))
        total_mass_z = float(r_z_free @ (M_free_raw @ r_z_free))

    print(f"DEBUG: total_mass_x = {total_mass_x:.6f} kg")
    print(f"DEBUG: total_mass_x in kN-s²/m = {total_mass_x / 1000:.6f}")
    print(f"DEBUG: Sum of all assembled masses X = {sum(assembled_mass[nid][0] for nid in assembled_mass):.6f}")

    results["total_mass"] = {
        "x": float(total_mass_x),
        "y": float(total_mass_y),
        "z": float(total_mass_z)
    }
    
    sum_ratio_x = 0.0
    sum_ratio_y = 0.0
    sum_ratio_z = 0.0

    from linear_static.solver_kernel import format_nodal_reaction_global

    for i in range(len(vals)):
        w2 = vals[i]
        if has_rotated:
            phi_raw_full = phi_full_all[:, i]
            Mn_raw = float(phi_raw_full @ (M_full_csc @ phi_raw_full))
            scale_factor = (1.0 / np.sqrt(Mn_raw)) if Mn_raw > 0 else 1.0
            phi_full = phi_raw_full * scale_factor
            Mn = float(phi_full @ (M_full_csc @ phi_full))
            phi_free = phi_full[is_free]
        else:
            phi_raw = vecs[:, i]
            Mn_raw = (phi_raw.T @ M_free @ phi_raw)
            if Mn_raw > 0:
                scale_factor = 1.0 / np.sqrt(Mn_raw)
            else:
                scale_factor = 1.0
            phi_free = phi_raw * scale_factor
            Mn = (phi_free.T @ M_free @ phi_free)
        
        if w2 < 1e-6:
             omega = 0.0
             freq = 0.0
             period = 999.99           
                                                              
        else:
             omega = np.sqrt(w2)
             freq = omega / (2 * np.pi)
             period = 1.0 / freq

        pct = 65 + int(20 * (i + 1) / len(vals))
        progress_callback(f"Processing mode {i+1} of {len(vals)}  —  T = {period:.3f} s", pct)
        
        results["tables"]["periods"].append({
            "mode": i + 1,
            "T": float(period),
            "f": float(freq),
            "omega": float(omega),
            "eigen": float(w2)
        })

        if Mn == 0: Mn = 1.0                                

        if has_rotated:
            L_x = float(phi_full @ (M_full_csc @ r_x))
            L_y = float(phi_full @ (M_full_csc @ r_y))
            L_z = float(phi_full @ (M_full_csc @ r_z))
        else:
            L_x = phi_free.T @ M_free @ r_x_free
            L_y = phi_free.T @ M_free @ r_y_free
            L_z = phi_free.T @ M_free @ r_z_free                                         

        Mn_disp = float(Mn)                
        Ux_disp = float(L_x)
        Uy_disp = float(L_y)
        Uz_disp = float(L_z)

        if i == 3 or i == 6:                             
            _gdbg = L_x / np.sqrt(total_mass_x * Mn) if total_mass_x > 0 else 0.0
            print(f"  DEBUG Mode {i+1}: L_x={L_x:.6f}, Mn={Mn:.6f}, Gamma={_gdbg:.6f}")

        if i == 3:          
            print(f"    phi_free shape: {phi_free.shape}")
            print(f"    M_free shape: {M_free.shape}")
            print(f"    r_x_free shape: {r_x_free.shape}")
            print(f"    Sum of r_x_free: {np.sum(r_x_free)}")
            print(f"    M @ r_x sum: {np.sum(M_free @ r_x_free)}")

        em_x = (L_x**2) / Mn 
        em_y = (L_y**2) / Mn 
        em_z = (L_z**2) / Mn                                          
        
        ratio_x = em_x / total_mass_x if total_mass_x > 0 else 0
        ratio_y = em_y / total_mass_y if total_mass_y > 0 else 0
        ratio_z = em_z / total_mass_z if total_mass_z > 0 else 0                                 
        
        sum_ratio_x += ratio_x
        sum_ratio_y += ratio_y
        sum_ratio_z += ratio_z                            
        
        gamma_x = float(L_x / np.sqrt(total_mass_x * Mn)) if total_mass_x > 0 else 0.0
        gamma_y = float(L_y / np.sqrt(total_mass_y * Mn)) if total_mass_y > 0 else 0.0
        gamma_z = float(L_z / np.sqrt(total_mass_z * Mn)) if total_mass_z > 0 else 0.0                                 

        results["tables"]["participation_mass"].append({
            "mode": i + 1,
            "Ux": float(ratio_x), "SumUx": float(sum_ratio_x),
            "Uy": float(ratio_y), "SumUy": float(sum_ratio_y),
            "Uz": float(ratio_z), "SumUz": float(sum_ratio_z),                           
            "Gamma_x": gamma_x, "Gamma_y": gamma_y, "Gamma_z": gamma_z                            
        })

        results["tables"]["participation_factors"].append({
            "mode": i + 1,
            "T": float(period),
            "Ux": float(L_x), "Uy": float(L_y), "Uz": float(L_z),                                       
            "ModalMass": float(Mn),                                             
            "ModalStiff": float(w2),                                            
            "Ux_disp": Ux_disp, "Uy_disp": Uy_disp, "Uz_disp": Uz_disp,                      
            "ModalMass_disp": Mn_disp                                                    
        })
        
        if not has_rotated:
            phi_full = np.zeros(dm.total_dofs)
            phi_full[is_free] = phi_free
        
        shape_data = {}
        for node in dm.nodes:
            nid = str(node['id'])
            idx = node['idx'] * 6
            node_dofs = phi_full[idx : idx+6].tolist()
            shape_data[nid] = node_dofs
            
        results["mode_shapes"][f"Mode {i+1}"] = shape_data

        react_full = (scale_factor * os_kphi[:, i]) if use_os else K_full.dot(phi_full)

        react_data = {}
        for node in dm.nodes:
            nid = str(node['id'])
            idx = node['idx'] * 6

            disp = phi_full[idx: idx+6]
            restraints = node['restraints']
            has_spring = node.get('spring_matrix') is not None

            if not (any(restraints) or has_spring):
                continue

            node_react_residual = react_full[idx: idx+6]
            output_reac = format_nodal_reaction_global(node, disp, node_react_residual)
            react_data[nid] = output_reac.tolist()

        results["mode_reactions"][f"Mode {i+1}"] = react_data

    try:
        progress_callback("Computing rotational participation...", 88)
        rot_results, total_mass_rot = compute_rotational_participation(
            dm, M_full, M_free, is_free, vecs, vals,
            phi_full_all=(phi_full_all if has_rotated else None),
        )
        for i, row in enumerate(results["tables"]["participation_mass"]):
            row.update(rot_results[i])
        for i, row in enumerate(results["tables"]["participation_factors"]):
            row.update({
                "Rx": rot_results[i]["Lrx"],                                               
                "Ry": rot_results[i]["Lry"],                       
                "Rz": rot_results[i]["Lrz"],                       
                "Rx_disp": rot_results[i]["Lrx_disp"],                      
                "Ry_disp": rot_results[i]["Lry_disp"],       
                "Rz_disp": rot_results[i]["Lrz_disp"]        
            })
        results["total_mass"].update({
            "rx": total_mass_rot["Rx"],
            "ry": total_mass_rot["Ry"],
            "rz": total_mass_rot["Rz"]
        })
        print(f"      Rotational participation computed OK.")
    except Exception as e:
        print(f"WARNING: Rotational participation failed (non-fatal): {e}")

    print("      Computing Static Load Participation (Missing-Mass Correction)...")
    try:
        from scipy.sparse.linalg import splu
        if use_os:
            static_ratio_x, static_ratio_y, static_ratio_z = (
                (os_static[k] / t if (os_static.get(k) is not None and t > 0) else 0.0)
                for k, t in (('x', total_mass_x), ('y', total_mass_y), ('z', total_mass_z)))
        else:
            try:
                lu = splu(K_sys_free.tocsc())
            except RuntimeError as e:
                raise RuntimeError(f"Static stiffness matrix is singular — model may have an unrestrained rigid-body mode: {e}")

            if has_rotated:
                T_f = T[:, is_free_sys]
                f_x = np.asarray(T_f.T @ (M_full_csc @ r_x)).ravel()
                f_y = np.asarray(T_f.T @ (M_full_csc @ r_y)).ravel()
                f_z = np.asarray(T_f.T @ (M_full_csc @ r_z)).ravel()

                x_static_x = lu.solve(f_x)
                x_static_y = lu.solve(f_y)
                x_static_z = lu.solve(f_z)

                num_x = float(f_x @ x_static_x)
                den_x = float(x_static_x @ (M_sys_free_raw @ x_static_x))
                static_mass_x = (num_x**2 / den_x) if den_x > 0 else 0.0

                num_y = float(f_y @ x_static_y)
                den_y = float(x_static_y @ (M_sys_free_raw @ x_static_y))
                static_mass_y = (num_y**2 / den_y) if den_y > 0 else 0.0

                num_z = float(f_z @ x_static_z)
                den_z = float(x_static_z @ (M_sys_free_raw @ x_static_z))
                static_mass_z = (num_z**2 / den_z) if den_z > 0 else 0.0
            else:
                r_x_sys_free = r_x[kept_dofs][is_free_sys] if has_T else r_x_free
                r_y_sys_free = r_y[kept_dofs][is_free_sys] if has_T else r_y_free
                r_z_sys_free = r_z[kept_dofs][is_free_sys] if has_T else r_z_free

                x_static_x = lu.solve(M_sys_free @ r_x_sys_free)
                x_static_y = lu.solve(M_sys_free @ r_y_sys_free)
                x_static_z = lu.solve(M_sys_free @ r_z_sys_free)

                num_x = float(r_x_sys_free @ (M_sys_free @ x_static_x))
                den_x = float(x_static_x @ (M_sys_free @ x_static_x))
                static_mass_x = (num_x**2 / den_x) if den_x > 0 else 0.0

                num_y = float(r_y_sys_free @ (M_sys_free @ x_static_y))
                den_y = float(x_static_y @ (M_sys_free @ x_static_y))
                static_mass_y = (num_y**2 / den_y) if den_y > 0 else 0.0

                num_z = float(r_z_sys_free @ (M_sys_free @ x_static_z))
                den_z = float(x_static_z @ (M_sys_free @ x_static_z))
                static_mass_z = (num_z**2 / den_z) if den_z > 0 else 0.0

            static_ratio_x = static_mass_x / total_mass_x if total_mass_x > 0 else 0.0
            static_ratio_y = static_mass_y / total_mass_y if total_mass_y > 0 else 0.0
            static_ratio_z = static_mass_z / total_mass_z if total_mass_z > 0 else 0.0

        for label, s_ratio, d_ratio in [("UX", static_ratio_x, sum_ratio_x),
                                         ("UY", static_ratio_y, sum_ratio_y),
                                         ("UZ", static_ratio_z, sum_ratio_z)]:
            if s_ratio < d_ratio - 1e-4 or s_ratio > 1.05:
                print(f"WARNING: Static participation for {label} ({s_ratio*100:.2f}%) failed "
                      f"sanity check against Dynamic ({d_ratio*100:.2f}%) - treat as unreliable.")

        results["tables"]["load_participation_ratios"] = [
            {"OutputCase": target_case_name, "ItemType": "Acceleration", "Item": "UX",
             "Static": float(static_ratio_x), "Dynamic": float(sum_ratio_x)},
            {"OutputCase": target_case_name, "ItemType": "Acceleration", "Item": "UY",
             "Static": float(static_ratio_y), "Dynamic": float(sum_ratio_y)},
            {"OutputCase": target_case_name, "ItemType": "Acceleration", "Item": "UZ",
             "Static": float(static_ratio_z), "Dynamic": float(sum_ratio_z)},
        ]
        print(f"      Static Participation: UX={static_ratio_x*100:.2f}%  UY={static_ratio_y*100:.2f}%  UZ={static_ratio_z*100:.2f}%")
    except Exception as e:
        print(f"WARNING: Static load participation failed (non-fatal): {e}")

    progress_callback("", 89)
    progress_callback(f"{'MODE':<6} {'T(s)':>9} {'f(Hz)':>9} {'ω(rad/s)':>10} {'Ux%':>7} {'Uy%':>7} {'Uz%':>7} {'ΣUx%':>8} {'ΣUy%':>8} {'ΣUz%':>8}", 89)
    progress_callback("-" * 80, 89)
    for row_p, row_t in zip(results["tables"]["participation_mass"], results["tables"]["periods"]):
        progress_callback(
            f"{row_p['mode']:<6} {row_t['T']:>9.4f} {row_t['f']:>9.4f} {row_t['omega']:>10.3f} "
            f"{row_p['Ux']*100:>7.2f} {row_p['Uy']*100:>7.2f} {row_p['Uz']*100:>7.2f} "
            f"{row_p['SumUx']*100:>8.2f} {row_p['SumUy']*100:>8.2f} {row_p['SumUz']*100:>8.2f}",
            89
        )
    progress_callback("-" * 80, 89)
    tm = results["total_mass"]
    progress_callback(f"TOTAL MASS   X = {tm['x']:.4f} kg    Y = {tm['y']:.4f} kg    Z = {tm['z']:.4f} kg", 90)
    progress_callback("", 90)

    try:
        print("[6/6] Writing Results...")
        progress_callback("Writing results...", 95)
        with open(output_json_path, 'w') as f:
            json.dump(results, f, indent=4)
        print("Done.")
        elapsed_total = time.time() - start_time
        progress_callback("A N A L Y S I S   C O M P L E T E", 98)
        progress_callback("", 98)
        progress_callback(f"TOTAL TIME FOR THIS ANALYSIS         = {elapsed_total:>8.3f}  sec", 100)
        progress_callback("", 100)
        return True
    except Exception as e:
        print(f"FATAL: Write Error: {e}")
        return _write_error(output_json_path, "E401", str(e))

def compute_rotational_participation(dm, M_full, M_free, is_free, vecs, vals, phi_full_all=None):
    """
    Computes rotational mass participation ratios (Rx, Ry, Rz) for each mode.
    
    Completely non-destructive - receives already-computed vecs/vals/M_free,
    does NOT touch the main solver pipeline at all.
    
    Uses rigid-body rotation kinematics about the center of mass:
      Rz: r_rz[Ux] = -(y-yCM), r_rz[Uy] = +(x-xCM), r_rz[Rz] = 1
      Rx: r_rx[Uy] = -(z-zCM), r_rx[Uz] = +(y-yCM), r_rx[Rx] = 1
      Ry: r_ry[Ux] = +(z-zCM), r_ry[Uz] = -(x-xCM), r_ry[Ry] = 1

    Returns:
        rot_results  : list of per-mode dicts with Rx/SumRx, Ry/SumRy, Rz/SumRz
        total_mass_rot: dict with generalized rotational masses Rx, Ry, Rz
    """
    total_dofs = dm.total_dofs

    r_cx = np.zeros(total_dofs); r_cx[0::6] = 1.0
    r_cy = np.zeros(total_dofs); r_cy[1::6] = 1.0
    r_cz = np.zeros(total_dofs); r_cz[2::6] = 1.0
    mx_nodal = np.asarray(M_full @ r_cx).ravel()
    my_nodal = np.asarray(M_full @ r_cy).ravel()
    mz_nodal = np.asarray(M_full @ r_cz).ravel()
    x_cm, y_cm, z_cm, total_m = 0.0, 0.0, 0.0, 0.0
    for node in dm.nodes:
        idx = node['idx'] * 6
        m_avg = (mx_nodal[idx] + my_nodal[idx + 1] + mz_nodal[idx + 2]) / 3.0
        x, y, z = node['coords']
        x_cm += m_avg * x
        y_cm += m_avg * y
        z_cm += m_avg * z
        total_m += m_avg

    if total_m > 1e-12:
        x_cm /= total_m
        y_cm /= total_m
        z_cm /= total_m

    print(f"[ROT] Center of Mass: ({x_cm:.3f}, {y_cm:.3f}, {z_cm:.3f})")

    r_rx = np.zeros(total_dofs)
    r_ry = np.zeros(total_dofs)
    r_rz = np.zeros(total_dofs)

    for node in dm.nodes:
        idx = node['idx'] * 6
        x, y, z = node['coords']
        dx = x - x_cm
        dy = y - y_cm
        dz = z - z_cm

        r_rz[idx + 0] = -dy   
        r_rz[idx + 1] = +dx    
        r_rz[idx + 5] = 1.0    

        r_rx[idx + 1] = -dz    
        r_rx[idx + 2] = +dy  
        r_rx[idx + 3] = 1.0 

        r_ry[idx + 0] = +dz   
        r_ry[idx + 2] = -dx    
        r_ry[idx + 4] = 1.0   

    if phi_full_all is not None and getattr(dm, 'has_rotated_nodes', False):
        M_full_csc = M_full.tocsc()
        Q_free = dm.Q_joint[:, is_free]
        r_rx_p = np.asarray(Q_free @ (Q_free.T @ r_rx)).ravel()
        r_ry_p = np.asarray(Q_free @ (Q_free.T @ r_ry)).ravel()
        r_rz_p = np.asarray(Q_free @ (Q_free.T @ r_rz)).ravel()
        total_mass_rx = float(r_rx_p @ (M_full_csc @ r_rx_p))
        total_mass_ry = float(r_ry_p @ (M_full_csc @ r_ry_p))
        total_mass_rz = float(r_rz_p @ (M_full_csc @ r_rz_p))
    else:
        r_rx_free = r_rx[is_free]
        r_ry_free = r_ry[is_free]
        r_rz_free = r_rz[is_free]

        total_mass_rx = float(r_rx_free @ M_free @ r_rx_free)
        total_mass_ry = float(r_ry_free @ M_free @ r_ry_free)
        total_mass_rz = float(r_rz_free @ M_free @ r_rz_free)

    print(f"[ROT] Generalized Rotational Mass: Rx={total_mass_rx:.3f}, Ry={total_mass_ry:.3f}, Rz={total_mass_rz:.3f}")

    rot_results = []
    sum_rx, sum_ry, sum_rz = 0.0, 0.0, 0.0

    for i in range(len(vals)):
        if phi_full_all is not None and getattr(dm, 'has_rotated_nodes', False):
            phi_raw = phi_full_all[:, i]
            Mn_raw = float(phi_raw @ (M_full_csc @ phi_raw))
            scale = 1.0 / np.sqrt(Mn_raw) if Mn_raw > 0 else 1.0
            phi = phi_raw * scale
            Mn = float(phi @ (M_full_csc @ phi)) or 1.0
            L_rx = float(phi @ (M_full_csc @ r_rx))
            L_ry = float(phi @ (M_full_csc @ r_ry))
            L_rz = float(phi @ (M_full_csc @ r_rz))
        else:
            phi_raw = vecs[:, i]
            Mn_raw = float(phi_raw.T @ M_free @ phi_raw)
            scale = 1.0 / np.sqrt(Mn_raw) if Mn_raw > 0 else 1.0
            phi = phi_raw * scale
            Mn = float(phi.T @ M_free @ phi)
            if Mn == 0:
                Mn = 1.0

            L_rx = float(phi.T @ M_free @ r_rx_free)
            L_ry = float(phi.T @ M_free @ r_ry_free)
            L_rz = float(phi.T @ M_free @ r_rz_free)

        L_rx_disp = float(L_rx)
        L_ry_disp = float(L_ry)
        L_rz_disp = float(L_rz)

        ratio_rx = (L_rx**2 / Mn) / total_mass_rx if total_mass_rx > 0 else 0.0
        ratio_ry = (L_ry**2 / Mn) / total_mass_ry if total_mass_ry > 0 else 0.0
        ratio_rz = (L_rz**2 / Mn) / total_mass_rz if total_mass_rz > 0 else 0.0

        sum_rx += ratio_rx
        sum_ry += ratio_ry
        sum_rz += ratio_rz

        rot_results.append({
            "Rx": ratio_rx, "SumRx": sum_rx,
            "Ry": ratio_ry, "SumRy": sum_ry,
            "Rz": ratio_rz, "SumRz": sum_rz,
            "Lrx": L_rx, "Lry": L_ry, "Lrz": L_rz,                 
            "Lrx_disp": L_rx_disp, "Lry_disp": L_ry_disp, "Lrz_disp": L_rz_disp,                      
        })

    return rot_results, {"Rx": total_mass_rx, "Ry": total_mass_ry, "Rz": total_mass_rz}

if __name__ == "__main__":
    test_in = os.path.join(current_dir, "test3.mf")
    test_out = os.path.join(current_dir, "test3_results.json")
    if os.path.exists(test_in):
        run_modal_analysis(test_in, test_out)
