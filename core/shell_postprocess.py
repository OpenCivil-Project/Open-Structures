"""
Shared Shell Force Recovery, Stress Computation, & Visual Contour Post-Processing.

Pure NumPy module (no Qt/OpenGL dependencies) shared across:
  - Native solvers (Linear Static, Nonlinear Static, Time History, RSA)
  - OpenSees port (Static, Nonlinear Static, Time History)
  - Load Combinations & Directional RSA Combination
  - DisplayShellForcesDialog, AnalysisResultsDialog, & MCanvas3D (static + live LTHA)
"""
from __future__ import annotations

import math
import os
import sys
import numpy as np

SKIP_MODELING_TYPES = ("Tributary Area", "Code Based (TS 500)")

SHELL_RESULTANT_KEYS = ("F11", "F22", "F12", "M11", "M22", "M12", "V13", "V23")
SHELL_FORCE_COMPONENTS = (
    "F11", "F22", "F12", "Fmax", "Fmin",
    "M11", "M22", "M12", "Mmax", "Mmin",
    "V13", "V23", "Vmax",
)
SHELL_STRESS_COMPONENTS = ("S11", "S22", "S12", "Smax", "Smin", "SVM")
SHELL_FACES = ("Top", "Bottom", "Middle")
NONNEGATIVE_COMPONENTS = frozenset({"Vmax", "SVM"})

_SQRT3 = math.sqrt(3.0)
_EXT_A = 0.5 * (1.0 + _SQRT3)
_EXT_B = 0.5 * (1.0 - _SQRT3)

# Exact 4x4 bilinear extrapolation from 2x2 Gauss points
# [(-1/sqrt(3),-1/sqrt(3)), (+,-), (+,+), (-,+)] to quad corners
# [0:(-1,-1), 1:(+1,-1), 2:(+1,+1), 3:(-1,+1)].
E_GP_TO_CORNER = np.array([
    [_EXT_A * _EXT_A, _EXT_A * _EXT_B, _EXT_B * _EXT_B, _EXT_B * _EXT_A],
    [_EXT_A * _EXT_B, _EXT_A * _EXT_A, _EXT_B * _EXT_A, _EXT_B * _EXT_B],
    [_EXT_B * _EXT_B, _EXT_B * _EXT_A, _EXT_A * _EXT_A, _EXT_A * _EXT_B],
    [_EXT_B * _EXT_A, _EXT_B * _EXT_B, _EXT_A * _EXT_B, _EXT_A * _EXT_A],
], dtype=np.float64)

_SUBQUAD_CACHE = {}


def _import_shell_element_module():
    ls_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "solver", "linear_static")
    if ls_dir not in sys.path:
        sys.path.insert(0, ls_dir)
    import shell_element as se
    return se


def is_tributary_area_section(sec) -> bool:
    """True when an area section (dict or object) is a non-FEM load-distribution slab."""
    if sec is None:
        return False
    if isinstance(sec, dict):
        mtype = sec.get("modeling_type", "True FEM (Shell)")
    else:
        mtype = getattr(sec, "modeling_type", "True FEM (Shell)")
    return str(mtype) in SKIP_MODELING_TYPES


def extract_section_thickness_props(sec) -> tuple[float, float, bool, bool]:
    """Return (tm, tb, has_membrane, has_bending) in SI meters from a section object or raw dict."""
    if sec is None:
        return 0.2, 0.2, True, True
    if isinstance(sec, dict):
        stype = str(sec.get("shell_type", "Shell - Thin")).lower()
        tm = float(sec.get("membrane_thickness", sec.get("tm", sec.get("thickness", 0.0))) or 0.0)
        tb = float(sec.get("bending_thickness", sec.get("tb", sec.get("thickness", 0.0))) or 0.0)
    else:
        stype = str(getattr(sec, "shell_type", "Shell - Thin")).lower()
        tm = float(getattr(sec, "membrane_thickness", getattr(sec, "thickness", 0.0)) or 0.0)
        tb = float(getattr(sec, "bending_thickness", getattr(sec, "thickness", 0.0)) or 0.0)
    if tm <= 0.0 and tb > 0.0:
        tm = tb
    if tb <= 0.0 and tm > 0.0:
        tb = tm
    if tm <= 0.0 and tb <= 0.0:
        tm = tb = 0.2
    has_membrane = ("membrane" in stype) or ("shell" in stype)
    has_bending = ("plate" in stype) or ("shell" in stype)
    if not has_membrane and not has_bending:
        has_membrane = has_bending = True
    return tm, tb, has_membrane, has_bending


