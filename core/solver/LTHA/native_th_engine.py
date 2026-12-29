"""Native direct-integration Linear Time History solver (Newmark & HHT-alpha).

Supports:
- Ground acceleration records (U1, U2, U3)
- Arbitrary dynamic load patterns: P_k * scale * f_k(t - arrival_time)
- Free vibration from initial joint conditions (u0, v0) or released static preloads
- Held static preloads (e.g. gravity + dynamic loading)
- Undamped, Rayleigh, Modal, and discrete Link / Joint Spring viscous damping
- Rigid diaphragms, frame/shell/link/spring elements, energy balance & full histories
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import numpy as np
from scipy.linalg import eigh
from scipy.sparse import csc_matrix, diags, eye
from scipy.sparse.linalg import eigsh, splu, spsolve

_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
_SOLVER_DIR = os.path.dirname(_CURRENT_DIR)
_LINEAR_DIR = os.path.join(_SOLVER_DIR, "linear_static")
for _p in (_CURRENT_DIR, _SOLVER_DIR, _LINEAR_DIR):
    if _p not in sys.path:
        sys.path.append(_p)

from core.opensees_port.os_th_input import excitation_bundle, resolved_mass_source_name
from linear_static.assembler import GlobalAssembler
from linear_static.data_manager import DataManager
from linear_static.solver_kernel import LinearSolver, build_imposed_displacements
from core.solver.modal.mass_assembler import GlobalMassAssembler

COMPONENTS = ("Fx", "Fy", "Fz", "Mx", "My", "Mz")
DOF_TO_IDX = {"U1": 0, "U2": 1, "U3": 2, "R1": 3, "R2": 4, "R3": 5}


def _write_error(output_path, case_name, message):
    info = {
        "engine": "native",
        "type": "Time History",
        "th_subtype": "Linear",
        "case_name": case_name,
        "analysis_outcome": "invalid",
        "warnings": [str(message)],
    }
    Path(output_path).write_text(
        json.dumps({"status": "FAILED", "info": info, "error": str(message)}, indent=2),
        encoding="utf-8",
    )


def _compute_modes(K_ff, M_ff, n_req):
    """Compute smallest positive natural frequencies and M-orthonormal modes."""
    n_f = K_ff.shape[0]
    m_diag = np.asarray(M_ff.diagonal(), dtype=float)
    m_max = float(np.max(m_diag)) if n_f else 0.0
    if m_max <= 0.0:
        raise ValueError("No free inertial DOFs found for modal/period extraction.")
    inertial = m_diag > 1e-12 * m_max
    n_inert = int(np.count_nonzero(inertial))
    if n_inert == 0:
        raise ValueError("No free inertial DOFs found for modal/period extraction.")
    k_target = max(1, min(int(n_req), n_inert))
    m_min_pos = float(np.min(m_diag[inertial]))
    reg = (~inertial).astype(float) * (m_min_pos * 1e-12)
    M_reg = (M_ff + diags(reg, format="csc")).tocsc()

    if n_f <= 96 or k_target >= n_f - 1:
        vals, vecs = eigh(K_ff.toarray(), M_reg.toarray())
    else:
        k_solve = min(k_target + 2, n_f - 2)
        try:
            vals, vecs = eigsh(K_ff.tocsc(), k=k_solve, M=M_reg, sigma=0.0, which="LM")
            order = np.argsort(vals)
            vals, vecs = vals[order], vecs[:, order]
        except Exception:
            vals, vecs = eigh(K_ff.toarray(), M_reg.toarray())

    valid = np.isfinite(vals) & (vals > 1e-10) & (vals < 1e24)
    vals = vals[valid][:k_target]
    vecs = vecs[:, valid][:, :k_target]
    if len(vals) == 0:
        raise ValueError("No positive finite eigenvalues found. Check stiffness, mass, and restraints.")

    omegas = np.sqrt(vals)
    # Re-orthonormalize with respect to true M_ff.
    for i in range(vecs.shape[1]):
        gm = float(vecs[:, i] @ (M_ff @ vecs[:, i]))
        if gm > 0.0:
            vecs[:, i] /= math.sqrt(gm)
    periods = (2.0 * np.pi / omegas).tolist()
    return periods, omegas, vecs


def _assemble_pattern_load(dm, pattern_name):
    """Return (P_full, P_fef_full, fef_by_elem, global_wrench) for unit scale of pattern_name."""
    dm.load_case = {"name": "__th_pat__", "patterns": [(pattern_name, 1.0)]}
    asm = GlobalAssembler(dm)
    p_nodal = dm.build_load_vector()
    asm.P = np.zeros(dm.total_dofs)
    asm._add_member_loads()
    asm._add_shell_loads()
    p_fef = asm.P.copy()
    p_full = p_nodal + p_fef

    wrench = np.zeros(6, dtype=float)
    for node in dm.nodes:
        if not isinstance(node["id"], int):
            continue
        s = node["idx"] * 6
        vec = p_full[s : s + 6]
        if np.any(vec != 0.0):
            wrench += vec
            wrench[3:] += np.cross(node["coords"], vec[:3])
    return p_full, p_fef, wrench


def run_native_time_history(input_path, output_path, case_name, progress_callback=None, *, cancel_check=None):
    """Run Native direct-integration Linear Time History analysis."""
    progress = progress_callback or (lambda msg, pct: None)
    out_path = Path(output_path)

    try:
        with open(input_path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)

        lcs = {c["name"]: c for c in raw.get("load_cases", [])}
        if case_name not in lcs:
            raise ValueError(f"Load case '{case_name}' not found.")
        case = dict(lcs[case_name])

        # Tolerate legacy LTHA case dicts in raw files.
        if case.get("type") == "LTHA":
            if not case.get("th_loads") and case.get("ltha_loads"):
                case["th_loads"] = case["ltha_loads"]
            case.setdefault("th_damping_mode", "Modal")
            case.setdefault("th_zeta", float(case.get("ltha_damping", 0.05)))
            case["th_subtype"] = "Linear"

        progress(f"Case '{case_name}': preparing excitations & system matrices...", 4)
        motions, pattern_loads, init_conds, dt, duration = excitation_bundle(raw, case)
        count = max(1, math.ceil(duration / dt - 1e-12))

        stride = int(case.get("th_output_stride", 1) or 1)
        if stride < 1:
            raise ValueError("Time series output stride must be at least one.")

        dm = DataManager(input_path)
        dm.process_all(case_name=case_name)
        matrix_path = str(out_path).replace("_results.json", "_matrices.json")
        assembler = GlobalAssembler(dm, export_path=matrix_path)
        K_lil, _ = assembler.assemble_system()
        K_full = K_lil.tocsc()
        C_elem_full = assembler.build_element_damping_matrix().tocsc()
        K_frames_full = assembler.build_rayleigh_frame_stiffness().tocsc()

        ms_name = resolved_mass_source_name(raw, case)
        mass_asm = GlobalMassAssembler(dm)
        M_full = mass_asm.build_mass_matrix(ms_name).tocsc()
        m_diag_full = np.asarray(M_full.diagonal(), dtype=float)
        if not np.isfinite(m_diag_full).all() or np.any(m_diag_full < 0.0) or not np.any(m_diag_full > 0.0):
            raise ValueError(f"Mass source '{ms_name}' has no usable mass.")

        N = dm.total_dofs
        if getattr(dm, "has_rotated_nodes", False):
            free_full = dm.node_free_mask_joint()
        else:
            free_full = np.ones(N, dtype=bool)
            for node in dm.nodes:
                s = node["idx"] * 6
                free_full[s : s + 6] = np.logical_and(np.logical_not(node["restraints"]), dm.active_dofs)

        if assembler.T is not None:
            T_sys = assembler.T.tocsc()
            kept = np.asarray(assembler.kept_dofs, dtype=int)
        else:
            T_sys = eye(N, format="csc")
            kept = np.arange(N, dtype=int)

        K_sys = (T_sys.T @ K_full @ T_sys).tocsc()
        M_sys = (T_sys.T @ M_full @ T_sys).tocsc()
        C_elem_sys = (T_sys.T @ C_elem_full @ T_sys).tocsc()
        K_frames_sys = (T_sys.T @ K_frames_full @ T_sys).tocsc()
        free_sys = free_full[kept]

        row_activity = (
            np.asarray(abs(K_sys).sum(axis=1)).ravel()
            + np.asarray(abs(M_sys).sum(axis=1)).ravel()
            + np.asarray(abs(C_elem_sys).sum(axis=1)).ravel()
        )
        active_free = free_sys & (row_activity > 0.0)
        n_f = int(np.count_nonzero(active_free))
        if n_f == 0:
            raise ValueError("Model has no active free DOFs for dynamic analysis.")

        T_f = T_sys[:, active_free].tocsc()
        K_ff = K_sys[active_free, :][:, active_free].tocsc()
        M_ff = M_sys[active_free, :][:, active_free].tocsc()
        C_elem_ff = C_elem_sys[active_free, :][:, active_free].tocsc()
        K_frames_ff = K_frames_sys[active_free, :][:, active_free].tocsc()

        # Damping setup (Rayleigh, Modal, or Undamped + discrete link/spring damping C_elem_ff)
        mode = case.get("th_damping_mode", "Rayleigh")
        zeta = float(case.get("th_zeta", 0.05))
        if not math.isfinite(zeta) or zeta < 0.0:
            raise ValueError("Damping ratio must be finite and nonnegative.")
        if mode not in ("Rayleigh", "Modal"):
            raise ValueError(f"Unknown damping mode: {mode}")

        def _period_val(key):
            v = case.get(key)
            return 0.0 if v in (None, "Auto", "") else float(v)

        t1, t2 = _period_val("th_t1"), _period_val("th_t2")
        override = bool(case.get("th_rayleigh_override", False))

        n_modes_req = int(case.get("num_modes", 12)) if mode == "Modal" else 3
        periods, omegas, phi = _compute_modes(K_ff, M_ff, n_modes_req)
        damping_meta = {"mode": mode, "zeta": zeta, "periods": periods}

        alpha_m = 0.0
        beta_k = 0.0
        C_modal_ff = csc_matrix((n_f, n_f))
        if mode == "Modal":
            if zeta > 0.0:
                m_phi = M_ff @ phi  # (n_f, n_m)
                coeff = 2.0 * zeta * omegas
                C_modal_dense = (m_phi * coeff[None, :]) @ m_phi.T
                C_modal_ff = csc_matrix(C_modal_dense)
            C_struct_ff = C_modal_ff
            C_struct_full = csc_matrix((N, N))
        else:
            if override:
                alpha_m = float(case.get("th_alpha_m", 0.0))
                beta_k = float(case.get("th_beta_k", 0.0))
            elif zeta == 0.0:
                alpha_m = beta_k = 0.0
            else:
                p1 = t1 or periods[0]
                p2 = t2 or periods[min(2, len(periods) - 1)]
                w1, w2 = 2.0 * np.pi / p1, 2.0 * np.pi / p2
                alpha_m = 2.0 * zeta * w1 * w2 / (w1 + w2)
                beta_k = 2.0 * zeta / (w1 + w2)
            if not all(math.isfinite(x) and x >= 0.0 for x in (alpha_m, beta_k, t1, t2)):
                raise ValueError("Invalid Rayleigh coefficients or periods.")
            C_struct_ff = (alpha_m * M_ff + beta_k * K_frames_ff).tocsc()
            C_struct_full = (alpha_m * M_full + beta_k * K_frames_full).tocsc()
            damping_meta.update(alpha_M=alpha_m, beta_K=beta_k, stiffness="Initial")

        C_ff = (C_struct_ff + C_elem_ff).tocsc()
        C_full = (C_struct_full + C_elem_full).tocsc()

        # Precompute spatial load vectors for dynamic load patterns
        pat_full_map, pat_fef_map, pat_wrench_map = {}, {}, {}
        for pl in pattern_loads:
            if pl.pattern_name not in pat_full_map:
                pf, pfef, wr = _assemble_pattern_load(dm, pl.pattern_name)
                pat_full_map[pl.pattern_name] = pf
                pat_fef_map[pl.pattern_name] = pfef
                pat_wrench_map[pl.pattern_name] = wr
        pat_f_map = {name: np.asarray(T_f.T @ vec).ravel() for name, vec in pat_full_map.items()}

        # Ground motion influence vectors (per translational direction 0,1,2)
        iota_full = np.zeros((N, 3), dtype=float)
        for node in dm.nodes:
            s = node["idx"] * 6
            for d in range(3):
                iota_full[s + d, d] = 1.0
        M_iota_full = M_full @ iota_full
        M_iota_f = np.asarray(T_f.T @ M_iota_full)

        # Initial conditions: optional Linear Static continuation (Hold or Release) + direct (u0, v0)
        u0_f = np.zeros(n_f, dtype=float)
        v0_f = np.zeros(n_f, dtype=float)
        P_hold_full = np.zeros(N, dtype=float)
        P_hold_f = np.zeros(n_f, dtype=float)
        u_imp_hold_full = np.zeros(N, dtype=float)

        cont_name = (case.get("nl_params") or {}).get("continue_from_case") or case.get("continue_from_case")
        pred_case = lcs.get(cont_name) if cont_name else None
        if pred_case is not None and pred_case.get("type") == "Linear Static":
            dm.load_case = {"name": pred_case["name"], "patterns": pred_case.get("loads", [])}
            asm_pre = GlobalAssembler(dm)
            K_pre, P_pre = asm_pre.assemble_system()
            solver_pre = LinearSolver(K_pre, P_pre, dm, T=asm_pre.T, kept_dofs=asm_pre.kept_dofs)
            U_pre, _ = solver_pre.solve()
            u_imp_pre, _ = build_imposed_displacements(dm, free_full)
            U_pre_joint = (
                np.asarray(dm.Q_joint.T @ U_pre).ravel()
                if getattr(dm, "has_rotated_nodes", False)
                else U_pre
            )
            u0_f = U_pre_joint[kept][active_free].copy()
            if case.get("th_initial_load_mode", "Hold") == "Hold":
                P_hold_full = P_pre.copy()
                P_hold_f = np.asarray(T_f.T @ P_hold_full).ravel()
                u_imp_hold_full = u_imp_pre.copy()

        # Direct joint initial conditions (u0, v0)
        kept_pos = {int(g): i for i, g in enumerate(kept)}
        active_indices = np.flatnonzero(active_free)
        sys_to_f = {int(s_i): f_i for f_i, s_i in enumerate(active_indices)}

        u0_clamps = []
        for nid, dof_str, u0, v0 in init_conds:
            if nid not in dm.node_id_to_idx:
                raise ValueError(f"Initial condition references unknown joint {nid}.")
            d_i = DOF_TO_IDX[dof_str]
            g_dof = dm.node_id_to_idx[nid] * 6 + d_i
            if not free_full[g_dof]:
                if abs(u0) > 0.0 or abs(v0) > 0.0:
                    raise ValueError(f"Initial condition on restrained/inactive DOF: joint {nid} {dof_str}.")
                continue
            s_i = kept_pos.get(g_dof)
            if s_i is None or s_i not in sys_to_f:
                raise ValueError(f"Initial condition on constrained/inactive DOF: joint {nid} {dof_str}.")
            f_i = sys_to_f[s_i]
            u0_clamps.append((f_i, float(u0)))
            if abs(v0) > 0.0:
                v0_f[f_i] += float(v0)

        if any(abs(u0) > 0.0 for _, u0 in u0_clamps):
            c_idx = np.array([fi for fi, _ in u0_clamps], dtype=int)
            du_c = np.array([u0 for _, u0 in u0_clamps], dtype=float)
            mask_u = np.ones(n_f, dtype=bool)
            mask_u[c_idx] = False
            u_idx = np.flatnonzero(mask_u)
            du_f = np.zeros(n_f, dtype=float)
            du_f[c_idx] = du_c
            if len(u_idx) > 0:
                K_uu = K_ff[u_idx, :][:, u_idx].tocsc()
                K_uc = K_ff[u_idx, :][:, c_idx]
                du_f[u_idx] = spsolve(K_uu, -(K_uc @ du_c))
            u0_f = u0_f + du_f

        # Integrator parameters
        method = case.get("th_integrator", "Newmark")
        if method == "Newmark":
            gamma = float(case.get("th_gamma", 0.5))
            beta = float(case.get("th_beta", 0.25))
            if not all(math.isfinite(x) and x > 0.0 for x in (gamma, beta)):
                raise ValueError("Newmark gamma and beta must be positive and finite.")
            alpha = 1.0
        elif method == "HHT":
            alpha = float(case.get("th_alpha", 0.9))
            if not (2.0 / 3.0 <= alpha <= 1.0):
                raise ValueError("HHT alpha must be between 2/3 and 1.")
            gamma = 1.5 - alpha
            beta = 0.25 * (2.0 - alpha) ** 2
        else:
            raise ValueError(f"Unknown transient integrator: {method}")

        def _forcing_at(t):
            ag = np.zeros(6, dtype=float)
            vg = np.zeros(6, dtype=float)
            ug = np.zeros(6, dtype=float)
            for m in motions:
                ag[m.dof - 1], vg[m.dof - 1] = m.at(t)
                ug[m.dof - 1] = m.ground_displacement(t)
            p_dyn_f = -(M_iota_f @ ag[:3])
            p_ext_full = np.zeros(N, dtype=float)
            p_fef_full = np.zeros(N, dtype=float)
            wrench = np.zeros(6, dtype=float)
            for pl in pattern_loads:
                fac = pl.at(t) * pl.scale
                if fac == 0.0:
                    continue
                p_dyn_f = p_dyn_f + fac * pat_f_map[pl.pattern_name]
                p_ext_full += fac * pat_full_map[pl.pattern_name]
                p_fef_full += fac * pat_fef_map[pl.pattern_name]
                wrench += fac * pat_wrench_map[pl.pattern_name]
            return p_dyn_f + P_hold_f, p_ext_full, p_fef_full, wrench, ag, vg, ug

        # Initial acceleration at t = 0+ on inertial DOFs (0 on massless rotational DOFs)
        p0_f, p_ext0_full, p_fef0_full, wrench0, ag0, vg0, ug0 = _forcing_at(0.0)
        r0 = p0_f - (K_ff @ u0_f) - (C_ff @ v0_f)
        m_ff_diag = np.asarray(M_ff.diagonal(), dtype=float)
        m_pos = m_ff_diag > 1e-12 * max(1.0, float(np.max(m_ff_diag)))
        a0_f = np.zeros(n_f, dtype=float)
        if np.any(m_pos):
            M_ii = M_ff[m_pos, :][:, m_pos].tocsc()
            # Check diagonal fast path
            if M_ii.nnz == int(np.count_nonzero(m_pos)):
                a0_f[m_pos] = r0[m_pos] / m_ff_diag[m_pos]
            else:
                a0_f[m_pos] = spsolve(M_ii, r0[m_pos])

        # Pre-factorize constant-dt effective stiffness
        def _build_step_ops(h):
            c0 = 1.0 / (beta * h * h)
            c1 = gamma / (beta * h)
            c2 = 1.0 / (beta * h)
            c3 = 0.5 / beta - 1.0
            c4 = gamma / beta - 1.0
            c5 = h * (0.5 * gamma / beta - 1.0)
            K_eff = (c0 * M_ff + (alpha * c1) * C_ff + alpha * K_ff).tocsc()
            return splu(K_eff), (c0, c1, c2, c3, c4, c5)

        lu_main, coeffs_main = _build_step_ops(dt)

        # Bookkeeping for physical nodes, supports, and frame elements
        physical_nodes = [n for n in dm.nodes if isinstance(n["id"], int)]
        phys_ids = [str(n["id"]) for n in physical_nodes]
        phys_starts = np.array([n["idx"] * 6 for n in physical_nodes], dtype=int)

        # Support rows (including phantom link ground nodes mapped back to parent physical node)
        support_rows = []
        rot_support_nodes = []
        support_node_set = set()
        for node in dm.nodes:
            nid = node["id"]
            owner = str(nid).split("~Link")[0] if isinstance(nid, str) and "~Link" in nid else str(nid)
            restraints = node["restraints"]
            s = node["idx"] * 6
            coords = np.asarray(node["coords"], dtype=float)
            has_r = any(restraints)
            if node.get("is_rotated") and (has_r or node.get("spring_matrix") is not None or node.get("spring_damping_matrix") is not None):
                support_node_set.add(owner)
                rot_support_nodes.append((
                    s,
                    owner,
                    np.asarray(restraints, dtype=bool),
                    node["T_joint"],
                    coords,
                    node.get("spring_matrix"),
                    node.get("spring_damping_matrix"),
                ))
                continue
            for d in range(6):
                if restraints[d]:
                    support_rows.append((s + d, owner, d, coords))
            if has_r:
                support_node_set.add(owner)
        # Also include unrotated nodes with joint springs as reaction-bearing supports
        spring_owners = []
        for node in physical_nodes:
            if node.get("is_rotated"):
                continue
            if node.get("spring_matrix") is not None or node.get("spring_damping_matrix") is not None:
                owner = str(node["id"])
                support_node_set.add(owner)
                spring_owners.append((node["idx"] * 6, owner, np.asarray(node["coords"], dtype=float),
                                      node.get("spring_matrix"), node.get("spring_damping_matrix")))

        restrained_node_ids = sorted(support_node_set, key=lambda x: (int(x) if x.isdigit() else 10**9, x))
        sup_owner_idx = {nid: i for i, nid in enumerate(restrained_node_ids)}
        n_sup = len(restrained_node_ids)
        sup_dofs = np.array([r[0] for r in support_rows], dtype=int) if support_rows else np.array([], dtype=int)
        K_sup = K_full.tocsr()[sup_dofs, :] if len(sup_dofs) else None
        C_sup = C_full.tocsr()[sup_dofs, :] if len(sup_dofs) else None
        K_full_csr = K_full.tocsr() if rot_support_nodes else None
        C_full_csr = C_full.tocsr() if rot_support_nodes else None

        # Element matrices for force recovery
        matrices_data = {}
        if os.path.exists(matrix_path):
            with open(matrix_path, "r", encoding="utf-8") as mf:
                matrices_data = json.load(mf)
        elem_recovery = []
        for el in dm.elements:
            eid = str(el["id"])
            if eid in matrices_data:
                k_m = np.asarray(matrices_data[eid]["k"], dtype=float)
                t_m = np.asarray(matrices_data[eid]["t"], dtype=float)
                idx_i, idx_j = el["node_indices"]
                elem_recovery.append((eid, idx_i * 6, idx_j * 6, k_m @ t_m))

        shell_ids = []
        shell_dof_idx = None
        shell_R = None
        shell_xyz = None
        shell_min = None
        shell_max = None
        if getattr(dm, "shells", None):
            from core.shell_postprocess import build_batch_recovery_operator
            shell_ids, _, shell_R, shell_xyz = build_batch_recovery_operator(dm.shells)
            shell_dof_idx = np.array(
                [[nidx * 6 + k for nidx in sh.node_indices for k in range(6)] for sh in dm.shells],
                dtype=np.int32,
            )
            shell_min = np.full((len(shell_ids), 4, 8), np.inf, dtype=np.float64)
            shell_max = np.full((len(shell_ids), 4, 8), -np.inf, dtype=np.float64)

        # History & envelope accumulators
        hist = {
            "time": [],
            "base_reaction_history": [],
            "base_damping_history": [],
            "base_dynamic_history": [],
            "applied_force_history": [],
            "ground_acceleration": [],
            "ground_velocity": [],
            "ground_displacement": [],
            "energy_input": [],
            "energy_kinetic": [],
            "energy_damping": [],
            "energy_strain": [],
            "energy_residual": [],
        }
        for nid in phys_ids:
            hist["node_" + nid] = []
            hist["vel_node_" + nid] = []
            hist["acc_node_" + nid] = []
        for nid in restrained_node_ids:
            hist["reac_node_" + nid] = []
        for eid, _, _, _ in elem_recovery:
            hist["force_elem_" + eid] = []

        bounds = {}

        def _upd_env(name, arr):
            if name not in bounds:
                bounds[name] = [arr.copy(), arr.copy()]
            else:
                np.minimum(bounds[name][0], arr, out=bounds[name][0])
                np.maximum(bounds[name][1], arr, out=bounds[name][1])

        u_f, v_f, a_f = u0_f.copy(), v0_f.copy(), a0_f.copy()
        energy = np.zeros(3, dtype=float)  # input, damping, strain
        prev_energy_state = None
        preload_is_held = not bool(
            (pred_case is not None and case.get("th_initial_load_mode", "Hold") == "Release")
            or any(abs(u0) > 0.0 for _, _, u0, _ in init_conds)
        )
        f_int0_f = (K_ff @ u0_f) if preload_is_held else np.zeros(n_f, dtype=float)
        initial_kinetic = 0.5 * float(v0_f @ (M_ff @ v0_f))

        def _record(step_idx, t_now, p_ext_full, p_fef_full, wrench, ag, vg, ug, force_save=False):
            nonlocal prev_energy_state
            u_full = np.asarray(T_f @ u_f).ravel() + u_imp_hold_full
            v_full = np.asarray(T_f @ v_f).ravel()
            a_full = np.asarray(T_f @ a_f).ravel()

            # Energy balance in reduced free coordinates
            p_dyn_now = -(M_iota_f @ ag[:3]) + np.asarray(T_f.T @ p_ext_full).ravel()
            f_damp_now = C_ff @ v_f
            f_int_now = K_ff @ u_f
            kinetic = 0.5 * float(v_f @ (M_ff @ v_f))
            if prev_energy_state is not None:
                ou, op, od, oi = prev_energy_state
                du = u_f - ou
                energy[0] += 0.5 * float(np.dot(p_dyn_now + op, du))
                energy[1] += 0.5 * float(np.dot(f_damp_now + od, du))
                energy[2] += float(np.dot(0.5 * (f_int_now + oi) - f_int0_f, du))
            prev_energy_state = (u_f.copy(), p_dyn_now.copy(), f_damp_now.copy(), f_int_now.copy())

            u_nodes = np.array([u_full[s : s + 6] for s in phys_starts], dtype=float)
            v_nodes = np.array([v_full[s : s + 6] for s in phys_starts], dtype=float)
            a_nodes = np.array([a_full[s : s + 6] for s in phys_starts], dtype=float)

            # Support reactions (resisting, damping, dynamic)
            reac_nodes = np.zeros((n_sup, 6), dtype=float)
            base_res = np.zeros(6, dtype=float)
            base_damp = np.zeros(6, dtype=float)
            base_dyn = np.zeros(6, dtype=float)

            if len(sup_dofs):
                r_k = np.asarray(K_sup @ u_full).ravel()
                r_c = np.asarray(C_sup @ v_full).ravel()
                r_m = m_diag_full[sup_dofs] * (a_full[sup_dofs] + ag[sup_dofs % 6])
                r_p = p_ext_full[sup_dofs] + P_hold_full[sup_dofs]
                for row_k, (gdof, owner, d_comp, xyz) in enumerate(support_rows):
                    val_res = r_k[row_k] + r_c[row_k] - r_p[row_k]
                    val_dyn = val_res + r_m[row_k]
                    val_dmp = r_c[row_k]
                    oi = sup_owner_idx[owner]
                    reac_nodes[oi, d_comp] += val_res
                    base_res[d_comp] += val_res
                    base_damp[d_comp] += val_dmp
                    base_dyn[d_comp] += val_dyn
                    if d_comp < 3:
                        fv = np.zeros(3); fv[d_comp] = val_res
                        base_res[3:] += np.cross(xyz, fv)
                        fv[d_comp] = val_dmp
                        base_damp[3:] += np.cross(xyz, fv)
                        fv[d_comp] = val_dyn
                        base_dyn[3:] += np.cross(xyz, fv)

            for s_idx, owner, xyz, k_spr, c_spr in spring_owners:
                oi = sup_owner_idx[owner]
                q_k = (k_spr @ u_full[s_idx : s_idx + 6]) if k_spr is not None else np.zeros(6)
                q_c = (c_spr @ v_full[s_idx : s_idx + 6]) if c_spr is not None else np.zeros(6)
                q_tot = q_k + q_c
                reac_nodes[oi] += q_tot
                base_res += q_tot
                base_res[3:] += np.cross(xyz, q_tot[:3])
                base_damp += q_c
                base_damp[3:] += np.cross(xyz, q_c[:3])
                base_dyn += q_tot
                base_dyn[3:] += np.cross(xyz, q_tot[:3])

            for s_idx, owner, r_mask, T_j, xyz, k_spr, c_spr in rot_support_nodes:
                oi = sup_owner_idx[owner]
                sl = slice(s_idx, s_idx + 6)
                r_k = np.asarray(K_full_csr[sl, :] @ u_full).ravel()
                r_c = np.asarray(C_full_csr[sl, :] @ v_full).ravel()
                r_p = p_ext_full[sl] + P_hold_full[sl]
                r_m = m_diag_full[sl] * (a_full[sl] + ag)
                res_glob = r_k + r_c - r_p
                dyn_glob = res_glob + r_m
                q_k = (k_spr @ u_full[sl]) if k_spr is not None else np.zeros(6)
                q_c = (c_spr @ v_full[sl]) if c_spr is not None else np.zeros(6)
                q_tot = q_k + q_c
                out_res = T_j.T @ np.where(r_mask, T_j @ res_glob, T_j @ q_tot)
                out_dmp = T_j.T @ np.where(r_mask, T_j @ r_c, T_j @ q_c)
                out_dyn = T_j.T @ np.where(r_mask, T_j @ dyn_glob, T_j @ q_tot)
                reac_nodes[oi] += out_res
                base_res += out_res
                base_res[3:] += np.cross(xyz, out_res[:3])
                base_damp += out_dmp
                base_damp[3:] += np.cross(xyz, out_dmp[:3])
                base_dyn += out_dyn
                base_dyn[3:] += np.cross(xyz, out_dyn[:3])

            for ename, arr in (
                ("displacements", u_nodes),
                ("velocities_rel", v_nodes),
                ("accelerations_rel", a_nodes),
                ("velocities", v_nodes + vg),
                ("accelerations", a_nodes + ag),
                ("reactions", reac_nodes),
                ("base_reaction", base_res),
            ):
                _upd_env(ename, arr)

            elem_f_now = {}
            for eid, si, sj, kT in elem_recovery:
                ue = np.concatenate((u_full[si : si + 6], u_full[sj : sj + 6]))
                fe = kT @ ue
                elem_f_now[eid] = fe
                _upd_env("force_" + eid, fe)

            if shell_R is not None:
                u_sh = u_full[shell_dof_idx]
                gp_sh = np.einsum("egkj,ej->egk", shell_R, u_sh)
                np.minimum(shell_min, gp_sh, out=shell_min)
                np.maximum(shell_max, gp_sh, out=shell_max)

            if force_save or (step_idx % stride == 0):
                hist["time"].append(float(t_now))
                hist["base_reaction_history"].append(base_res)
                hist["base_damping_history"].append(base_damp)
                hist["base_dynamic_history"].append(base_dyn)
                hist["applied_force_history"].append(wrench)
                hist["ground_acceleration"].append(ag)
                hist["ground_velocity"].append(vg)
                hist["ground_displacement"].append(ug)
                hist["energy_input"].append(float(energy[0]))
                hist["energy_kinetic"].append(float(kinetic))
                hist["energy_damping"].append(float(energy[1]))
                hist["energy_strain"].append(float(energy[2]))
                hist["energy_residual"].append(float(energy[0] - (kinetic - initial_kinetic) - energy[1] - energy[2]))
                for i_n, nid in enumerate(phys_ids):
                    hist["node_" + nid].append(u_nodes[i_n])
                    hist["vel_node_" + nid].append(v_nodes[i_n])
                    hist["acc_node_" + nid].append(a_nodes[i_n])
                for i_s, nid in enumerate(restrained_node_ids):
                    hist["reac_node_" + nid].append(reac_nodes[i_s])
                for eid, fe in elem_f_now.items():
                    hist["force_elem_" + eid].append(fe)

        # Record t = 0
        _record(0, 0.0, p_ext0_full, p_fef0_full, wrench0, ag0, vg0, ug0, force_save=True)

        outcome = "complete"
        t_cur = 0.0
        for k in range(1, count + 1):
            if cancel_check and cancel_check():
                outcome = "cancelled"
                break
            target = min(k * dt, duration)
            h = target - t_cur
            if abs(h - dt) <= 1e-12 * max(1.0, dt):
                lu, (c0, c1, c2, c3, c4, c5) = lu_main, coeffs_main
            else:
                lu, (c0, c1, c2, c3, c4, c5) = _build_step_ops(h)

            t_force = t_cur + alpha * h
            p_force_f, _, _, _, _, _, _ = _forcing_at(t_force)
            rhs = (
                p_force_f
                + M_ff @ (c0 * u_f + c2 * v_f + c3 * a_f)
                + alpha * (C_ff @ (c1 * u_f + c4 * v_f + c5 * a_f))
            )
            if alpha != 1.0:
                rhs = rhs - (1.0 - alpha) * (K_ff @ u_f + C_ff @ v_f)

            u_new = lu.solve(rhs)
            du = u_new - u_f
            a_new = c0 * du - c2 * v_f - c3 * a_f
            v_new = c1 * du - c4 * v_f - c5 * a_f
            u_f, v_f, a_f = u_new, v_new, a_new
            t_cur = target

            _, p_ext_now, p_fef_now, wrench_now, ag_now, vg_now, ug_now = _forcing_at(t_cur)
            _record(k, t_cur, p_ext_now, p_fef_now, wrench_now, ag_now, vg_now, ug_now, force_save=(k == count))

            if k == count or k % max(1, count // 25) == 0:
                pct = min(98, 10 + int(85 * k / count))
                progress(f"Case '{case_name}': t = {t_cur:.2f} / {duration:.2f} s ({pct}%)", pct)

        # Write archive and JSON result
        history_path = out_path.with_name(out_path.stem.removesuffix("_results") + "_TH_history.npz")
        npz_out = {k: np.asarray(v, dtype=float) for k, v in hist.items()}
        np.savez_compressed(history_path, **npz_out)

        def _nodes_dict(ids, arr):
            return {nid: arr[i].tolist() for i, nid in enumerate(ids)}

        info = {
            "engine": "native",
            "type": "Time History",
            "th_subtype": "Linear",
            "case_name": case_name,
            "analysis_outcome": outcome,
            "mass_source": ms_name,
            "dt": dt,
            "history_dt": dt * stride,
            "duration_s": duration,
            "stopped_time_s": t_cur,
            "n_steps": len(hist["time"]),
            "steps_accepted": count if outcome == "complete" else len(hist["time"]) - 1,
            "directions": ["XYZ"[m.dof - 1] for m in motions],
            "damping": damping_meta,
            "periods": periods,
            "integrator": method,
        }

        accel_arr = npz_out["ground_acceleration"]
        result = {
            "status": "SUCCESS" if outcome == "complete" else "INCOMPLETE",
            "info": info,
            "history_path": str(history_path.resolve()),
            "restrained_nodes": restrained_node_ids,
            "accel_history": {"XYZ"[m.dof - 1]: accel_arr[:, m.dof - 1].tolist() for m in motions},
        }
        for name in (
            "displacements", "velocities_rel", "accelerations_rel",
            "velocities", "accelerations", "reactions", "base_reaction",
        ):
            low, high = bounds[name]
            abs_v = np.maximum(-low, high)
            for ext, val in (("min", low), ("max", high), ("abs", abs_v)):
                if name == "base_reaction":
                    result[f"{name}_{ext}"] = dict(zip(COMPONENTS, val.tolist()))
                else:
                    ids = restrained_node_ids if name == "reactions" else phys_ids
                    result[f"{name}_{ext}"] = _nodes_dict(ids, val)
        result["displacements"] = result["displacements_abs"]
        result["base_reaction"] = result["base_reaction_abs"]

        forces_min, forces_max, forces_abs = {}, {}, {}
        for eid, _, _, _ in elem_recovery:
            lo, hi = bounds["force_" + eid]
            forces_min[eid] = lo.tolist()
            forces_max[eid] = hi.tolist()
            forces_abs[eid] = np.maximum(-lo, hi).tolist()
        result["forces_min"] = forces_min
        result["forces_max"] = forces_max
        result["forces_abs"] = forces_abs

        if shell_R is not None and np.all(np.isfinite(shell_min)):
            from core.shell_postprocess import format_gp_array_to_shell_forces_dict
            shell_abs = np.maximum(np.abs(shell_min), np.abs(shell_max))
            result["shell_forces_min"] = format_gp_array_to_shell_forces_dict(shell_ids, shell_min, shell_xyz)
            result["shell_forces_max"] = format_gp_array_to_shell_forces_dict(shell_ids, shell_max, shell_xyz)
            result["shell_forces_abs"] = format_gp_array_to_shell_forces_dict(shell_ids, shell_abs, shell_xyz)
            result["shell_forces"] = result["shell_forces_abs"]

        out_path.write_text(json.dumps(result, allow_nan=False, separators=(",", ":")), encoding="utf-8")
        progress(f"Case '{case_name}': complete.", 100)
        return outcome == "complete"
    except Exception as exc:
        _write_error(out_path, case_name, exc)
        progress(f"Case '{case_name}': {exc}", 100)
        return False
