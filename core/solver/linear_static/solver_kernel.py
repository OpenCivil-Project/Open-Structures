import numpy as np
from scipy.sparse.linalg import spsolve
from scipy.sparse import csc_matrix
from error_definitions import SolverException


def check_staged_stiffness(K_ff):
    """Detect an unloaded mechanism before a zero residual can skip solving.

    Diagonal scaling removes force/length unit differences before inspecting LU
    pivots. This is a rank check only; it changes no stiffness or equilibrium.
    Empty inactive DOFs must already have been removed by the stage partition.
    """
    from scipy.sparse import diags
    from scipy.sparse.linalg import splu
    if K_ff.shape[0] == 0:
        return
    diagonal = np.asarray(K_ff.diagonal(), dtype=float)
    if np.any(diagonal <= 0.) or not np.all(np.isfinite(diagonal)):
        raise SolverException('E301', 'Staged model has a mechanism or invalid stiffness')
    D = diags(1. / np.sqrt(diagonal), format='csc')
    scaled = (D @ K_ff @ D).tocsc()
    try:
        factor = splu(scaled)
    except (RuntimeError, ValueError) as error:
        raise SolverException('E301', f'Staged model has a mechanism: {error}')
    pivots = np.abs(factor.U.diagonal())
    if not np.all(np.isfinite(pivots)) or np.min(pivots) <= 1e-13 * max(1., float(np.max(pivots))):
        raise SolverException('E301', 'Staged model has a singular mechanism')

def format_nodal_reaction_global(node, disp_glob, reac_glob, spring_disp=None):
    """Return 6-vector global reaction [Fx..Mz] honoring rotated Joint Local Axes."""
    disp_glob = np.asarray(disp_glob, dtype=float)
    reac_glob = np.asarray(reac_glob, dtype=float)
    spring_force = np.zeros(6, dtype=float)
    K_spring = node.get('spring_matrix')
    if K_spring is not None:
        sd = disp_glob if spring_disp is None else np.asarray(spring_disp, dtype=float)
        spring_force = -(K_spring @ sd)
    restraints = node['restraints']
    T_j = node.get('T_joint')
    if T_j is None:
        output_reac = np.zeros(6, dtype=float)
        for i in range(6):
            output_reac[i] = reac_glob[i] if restraints[i] else spring_force[i]
        return output_reac
    r_loc = T_j @ reac_glob
    s_loc = T_j @ spring_force
    out_loc = np.where(np.asarray(restraints, dtype=bool), r_loc, s_loc)
    return T_j.T @ out_loc


def build_imposed_displacements(dm, is_free):
    """
    Extracts Ground Displacements from the active load case, for a given
    full-DOF is_free mask (in Joint coordinates; identical to Global for unrotated nodes).
    Per standard FEA logic, we ONLY apply these to DOFs that are restrained.

    Standalone module-level version of LinearSolver._build_imposed_displacements
    so the nonlinear engine (P-Delta / Large Displacements) can share the
    exact same ground-displacement logic instead of re-implementing it -
    LinearSolver below now just delegates to this.
    """
    U_imp = np.zeros(dm.total_dofs)
    active_patterns = {pat: scale for pat, scale in dm.load_case['patterns']}

    has_imposed = False
    for load in dm.raw.get('loads', []):
        pat = load.get('pattern') or load.get('pattern_name')
        if load.get('type') == 'ground_displacement' and pat in active_patterns:
            scale = active_patterns[pat]
            node_idx = dm.node_id_to_idx[load['node_id']]
            start = node_idx * 6

            vals = [
                load.get('ux', 0.0), load.get('uy', 0.0), load.get('uz', 0.0),
                load.get('rx', 0.0), load.get('ry', 0.0), load.get('rz', 0.0)
            ]
            coord = str(load.get('coord', load.get('coord_system', 'GLOBAL')) or 'GLOBAL').strip().upper()
            T_j = dm.nodes[node_idx].get('T_joint')
            if T_j is not None and coord == 'GLOBAL':
                vals = (T_j @ np.asarray(vals, dtype=float)).tolist()

            dof_names = ['UX', 'UY', 'UZ', 'RX', 'RY', 'RZ']
            for i, val in enumerate(vals):
                if abs(val) > 1e-12:

                    if not is_free[start + i]:
                        U_imp[start + i] += val * scale
                        has_imposed = True
                    else:
                        print(f"      [!] Warning: Ground Displacement {val} on Node {load['node_id']} ({dof_names[i]}) ignored because it is a FREE Degree of Freedom.")

    return U_imp, has_imposed