def build_shells_from_raw(raw_data: dict, strict: bool = False):
    """Build ShellElement instances from a raw .mf dictionary, skipping non-FEM slabs."""
    se = _import_shell_element_module()
    a_elems = raw_data.get("area_elements") or []
    if not a_elems:
        return []
    sec_raw = {s["name"]: s for s in raw_data.get("area_sections", []) if isinstance(s, dict) and s.get("name")}
    mat_raw = {m["name"]: m for m in raw_data.get("materials", []) if isinstance(m, dict) and m.get("name")}
    nodes_by_id = {}
    node_idx_by_id = {}
    for idx, n in enumerate(raw_data.get("nodes", [])):
        nid = n["id"]
        nodes_by_id[nid] = np.asarray(n["coords"], dtype=float)
        node_idx_by_id[nid] = idx

    shells = []
    for ae in a_elems:
        s = sec_raw.get(ae.get("sec_name"))
        if s is None:
            if strict:
                raise ValueError(f"[E103] Area {ae.get('id')} references missing area section '{ae.get('sec_name')}'.")
            continue
        if is_tributary_area_section(s):
            continue
        if s.get("type") in se._UNSUPPORTED:
            if strict:
                raise ValueError(f"[E208] Area {ae.get('id')}: section '{s['name']}' is a {s['type']}.")
            continue
        stype = s.get("shell_type", "Shell - Thin")
        if "layered" in stype.lower():
            if strict:
                raise ValueError(f"[E208] Area {ae.get('id')}: section '{s['name']}' is Layered/Nonlinear.")
            continue
        nids = ae.get("node_ids") or []
        if len(nids) != 4:
            if strict:
                raise ValueError(f"[E207] Area {ae.get('id')}: only 4-node quads are supported.")
            continue
        m = mat_raw.get(s.get("material"))
        if m is None:
            if strict:
                raise ValueError(f"[E103] Area section '{s['name']}' references missing material '{s.get('material')}'.")
            continue
        tm = float(s.get("membrane_thickness", 0.0) or 0.0)
        tb = float(s.get("bending_thickness", 0.0) or 0.0)
        if tm <= 0.0 and tb <= 0.0:
            if strict:
                raise ValueError(f"[E207] Area section '{s['name']}' has zero thickness.")
            continue
        if any(nid not in nodes_by_id for nid in nids):
            if strict:
                raise ValueError(f"[E207] Area {ae.get('id')} references unknown node.")
            continue
        sec = {
            "name": s["name"],
            "shell_type": stype,
            "tm": tm if tm > 0.0 else tb,
            "tb": tb if tb > 0.0 else tm,
            "angle": float(s.get("material_angle", 0.0) or 0.0) + float(ae.get("local_axis_angle", 0.0) or 0.0),
            "mods": s.get("stiffness_modifiers") or {},
            "thin_formulation": s.get("thin_formulation"),
        }
        P = np.array([nodes_by_id[nid] for nid in nids], dtype=float)
        idxs = [node_idx_by_id[nid] for nid in nids]
        try:
            sh = se.ShellElement(
                ae["id"], idxs, P, m["E"], m["nu"], m["rho"], sec,
                offset=ae.get("insertion_offset", 0.0),
                _defer_build=True,
                exact_inactive_dofs=bool(raw_data.get("_staged_exact")),
                reverse_local_3=bool(ae.get("reverse_local_3", False)),
            )
            sh.node_ids = list(nids)
            sh.sec_name = s["name"]
            shells.append(sh)
        except Exception:
            if strict:
                raise
    if shells:
        se._build_all(shells)
    return shells


def build_shells_from_model(model) -> dict:
    """Build {aeid: ShellElement} from an in-memory StructuralModel for UI post-processing."""
    se = _import_shell_element_module()
    area_elements = getattr(model, "area_elements", None) or {}
    if not area_elements:
        return {}
    shells_list = []
    for aeid, ae in area_elements.items():
        sec = getattr(ae, "section", None)
        if sec is None or is_tributary_area_section(sec):
            continue
        cls_name = sec.__class__.__name__
        if cls_name in se._UNSUPPORTED:
            continue
        stype = str(getattr(sec, "shell_type", "Shell - Thin"))
        if "layered" in stype.lower():
            continue
        nodes = getattr(ae, "nodes", None) or []
        if len(nodes) != 4:
            continue
        mat = getattr(sec, "material", None)
        if mat is None:
            continue
        tm, tb, _, _ = extract_section_thickness_props(sec)
        mods = getattr(sec, "stiffness_modifiers", None) or {}
        sec_dict = {
            "name": getattr(sec, "name", str(aeid)),
            "shell_type": stype,
            "tm": tm,
            "tb": tb,
            "angle": float(getattr(sec, "material_angle", 0.0) or 0.0) + float(getattr(ae, "local_axis_angle", 0.0) or 0.0),
            "mods": mods,
            "thin_formulation": getattr(sec, "thin_formulation", None),
        }
        P = np.array([[n.x, n.y, n.z] for n in nodes], dtype=float)
        nids = [n.id for n in nodes]
        try:
            sh = se.ShellElement(
                aeid, [0, 1, 2, 3], P,
                float(getattr(mat, "E", 30e9)),
                float(getattr(mat, "nu", 0.2)),
                float(getattr(mat, "density", getattr(mat, "rho", 0.0))),
                sec_dict,
                offset=float(getattr(ae, "insertion_offset", 0.0) or 0.0),
                _defer_build=True,
                reverse_local_3=bool(getattr(ae, "reverse_local_3", False)),
            )
            sh.node_ids = nids
            sh.sec_name = sec_dict["name"]
            shells_list.append(sh)
        except Exception:
            continue
    if shells_list:
        try:
            se._build_all(shells_list)
        except Exception:
            for sh in shells_list:
                if not hasattr(sh, "k_local"):
                    try:
                        sh._build()
                    except Exception:
                        pass
    return {sh.id: sh for sh in shells_list if hasattr(sh, "gp")}


def build_shells_from_any(model_or_dict) -> list:
    """Build list[ShellElement] from either a StructuralModel, model.__dict__, or raw .mf dict."""
    if model_or_dict is None:
        return []
    if isinstance(model_or_dict, dict):
        a_elems = model_or_dict.get("area_elements")
        if not a_elems:
            return []
        if isinstance(a_elems, list):
            return build_shells_from_raw(model_or_dict, strict=False)
        if isinstance(a_elems, dict):
            from types import SimpleNamespace
            return list(build_shells_from_model(SimpleNamespace(**model_or_dict)).values())
        return []
    return list(build_shells_from_model(model_or_dict).values())


def shell_recovery_matrix(sh) -> tuple[np.ndarray, np.ndarray]:
    """
    Build exact linear recovery matrix R (4, 8, 24) and Gauss coordinates xyz (4, 3)
    for one ShellElement matching sh.recover(u_global24) to machine precision.
    Component order along axis 1: (F11, F22, F12, M11, M22, M12, V13, V23).
    """
    se = _import_shell_element_module()
    T_eff = (sh.Tecc @ sh.T) if sh.Tecc is not None else sh.T
    R_loc = np.zeros((4, 8, 24), dtype=np.float64)
    xyz = np.zeros((4, 3), dtype=np.float64)

    G = sh.E / (2.0 * (1.0 + sh.nu))
    Dm, Db, Ds = sh._Dm(), sh._Db(), sh._Ds(G)
    ip_idx = np.array([6 * i + k for i in range(4) for k in (0, 1)], dtype=int)
    J0, det0 = sh._jac(0.0, 0.0)
    J0i = np.linalg.inv(J0)

    use_dkq = sh.has_bending and sh._use_dkq()
    side = sh._dkq_side_rows() if use_dkq else None
    ty = None if use_dkq else sh._tying_rows()

    for g_idx, (r, s, J, det) in enumerate(sh.gp):
        if sh.has_membrane:
            dNx = np.linalg.solve(J, se._dN(r, s))
            B = np.zeros((3, 8), dtype=np.float64)
            B[0, 0::2] = dNx[0]
            B[1, 1::2] = dNx[1]
            B[2, 0::2] = dNx[1]
            B[2, 1::2] = dNx[0]
            g1 = J0i @ np.array([-2.0 * r, 0.0])
            g2 = J0i @ np.array([0.0, -2.0 * s])
            Gm = np.array([
                [g1[0], g2[0], 0.0, 0.0],
                [0.0, 0.0, g1[1], g2[1]],
                [g1[1], g2[1], g1[0], g2[0]],
            ], dtype=np.float64) * (det0 / det)
            B_eff = B + (Gm @ sh._alpha_map if sh._alpha_map is not None else 0.0)
            Dm_Beff = Dm @ B_eff
            for row_i in range(3):
                R_loc[g_idx, row_i, ip_idx] = Dm_Beff[row_i]
        if use_dkq:
            B_b = sh._dkq_B(r, s, side)
            R_loc[g_idx, 3:6, :] = Db @ B_b
            h = 1e-4
            dB_dr = (sh._dkq_B(r + h, s, side) - sh._dkq_B(r - h, s, side)) / (2.0 * h)
            dB_ds = (sh._dkq_B(r, s + h, side) - sh._dkq_B(r, s - h, side)) / (2.0 * h)
            dM_dr = Db @ dB_dr
            dM_ds = Db @ dB_ds
            Ji = np.linalg.inv(J)
            dM_dx = Ji[0, 0] * dM_dr + Ji[0, 1] * dM_ds
            dM_dy = Ji[1, 0] * dM_dr + Ji[1, 1] * dM_ds
            R_loc[g_idx, 6, :] = dM_dx[0] + dM_dy[2]
            R_loc[g_idx, 7, :] = dM_dx[2] + dM_dy[1]
        elif sh.has_bending:
            R_loc[g_idx, 3:6, :] = Db @ sh._Bb(r, s, J)
            R_loc[g_idx, 6:8, :] = Ds @ sh._Bs(r, s, J, ty)
        coords_int = getattr(sh, "_coords_int", sh.coords)
        xyz[g_idx] = se._N(r, s) @ coords_int + sh.d_global

    R_glob = R_loc @ T_eff
    if getattr(sh, "reverse_local_3", False):
        perm_n = list(se._REV3_NODE_PERM)
        perm_d = se._REV3_DOF_PERM
        R_glob = R_glob[perm_n, :, :][:, :, perm_d]
        xyz = xyz[perm_n]
    return R_glob, xyz


def build_batch_recovery_operator(shells):
    """
    Precompute vectorized recovery operator for a list of ShellElement objects.
    Returns (shell_ids, shell_node_ids, R_batch (E, 4, 8, 24), gp_xyz (E, 4, 3)).
    """
    E = len(shells)
    shell_ids = []
    shell_node_ids = []
    R_batch = np.zeros((E, 4, 8, 24), dtype=np.float64)
    gp_xyz = np.zeros((E, 4, 3), dtype=np.float64)
    for idx, sh in enumerate(shells):
        shell_ids.append(sh.id)
        nids = getattr(sh, "node_ids", None)
        shell_node_ids.append(tuple(nids) if nids is not None else tuple(sh.node_indices))
        R_i, xyz_i = shell_recovery_matrix(sh)
        R_batch[idx] = R_i
        gp_xyz[idx] = xyz_i
    return shell_ids, shell_node_ids, R_batch, gp_xyz