class LinearSolver:
    def __init__(self, K_global, P_global, data_manager, T=None, kept_dofs=None):
        self.K = K_global
        self.P = P_global
        self.dm = data_manager
        self.T = T                                                            
        self.kept_dofs = kept_dofs                                           
        
        self.U_full = np.zeros(self.dm.total_dofs)
        self.Reactions = np.zeros(self.dm.total_dofs)

    def _build_imposed_displacements(self, is_free):
        """
        Extracts Ground Displacements from the active load case.
        Per standard FEA logic, we ONLY apply these to DOFs that are restrained.

        Delegates to the module-level build_imposed_displacements() so the
        nonlinear engine can share this exact logic. Behavior unchanged.
        """
        return build_imposed_displacements(self.dm, is_free)

    def solve_increment(self, initial, reference_force, prescribed, constraint_offset=None):
        """Restore equilibrium about a carried state using this elastic stiffness.

        Element installation references contribute ``reference_force = sum(K_e u_e0)``.
        Thus the internal force is K u - reference_force; loads are total, not reapplied
        increments. Affine constraint offsets permit installing a diaphragm at the
        current position. Zero-stiffness, unloaded DOFs retain their prior position;
        a loaded disconnected DOF or a genuine singular mechanism fails explicitly.
        The ordinary absolute solve is deliberately unchanged.
        """
        import warnings
        from scipy.sparse import eye
        from scipy.sparse.linalg import MatrixRankWarning

        n = self.dm.total_dofs
        initial = np.asarray(initial, dtype=float)
        reference_force = np.asarray(reference_force, dtype=float)
        prescribed = np.asarray(prescribed, dtype=float)
        if getattr(self.dm, 'has_rotated_nodes', False):
            free_full = self.dm.node_free_mask_joint()
            initial_joint = np.asarray(self.dm.Q_joint.T @ initial).ravel()
        else:
            free_full = np.ones(n, dtype=bool)
            for node in self.dm.nodes:
                start = node['idx'] * 6
                free_full[start:start + 6] = np.logical_and(
                    np.logical_not(node['restraints']), self.dm.active_dofs)
            initial_joint = initial
        T = self.T if self.T is not None else eye(n, format='csr')
        kept = np.asarray(self.kept_dofs if self.T is not None else range(n), dtype=int)
        if self.T is not None:
            eliminated = sorted(set(range(n)) - set(kept))
            bad = [d for d in eliminated if not free_full[d]]
            if bad:
                raise SolverException('E205', f'Restrained diaphragm slave DOFs: {bad}')
        offset = np.zeros(n) if constraint_offset is None else np.asarray(constraint_offset)
        # Correction to affine constraints before the free equilibrium increment.
        correction = offset + T @ initial_joint[kept] - initial
        delta_sys = np.zeros(len(kept))
        free = free_full[kept]
        delta_sys[~free] = prescribed[kept][~free] - initial_joint[kept][~free]
        correction += T @ delta_sys
        K = self.K.tocsr()
        residual = self.P - (K @ initial - reference_force)
        rhs = np.asarray(T.T @ (residual - K @ correction)).ravel()
        reduced = (T.T @ K @ T).tocsc()
        # Exact released or disconnected equations have no stiffness. They are
        # omitted only when unloaded; this adds no stabilizing spring.
        empty = np.asarray(abs(reduced).sum(axis=1)).ravel() == 0.0
        tolerance = 1e-10 * max(1.0, float(np.linalg.norm(self.P)))
        if np.any(free & empty & (abs(rhs) > tolerance)):
            raise SolverException('E301', 'Load on an inactive/disconnected or fully released DOF')
        solve_mask = free & ~empty
        K_ff = reduced[solve_mask, :][:, solve_mask]
        check_staged_stiffness(K_ff)
        self.num_free_dofs, self.K_ff_nnz = K_ff.shape[0], K_ff.nnz
        if self.num_free_dofs:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter('error', MatrixRankWarning)
                    du = spsolve(K_ff, rhs[solve_mask])
            except (RuntimeError, ValueError, MatrixRankWarning) as exc:
                raise SolverException('E301', f'Staged model has a mechanism: {exc}')
            if not np.all(np.isfinite(du)):
                raise SolverException('E301', 'Staged model has a singular mechanism')
            delta_free = np.zeros(len(kept)); delta_free[solve_mask] = du
            correction += T @ delta_free
        self.U_full = initial + correction
        self.Reactions = K @ self.U_full - reference_force - self.P
        check = np.asarray(T.T @ self.Reactions).ravel()[free]
        if np.linalg.norm(check) > 1e-7 * max(1.0, np.linalg.norm(self.P)):
            raise SolverException('E301', 'Staged equilibrium residual exceeds tolerance')
        return self.U_full, self.Reactions

    def solve(self):
        """
        Executes the linear algebra solution: K_ff * U_f = P_f
        """
        print("Solver: Applying Boundary Conditions...")
        
        if getattr(self.dm, 'has_rotated_nodes', False):
            is_free = self.dm.node_free_mask_joint()
        else:
            is_free = np.ones(self.dm.total_dofs, dtype=bool)
            for node in self.dm.nodes:
                start_idx = node['idx'] * 6
                restraints = node['restraints']
                for i in range(6):
                    if restraints[i] or not self.dm.active_dofs[i]:
                        is_free[start_idx + i] = False

        U_imp, has_imposed = self._build_imposed_displacements(is_free)

        if self.T is not None:
            return self._solve_with_diaphragm_elimination(is_free, U_imp, has_imposed)

        if has_imposed:
            print("Solver: Converting Ground Displacements to Equivalent Loads...")
            P_eff = self.P - self.K.dot(U_imp)
        else:
            P_eff = self.P

        K_csc = self.K.tocsc()
        K_ff = K_csc[is_free, :][:, is_free]
        P_f = P_eff[is_free]                                

        if K_ff.shape[0] == 0:
            print("Warning: Structure is fully constrained (0 free DOFs).")
            self.num_free_dofs = 0
            self.K_ff_nnz = 0
            self.U_full[~is_free] = U_imp[~is_free]                                    
            self.Reactions = self.K.dot(self.U_full) - self.P
            return self.U_full, self.Reactions

        print(f"Solver: Solving system with {K_ff.shape[0]} equations...")
        self.num_free_dofs = K_ff.shape[0]
        self.K_ff_nnz      = K_ff.nnz
        try:
            U_f = spsolve(K_ff, P_f)
        except (RuntimeError, ValueError) as e:
            raise SolverException("E301", f"Math Error during spsolve: {str(e)}")

        self.U_full[is_free] = U_f
                                                                                  
        self.U_full[~is_free] = U_imp[~is_free] 

        print("Solver: Computing Reactions...")
                                                                                    
        self.Reactions = self.K.dot(self.U_full) - self.P

        return self.U_full, self.Reactions

    def _solve_with_diaphragm_elimination(self, is_free_full, U_imp, has_imposed):
        """
        Reduces K, P into the diaphragm-eliminated space via T, applies
        boundary conditions there, solves, then expands U back to full size.
        """
        total = self.dm.total_dofs
        eliminated_set = set(range(total)) - set(self.kept_dofs)

        bad = sorted(d for d in eliminated_set if not is_free_full[d])
        if bad:
            raise SolverException(
                "E205",
                f"Restraint found on diaphragm-slaved DOF index(es) {bad}. "
                f"Restrain the diaphragm MASTER node instead."
            )

        K_csr = self.K.tocsr()
        K_red = (self.T.T @ K_csr @ self.T).tocsc()
        
        P_red = self.T.T @ self.P

        U_imp_red = U_imp[self.kept_dofs]
        if has_imposed:
            print("Solver: Converting Ground Displacements for Rigid Diaphragms...")
            P_red_eff = P_red - K_red.dot(U_imp_red)
        else:
            P_red_eff = P_red

        is_free_red = is_free_full[self.kept_dofs]

        K_ff = K_red[is_free_red, :][:, is_free_red]
        P_f = P_red_eff[is_free_red]                                

        self.num_free_dofs = K_ff.shape[0]

        if self.num_free_dofs == 0:
            print("Warning: Structure is fully constrained (0 free DOFs).")
            U_red = np.zeros(K_red.shape[0])
            U_red[~is_free_red] = U_imp_red[~is_free_red]
            self.U_full = self.T @ U_red
            self.Reactions = self.K.dot(self.U_full) - self.P
            return self.U_full, self.Reactions

        print(f"Solver: Solving REDUCED system with {K_ff.shape[0]} equations "
              f"({len(eliminated_set)} diaphragm slave DOFs eliminated exactly)...")
        self.num_free_dofs = K_ff.shape[0]
        self.K_ff_nnz = K_ff.nnz
        try:
            U_f = spsolve(K_ff, P_f)
        except (RuntimeError, ValueError) as e:
            raise SolverException("E301", f"Math Error during spsolve: {str(e)}")

        U_red = np.zeros(K_red.shape[0])
        U_red[is_free_red] = U_f
        
        U_red[~is_free_red] = U_imp_red[~is_free_red]

        self.U_full = self.T @ U_red

        print("Solver: Computing Reactions...")
        self.Reactions = self.K.dot(self.U_full) - self.P              

        return self.U_full, self.Reactions

    def get_results_dict(self):
        """Packages results into a dictionary for the Writer."""
        results = {
            "displacements": {},
            "reactions": {},
            "base_reaction": {                     
                "Fx": 0.0, "Fy": 0.0, "Fz": 0.0,
                "Mx": 0.0, "My": 0.0, "Mz": 0.0
            }
        }
        
        sum_fx, sum_fy, sum_fz = 0.0, 0.0, 0.0
        sum_mx, sum_my, sum_mz = 0.0, 0.0, 0.0
        
        for node in self.dm.nodes:
            n_id = node['id']
            idx = node['idx'] * 6
            coords = node['coords']            
            
            disp = self.U_full[idx : idx+6]
            reac = self.Reactions[idx : idx+6]
            output_reac = format_nodal_reaction_global(node, disp, reac)
            
            results["displacements"][n_id] = disp.tolist()
            results["reactions"][n_id] = output_reac.tolist()
            
            fx, fy, fz, mx, my, mz = output_reac
            
            sum_fx += fx
            sum_fy += fy
            sum_fz += fz
            
            x, y, z = coords
            
            sum_mx += mx + (y * fz - z * fy)
            sum_my += my + (z * fx - x * fz)
            sum_mz += mz + (x * fy - y * fx)

        results["base_reaction"] = {
            "Fx": sum_fx, "Fy": sum_fy, "Fz": sum_fz,
            "Mx": sum_mx, "My": sum_my, "Mz": sum_mz
        }

        results["restrained_nodes"] = [
            str(n['id']) for n in self.dm.nodes if any(n['restraints']) or n.get('spring_matrix') is not None
        ]

        if getattr(self.dm, 'shells', None):
            from core.shell_postprocess import recover_shell_forces_from_u_full
            results["shell_forces"] = recover_shell_forces_from_u_full(self.dm.shells, self.U_full)

        return results