def format_gp_array_to_shell_forces_dict(shell_ids, gp_vals: np.ndarray, gp_xyz: np.ndarray) -> dict:
    """Serialize (E, 4, 8) Gauss resultants and (E, 4, 3) coords into result JSON dict."""
    out = {}
    for e_idx, sid in enumerate(shell_ids):
        pts = []
        for g_idx in range(4):
            row = gp_vals[e_idx, g_idx]
            rec = {"xyz": [float(v) for v in gp_xyz[e_idx, g_idx]]}
            for k_idx, key in enumerate(SHELL_RESULTANT_KEYS):
                rec[key] = float(row[k_idx])
            pts.append(rec)
        out[str(sid)] = pts
    return out


def recover_shell_forces_from_u_full(shells, u_full: np.ndarray, node_id_to_idx: dict = None) -> dict:
    """Recover {str(sh.id): [4 Gauss dicts]} from global solver displacement vector U_full."""
    if not shells:
        return {}
    u_full = np.asarray(u_full, dtype=float)
    out = {}
    for sh in shells:
        u24 = np.zeros(24, dtype=float)
        if node_id_to_idx is not None and getattr(sh, "node_ids", None) is not None:
            indices = [node_id_to_idx[nid] for nid in sh.node_ids]
        else:
            indices = sh.node_indices
        for k, nidx in enumerate(indices):
            u24[6 * k : 6 * k + 6] = u_full[6 * nidx : 6 * nidx + 6]
        out[str(sh.id)] = sh.recover(u24)
    return out


def recover_shell_forces_from_disp_map(shells, disp_lookup) -> dict:
    """Recover {str(sh.id): [4 Gauss dicts]} given disp_lookup(nid) -> 6-DOF sequence."""
    if not shells:
        return {}
    out = {}
    for sh in shells:
        u24 = np.zeros(24, dtype=float)
        nids = getattr(sh, "node_ids", None)
        if nids is None:
            nids = sh.node_indices
        for k, nid in enumerate(nids):
            vec = disp_lookup(nid)
            if vec is not None:
                u24[6 * k : 6 * k + 6] = vec[:6]
        out[str(sh.id)] = sh.recover(u24)
    return out


def combine_shell_forces_linear(acc: dict, sf_case: dict, factor: float) -> dict:
    """Linearly accumulate scaled shell_forces from one case into acc, preserving 'xyz'."""
    if not sf_case:
        return acc
    for aid, gp_list in sf_case.items():
        if not isinstance(gp_list, list):
            continue
        if aid not in acc:
            acc[aid] = [
                {
                    "xyz": list(gp.get("xyz", [0.0, 0.0, 0.0])),
                    **{k: float(gp.get(k, 0.0)) * factor for k in SHELL_RESULTANT_KEYS},
                }
                for gp in gp_list
            ]
        else:
            dest = acc[aid]
            for g_idx, gp in enumerate(gp_list):
                if g_idx >= len(dest):
                    break
                d_gp = dest[g_idx]
                for k in SHELL_RESULTANT_KEYS:
                    d_gp[k] = float(d_gp.get(k, 0.0)) + float(gp.get(k, 0.0)) * factor
    return acc


def combine_shell_forces_envelope(max_acc: dict, min_acc: dict, sf_case: dict, factor: float):
    """Update (max_acc, min_acc) envelopes from one scaled case, preserving 'xyz'."""
    if not sf_case:
        return max_acc, min_acc
    for aid, gp_list in sf_case.items():
        if not isinstance(gp_list, list):
            continue
        if aid not in max_acc:
            max_acc[aid] = [
                {
                    "xyz": list(gp.get("xyz", [0.0, 0.0, 0.0])),
                    **{k: float(gp.get(k, 0.0)) * factor for k in SHELL_RESULTANT_KEYS},
                }
                for gp in gp_list
            ]
            min_acc[aid] = [
                {
                    "xyz": list(gp.get("xyz", [0.0, 0.0, 0.0])),
                    **{k: float(gp.get(k, 0.0)) * factor for k in SHELL_RESULTANT_KEYS},
                }
                for gp in gp_list
            ]
        else:
            d_max = max_acc[aid]
            d_min = min_acc[aid]
            for g_idx, gp in enumerate(gp_list):
                if g_idx >= len(d_max):
                    break
                for k in SHELL_RESULTANT_KEYS:
                    v = float(gp.get(k, 0.0)) * factor
                    if v > d_max[g_idx].get(k, -math.inf):
                        d_max[g_idx][k] = v
                    if v < d_min[g_idx].get(k, math.inf):
                        d_min[g_idx][k] = v
    return max_acc, min_acc


def build_abs_shell_forces_envelope(max_sf: dict, min_sf: dict) -> dict:
    """Combine max and min shell_forces dicts into unsigned abs-max envelope."""
    out = {}
    keys = set(max_sf.keys()) | set(min_sf.keys())
    for aid in keys:
        g_max = max_sf.get(aid) or []
        g_min = min_sf.get(aid) or []
        n_gp = max(len(g_max), len(g_min))
        pts = []
        for g_idx in range(n_gp):
            d_hi = g_max[g_idx] if g_idx < len(g_max) else {}
            d_lo = g_min[g_idx] if g_idx < len(g_min) else {}
            rec = {"xyz": list(d_hi.get("xyz", d_lo.get("xyz", [0.0, 0.0, 0.0])))}
            for k in SHELL_RESULTANT_KEYS:
                rec[k] = max(abs(float(d_hi.get(k, 0.0))), abs(float(d_lo.get(k, 0.0))))
            pts.append(rec)
        out[aid] = pts
    return out


def combine_shell_forces_directional(dir_sf_list: list, method: str = "SRSS") -> dict:
    """Combine directional RSA shell_forces dicts using SRSS or ABS, preserving 'xyz'."""
    valid = [sf for sf in dir_sf_list if isinstance(sf, dict) and sf]
    if not valid:
        return {}
    out = {}
    all_aids = list(valid[0].keys())
    for sf in valid[1:]:
        for aid in sf:
            if aid not in all_aids:
                all_aids.append(aid)
    use_abs = str(method).upper() == "ABS"
    for aid in all_aids:
        ref = next((sf[aid] for sf in valid if aid in sf and sf[aid]), None)
        if not ref:
            continue
        n_gp = len(ref)
        pts = []
        for g_idx in range(n_gp):
            rec = {"xyz": list(ref[g_idx].get("xyz", [0.0, 0.0, 0.0]))}
            for k in SHELL_RESULTANT_KEYS:
                vals = [
                    float(sf[aid][g_idx].get(k, 0.0))
                    for sf in valid
                    if aid in sf and g_idx < len(sf[aid])
                ]
                if use_abs:
                    rec[k] = float(sum(abs(v) for v in vals))
                else:
                    rec[k] = float(math.sqrt(sum(v * v for v in vals)))
            pts.append(rec)
        out[aid] = pts
    return out


def negate_shell_forces(sf: dict) -> dict:
    """Return negated copy of shell_forces (for RSA min envelope), preserving 'xyz'."""
    if not sf:
        return {}
    out = {}
    for aid, gp_list in sf.items():
        if not isinstance(gp_list, list):
            continue
        out[aid] = [
            {
                "xyz": list(gp.get("xyz", [0.0, 0.0, 0.0])),
                **{k: -float(gp.get(k, 0.0)) for k in SHELL_RESULTANT_KEYS},
            }
            for gp in gp_list
        ]
    return out


def shell_component_unit_info(component: str, units=None) -> tuple[float, str]:
    """Return (si_to_display_scale, unit_label) for a shell resultant or stress component."""
    if units is None:
        from core.units import unit_registry
        units = unit_registry
    comp = str(component)
    if comp in ("F11", "F22", "F12", "Fmax", "Fmin", "V13", "V23", "Vmax"):
        return float(units.force_scale / units.length_scale), units.distributed_load_unit
    if comp in ("M11", "M22", "M12", "Mmax", "Mmin"):
        u_f = units.force_unit_name
        u_l = units.length_unit_name
        return float(units.force_scale), f"{u_f}\u00b7{u_l}/{u_l}"
    if comp in SHELL_STRESS_COMPONENTS:
        return float(units.force_scale / (units.length_scale ** 2)), units.pressure_unit
    return 1.0, ""


def shell_component_display_label(component: str, face: str = "Top") -> str:
    """Human-readable label for legends and tooltips."""
    comp = str(component)
    if comp in SHELL_STRESS_COMPONENTS:
        name = "SVM (Von Mises)" if comp == "SVM" else comp
        return f"{name} ({face})"
    return comp


def _face_sign(face: str) -> float:
    f = str(face or "Top").strip().lower()
    if f.startswith("bot"):
        return -1.0
    if f.startswith("mid"):
        return 0.0
    return 1.0


def evaluate_gp_record_stresses(
    rec: dict,
    *,
    face: str = "Top",
    tm: float = 0.2,
    tb: float = 0.2,
    has_membrane: bool = True,
    has_bending: bool = True,
) -> dict:
    """Compute SI Cauchy stresses (Pa) from one Gauss-point resultant dict."""
    sign = _face_sign(face)
    inv_tm = (1.0 / tm) if (has_membrane and tm > 1e-12) else 0.0
    inv_zb = (6.0 / (tb * tb)) if (has_bending and tb > 1e-12) else 0.0

    f11 = float(rec.get("F11", 0.0))
    f22 = float(rec.get("F22", 0.0))
    f12 = float(rec.get("F12", 0.0))
    m11 = float(rec.get("M11", 0.0))
    m22 = float(rec.get("M22", 0.0))
    m12 = float(rec.get("M12", 0.0))

    s11 = f11 * inv_tm + sign * m11 * inv_zb
    s22 = f22 * inv_tm + sign * m22 * inv_zb
    s12 = f12 * inv_tm + sign * m12 * inv_zb

    s_avg = 0.5 * (s11 + s22)
    s_rad = math.hypot(0.5 * (s11 - s22), s12)
    svm_sq = s11 * s11 - s11 * s22 + s22 * s22 + 3.0 * s12 * s12
    return {
        "S11": s11,
        "S22": s22,
        "S12": s12,
        "Smax": s_avg + s_rad,
        "Smin": s_avg - s_rad,
        "SVM": math.sqrt(max(0.0, svm_sq)),
    }


def evaluate_gp_record_component(
    rec: dict,
    component: str,
    *,
    face: str = "Top",
    tm: float = 0.2,
    tb: float = 0.2,
    has_membrane: bool = True,
    has_bending: bool = True,
) -> float:
    """Compute one SI scalar resultant or stress component from a Gauss-point dict."""
    comp = str(component)
    if comp in SHELL_RESULTANT_KEYS:
        return float(rec.get(comp, 0.0))
    if comp in ("Fmax", "Fmin"):
        f11 = float(rec.get("F11", 0.0))
        f22 = float(rec.get("F22", 0.0))
        f12 = float(rec.get("F12", 0.0))
        avg = 0.5 * (f11 + f22)
        rad = math.hypot(0.5 * (f11 - f22), f12)
        return avg + rad if comp == "Fmax" else avg - rad
    if comp in ("Mmax", "Mmin"):
        m11 = float(rec.get("M11", 0.0))
        m22 = float(rec.get("M22", 0.0))
        m12 = float(rec.get("M12", 0.0))
        avg = 0.5 * (m11 + m22)
        rad = math.hypot(0.5 * (m11 - m22), m12)
        return avg + rad if comp == "Mmax" else avg - rad
    if comp == "Vmax":
        return math.hypot(float(rec.get("V13", 0.0)), float(rec.get("V23", 0.0)))
    if comp in SHELL_STRESS_COMPONENTS:
        st = evaluate_gp_record_stresses(
            rec, face=face, tm=tm, tb=tb, has_membrane=has_membrane, has_bending=has_bending
        )
        return float(st[comp])
    return 0.0


def evaluate_gp_component_array(
    gp_vals: np.ndarray,
    component: str,
    *,
    face: str = "Top",
    inv_tm: np.ndarray = None,
    inv_zb: np.ndarray = None,
) -> np.ndarray:
    """
    Vectorized SI component evaluation on gp_vals of shape (..., 4, 8).
    Order along last axis: [F11, F22, F12, M11, M22, M12, V13, V23].
    inv_tm and inv_zb have shape (E, 1) (or broadcastable to gp_vals[..., 0]).
    Returns array of shape (..., 4).
    """
    comp = str(component)
    if comp in SHELL_RESULTANT_KEYS:
        idx = SHELL_RESULTANT_KEYS.index(comp)
        return gp_vals[..., idx]
    if comp in ("Fmax", "Fmin"):
        f11, f22, f12 = gp_vals[..., 0], gp_vals[..., 1], gp_vals[..., 2]
        avg = 0.5 * (f11 + f22)
        rad = np.hypot(0.5 * (f11 - f22), f12)
        return (avg + rad) if comp == "Fmax" else (avg - rad)
    if comp in ("Mmax", "Mmin"):
        m11, m22, m12 = gp_vals[..., 3], gp_vals[..., 4], gp_vals[..., 5]
        avg = 0.5 * (m11 + m22)
        rad = np.hypot(0.5 * (m11 - m22), m12)
        return (avg + rad) if comp == "Mmax" else (avg - rad)
    if comp == "Vmax":
        return np.hypot(gp_vals[..., 6], gp_vals[..., 7])
    if comp in SHELL_STRESS_COMPONENTS:
        sign = _face_sign(face)
        itm = inv_tm if inv_tm is not None else 5.0
        izb = inv_zb if inv_zb is not None else 150.0
        s11 = gp_vals[..., 0] * itm + sign * gp_vals[..., 3] * izb
        s22 = gp_vals[..., 1] * itm + sign * gp_vals[..., 4] * izb
        s12 = gp_vals[..., 2] * itm + sign * gp_vals[..., 5] * izb
        if comp == "S11":
            return s11
        if comp == "S22":
            return s22
        if comp == "S12":
            return s12
        if comp in ("Smax", "Smin"):
            avg = 0.5 * (s11 + s22)
            rad = np.hypot(0.5 * (s11 - s22), s12)
            return (avg + rad) if comp == "Smax" else (avg - rad)
        if comp == "SVM":
            svm_sq = s11 * s11 - s11 * s22 + s22 * s22 + 3.0 * (s12 * s12)
            return np.sqrt(np.maximum(0.0, svm_sq))
    return np.zeros(gp_vals.shape[:-1], dtype=gp_vals.dtype)


def extrapolate_gp_to_corners(gp_scalars: np.ndarray, component: str = "") -> np.ndarray:
    """
    Extrapolate (..., 4) Gauss-point scalars to (..., 4) element corners using E_GP_TO_CORNER.
    Clamps intrinsically non-negative components (SVM, Vmax) to >= 0.
    """
    corners = gp_scalars @ E_GP_TO_CORNER.T
    if str(component) in NONNEGATIVE_COMPONENTS:
        corners = np.maximum(0.0, corners)
    return corners


def build_joint_averaging_map(area_descriptors: list, normal_tol: float = 0.95):
    """
    Build smart joint-averaging equivalence classes for a sequence of 4-node quads.
    Each item in area_descriptors is a dict with:
      - 'node_ids': length-4 sequence of node IDs
      - 'sec_name': section name string
      - 'e1': unit local-1 vector (3,)
      - 'e3': unit local-3 normal vector (3,)

    Two corners at the same node_id are averaged iff they share the same sec_name
    and compatible local axes (dot(e3_a, e3_b) > normal_tol and dot(e1_a, e1_b) > normal_tol).

    Returns (group_ids_flat (E*4,), group_counts (n_groups,), n_groups).
    """
    E = len(area_descriptors)
    group_ids = np.empty(E * 4, dtype=np.int32)
    # Keyed by (node_id, sec_name) -> list of (group_id, ref_e1, ref_e3)
    buckets = {}
    next_gid = 0
    for e_idx, desc in enumerate(area_descriptors):
        sec_name = str(desc["sec_name"])
        e1 = np.asarray(desc["e1"], dtype=np.float64)
        e3 = np.asarray(desc["e3"], dtype=np.float64)
        nids = desc["node_ids"]
        for c_idx in range(4):
            key = (nids[c_idx], sec_name)
            clusters = buckets.setdefault(key, [])
            matched_gid = -1
            for gid, ref_e1, ref_e3 in clusters:
                if float(np.dot(e3, ref_e3)) > normal_tol and float(np.dot(e1, ref_e1)) > normal_tol:
                    matched_gid = gid
                    break
            if matched_gid < 0:
                matched_gid = next_gid
                next_gid += 1
                clusters.append((matched_gid, e1, e3))
            group_ids[e_idx * 4 + c_idx] = matched_gid

    counts = np.bincount(group_ids, minlength=max(next_gid, 1)).astype(np.float64)
    counts[counts == 0.0] = 1.0
    return group_ids, counts, next_gid


def apply_joint_averaging(corner_vals_E4: np.ndarray, group_ids_flat: np.ndarray, group_counts: np.ndarray, n_groups: int) -> np.ndarray:
    """Apply precomputed joint averaging map to (E, 4) corner values in O(E)."""
    if corner_vals_E4.size == 0 or n_groups <= 0:
        return corner_vals_E4
    flat = np.asarray(corner_vals_E4, dtype=np.float64).ravel()
    sums = np.bincount(group_ids_flat, weights=flat, minlength=n_groups)
    means = sums / group_counts[:n_groups]
    return means[group_ids_flat].reshape(corner_vals_E4.shape)


def build_subquad_template(refinement: int = 1):
    """
    Build visual sub-quad bilinear interpolation template for a single quad.
    refinement k in {1, 2, 4} divides [-1, 1]^2 into k x k sub-quads.
    Each sub-quad is split into 4 triangles around its center so color interpolation
    is completely symmetric across both diagonals.

    Returns (W_verts (V, 4) float32, faces_local (4*k*k, 3) uint32).
    """
    k = int(refinement) if int(refinement) in (1, 2, 4) else 1
    if k in _SUBQUAD_CACHE:
        return _SUBQUAD_CACHE[k]

    coords_1d = np.linspace(-1.0, 1.0, k + 1, dtype=np.float64)
    grid_weights = []
    for j in range(k + 1):
        s = coords_1d[j]
        for i in range(k + 1):
            r = coords_1d[i]
            grid_weights.append([
                0.25 * (1.0 - r) * (1.0 - s),
                0.25 * (1.0 + r) * (1.0 - s),
                0.25 * (1.0 + r) * (1.0 + s),
                0.25 * (1.0 - r) * (1.0 + s),
            ])

    n_grid = (k + 1) * (k + 1)
    center_weights = []
    faces = []
    stride = k + 1
    for j in range(k):
        sc = 0.5 * (coords_1d[j] + coords_1d[j + 1])
        for i in range(k):
            rc = 0.5 * (coords_1d[i] + coords_1d[i + 1])
            c_idx = n_grid + len(center_weights)
            center_weights.append([
                0.25 * (1.0 - rc) * (1.0 - sc),
                0.25 * (1.0 + rc) * (1.0 - sc),
                0.25 * (1.0 + rc) * (1.0 + sc),
                0.25 * (1.0 - rc) * (1.0 + sc),
            ])
            v00 = j * stride + i
            v10 = j * stride + (i + 1)
            v11 = (j + 1) * stride + (i + 1)
            v01 = (j + 1) * stride + i
            faces.append([c_idx, v00, v10])
            faces.append([c_idx, v10, v11])
            faces.append([c_idx, v11, v01])
            faces.append([c_idx, v01, v00])

    W_verts = np.asarray(grid_weights + center_weights, dtype=np.float32)
    faces_local = np.asarray(faces, dtype=np.uint32)
    _SUBQUAD_CACHE[k] = (W_verts, faces_local)
    return W_verts, faces_local


def eval_bilinear_weights(r: float, s: float) -> np.ndarray:
    """Quad bilinear shape functions [N0, N1, N2, N3] at natural coords (r, s) in [-1, 1]^2."""
    return np.array([
        0.25 * (1.0 - r) * (1.0 - s),
        0.25 * (1.0 + r) * (1.0 - s),
        0.25 * (1.0 + r) * (1.0 + s),
        0.25 * (1.0 - r) * (1.0 + s),
    ], dtype=np.float64)


def inverse_bilinear_quad_2d(px: float, py: float, corner_screens) -> tuple[float, float]:
    """
    Invert 2D quad bilinear projection sum_k N_k(r, s) * corner_screens[k] = (px, py)
    via damped Newton iteration. Returns (r, s) clamped to [-1, 1]^2.
    """
    pts = np.asarray(corner_screens, dtype=np.float64)
    if pts.shape != (4, 2):
        return 0.0, 0.0
    r, s = 0.0, 0.0
    target = np.array([float(px), float(py)], dtype=np.float64)
    for _ in range(6):
        N = eval_bilinear_weights(r, s)
        f = N @ pts - target
        if float(f[0] * f[0] + f[1] * f[1]) < 1e-8:
            break
        dN_dr = 0.25 * np.array([-(1.0 - s), (1.0 - s), (1.0 + s), -(1.0 + s)], dtype=np.float64)
        dN_ds = 0.25 * np.array([-(1.0 - r), -(1.0 + r), (1.0 + r), (1.0 - r)], dtype=np.float64)
        J = np.column_stack((dN_dr @ pts, dN_ds @ pts))
        det = float(J[0, 0] * J[1, 1] - J[0, 1] * J[1, 0])
        if abs(det) < 1e-12:
            break
        dr = (J[1, 1] * f[0] - J[0, 1] * f[1]) / det
        ds = (-J[1, 0] * f[0] + J[0, 0] * f[1]) / det
        r = max(-1.0, min(1.0, r - dr))
        s = max(-1.0, min(1.0, s - ds))
    return r, s


def resolve_shell_forces_source(results_dict: dict, settings: dict = None) -> dict:
    """Pick the appropriate shell_forces dictionary from results_dict given envelope settings."""
    if not isinstance(results_dict, dict):
        return {}
    env = str((settings or {}).get("envelope", "default") or "default").lower()
    if env == "max" and results_dict.get("shell_forces_max"):
        return results_dict["shell_forces_max"]
    if env == "min" and results_dict.get("shell_forces_min"):
        return results_dict["shell_forces_min"]
    if env in ("abs", "abs_max", "abs max") and results_dict.get("shell_forces_abs"):
        return results_dict["shell_forces_abs"]
    return (
        results_dict.get("shell_forces")
        or results_dict.get("shell_forces_abs")
        or results_dict.get("shell_forces_max")
        or {}
    )


def compute_shell_contour_field(model, results_dict: dict, settings: dict, units=None) -> dict:
    """
    Compute complete post-processed shell contour field in display units.

    Returns dict:
      - 'corners_by_id': {aeid: np.ndarray(4,)} (display units)
      - 'gp_by_id': {aeid: np.ndarray(4,)} (display units)
      - 'c_min': float (display units)
      - 'c_max': float (display units)
      - 'unit': str
      - 'label': str
      - 'scale': float
      - 'averaging': bool
      - 'refinement': int
    """
    se = _import_shell_element_module()
    component = str(settings.get("component", "M11"))
    face = str(settings.get("face", "Top"))
    averaging = bool(settings.get("averaging", True))
    refinement = int(settings.get("refinement", 2))
    if refinement not in (1, 2, 4):
        refinement = 2
    auto_range = bool(settings.get("auto_range", True))

    scale, unit_label = shell_component_unit_info(component, units)
    disp_label = shell_component_display_label(component, face)
    sf_dict = resolve_shell_forces_source(results_dict, settings)

    area_elements = getattr(model, "area_elements", None) or {}
    valid_aids = []
    descriptors = []
    gp_scalars_list = []

    for aeid, ae in area_elements.items():
        sec = getattr(ae, "section", None)
        if is_tributary_area_section(sec):
            continue
        nodes = getattr(ae, "nodes", None) or []
        if len(nodes) != 4:
            continue
        gp_list = sf_dict.get(str(aeid))
        if gp_list is None:
            gp_list = sf_dict.get(aeid)
        if not gp_list or len(gp_list) < 4:
            continue

        tm, tb, has_m, has_b = extract_section_thickness_props(sec)
        vals_gp = np.array([
            evaluate_gp_record_component(
                gp_list[g], component, face=face,
                tm=tm, tb=tb, has_membrane=has_m, has_bending=has_b,
            ) * scale
            for g in range(4)
        ], dtype=np.float64)

        P = np.array([[n.x, n.y, n.z] for n in nodes], dtype=np.float64)
        angle = float(getattr(sec, "material_angle", 0.0) or 0.0)
        try:
            R_loc = se.local_axes(P, angle)
            e1, e3 = R_loc[0], R_loc[2]
        except Exception:
            e1 = np.array([1.0, 0.0, 0.0])
            e3 = np.array([0.0, 0.0, 1.0])

        valid_aids.append(aeid)
        gp_scalars_list.append(vals_gp)
        descriptors.append({
            "node_ids": [n.id for n in nodes],
            "sec_name": getattr(sec, "name", ""),
            "e1": e1,
            "e3": e3,
        })

    if not valid_aids:
        return {
            "corners_by_id": {},
            "gp_by_id": {},
            "c_min": 0.0,
            "c_max": 1.0,
            "unit": unit_label,
            "label": disp_label,
            "scale": scale,
            "averaging": averaging,
            "refinement": refinement,
        }

    gp_arr = np.vstack(gp_scalars_list)  # (E, 4)
    corner_arr = extrapolate_gp_to_corners(gp_arr, component=component)

    if averaging and len(valid_aids) > 1:
        gids, counts, n_groups = build_joint_averaging_map(descriptors)
        corner_arr = apply_joint_averaging(corner_arr, gids, counts, n_groups)
        if component in NONNEGATIVE_COMPONENTS:
            corner_arr = np.maximum(0.0, corner_arr)

    if auto_range:
        locked = settings.get("_locked_auto_range")
        if isinstance(locked, (list, tuple)) and len(locked) == 2:
            c_min, c_max = float(locked[0]), float(locked[1])
        else:
            c_min = float(np.min(corner_arr))
            c_max = float(np.max(corner_arr))
    else:
        c_min = float(settings.get("range_min", 0.0))
        c_max = float(settings.get("range_max", 1.0))

    if abs(c_max - c_min) < 1e-12:
        pad = max(abs(c_max) * 0.05, 1e-6)
        c_min -= pad
        c_max += pad

    corners_by_id = {aid: corner_arr[i] for i, aid in enumerate(valid_aids)}
    gp_by_id = {aid: gp_arr[i] for i, aid in enumerate(valid_aids)}
    return {
        "corners_by_id": corners_by_id,
        "gp_by_id": gp_by_id,
        "c_min": c_min,
        "c_max": c_max,
        "unit": unit_label,
        "label": disp_label,
        "scale": scale,
        "averaging": averaging,
        "refinement": refinement,
    }
