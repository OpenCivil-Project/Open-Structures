"""Ground acceleration, native lumped masses and damping for direct integration."""
import json
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import openseespy.opensees as ops

from core.model import (
    normalize_th_initial_conditions,
    normalize_th_loads,
    normalize_th_pattern_loads,
)
from core.time_history_functions import evaluate_curve_with_cutoff, resolve_th_curve
from core.time_history_window import sample_interval, trim_window


def geometric_elastic_beam(conv, tag, ni, nj, transf, E, A, Iz, Iy, G, J, Avy, Avz):
    # alphaY and alphaZ are shear-area ratios in OpenSees' 3D Elastic section.
    props = (E, A, Iz, Iy, G, J, Avy/A, Avz/A)
    if not hasattr(conv, "th_elastic_sections"):
        conv.th_elastic_sections, conv.th_geometric_elements = {}, set()
    if props not in conv.th_elastic_sections:
        section, integration = conv._next_mat_tag(), conv._next_mat_tag()
        ops.section("Elastic", section, *props)
        ops.beamIntegration("Lobatto", integration, section, 3)
        conv.th_elastic_sections[props] = integration
    ops.element("forceBeamColumn", tag, ni, nj, transf, conv.th_elastic_sections[props])
    conv.th_geometric_elements.add(tag)


class Motion:
    def __init__(self, direction, record, scale, duration):
        self.direction = direction
        self.dof = int(direction[1])
        times, values, self.dt = resolve_th_curve(record)
        t_path, v_path, self.end = evaluate_curve_with_cutoff(
            times, values, self.dt, duration=duration, arrival_time=0.0, scale=scale
        )
        self.times = t_path
        self.values = v_path
        self.velocity = np.r_[0., np.cumsum(np.diff(self.times) * (self.values[:-1] + self.values[1:]) / 2)]
        intervals = np.diff(self.times)
        self.displacement = np.r_[0., np.cumsum(intervals*self.velocity[:-1] +
                                      intervals**2*(2*self.values[:-1]+self.values[1:])/6)]

    def at(self, t):
        i = np.searchsorted(self.times, t, side="right") - 1
        if i >= len(self.times) - 1:
            return 0., self.velocity[-1]
        a = np.interp(t, self.times, self.values)
        return a, self.velocity[i] + (t - self.times[i]) * (self.values[i] + a) / 2

    def apply(self, tag):
        ops.timeSeries("Path", tag, "-time", *self.times, "-values", *self.values, "-useLast")
        ops.pattern("UniformExcitation", tag, self.dof, "-accel", tag)

    def ground_displacement(self, t):
        i = min(np.searchsorted(self.times, t, side="right") - 1, len(self.times)-1)
        h = t - self.times[i]
        a = np.interp(t, self.times, self.values)
        return self.displacement[i] + h*self.velocity[i] + h*h*(2*self.values[i]+a)/6


class PatternLoad:
    """Dynamic load pattern P * scale * f(t - arrival_time)."""

    def __init__(self, pattern_name, record, scale, arrival_time, duration):
        self.pattern_name = str(pattern_name)
        self.scale = float(scale)
        self.arrival_time = float(arrival_time)
        times, values, self.dt = resolve_th_curve(record)
        t_path, v_path, self.end = evaluate_curve_with_cutoff(
            times, values, self.dt, duration=duration, arrival_time=self.arrival_time, scale=1.0
        )
        self.times = t_path
        self.values = v_path

    def at(self, t):
        if t < self.times[0] or t > self.times[-1]:
            return 0.0
        return float(np.interp(t, self.times, self.values))

    def apply_to_domain(self, conv, ts_tag, pat_tag):
        ops.timeSeries("Path", ts_tag, "-time", *self.times, "-values", *self.values, "-useLast")
        ops.pattern("Plain", pat_tag, ts_tag)
        if self.pattern_name in conv.load_patterns:
            conv._apply_self_weight_loads(self.pattern_name, scale=self.scale)
            conv._apply_explicit_loads(self.pattern_name, self.scale)


def excitation_bundle(data, case):
    """Resolve ground motions, dynamic load patterns, initial conditions, dt and duration."""
    motion_rows = normalize_th_loads(case.get("th_loads") or [])
    pattern_rows = normalize_th_pattern_loads(case.get("th_pattern_loads") or [])
    init_conds = normalize_th_initial_conditions(case.get("th_initial_conditions") or [])
    cont = (case.get("nl_params") or {}).get("continue_from_case") or case.get("continue_from_case")
    lcs = {c["name"]: c for c in (data.get("load_cases") or [])}
    has_released_preload = bool(
        cont and cont in lcs and case.get("th_initial_load_mode", "Hold") == "Release"
    )
    if not motion_rows and not pattern_rows and not init_conds and not has_released_preload:
        raise ValueError(
            "Define at least one ground acceleration, dynamic load pattern, initial condition, "
            "or released static preload."
        )

    funcs = data.get("th_functions", [])
    if not isinstance(funcs, dict):
        funcs = {f["name"]: f for f in funcs}
    patterns_defined = {
        lp["name"] for lp in (data.get("load_patterns") or []) if isinstance(lp, dict) and lp.get("name")
    }

    dt, duration, tail = [float(case.get(k) or 0.) for k in ("th_dt", "th_duration", "th_free_vib_tail")]
    if any(not math.isfinite(x) or x < 0 for x in (dt, duration, tail)):
        raise ValueError("Time step, duration and free vibration tail must be finite and nonnegative.")

    motions = []
    for direction, name, scale in motion_rows:
        if name not in funcs:
            raise ValueError(f"Unknown time history function: {name}")
        motions.append(Motion(direction, funcs[name], scale, duration))

    pattern_loads = []
    for pat_name, func_name, scale, arrival in pattern_rows:
        if patterns_defined and pat_name not in patterns_defined:
            raise ValueError(f"Unknown load pattern: {pat_name}")
        if func_name not in funcs:
            raise ValueError(f"Unknown time history function: {func_name}")
        pattern_loads.append(PatternLoad(pat_name, funcs[func_name], scale, arrival, duration))

    active_curves = [*motions, *pattern_loads]
    resolved_dt = dt or (min(c.dt for c in active_curves) if active_curves else 0.005)
    base_dur = duration or (max(c.end for c in active_curves) if active_curves else 0.0)
    total_dur = base_dur + tail
    if total_dur <= 0.0:
        total_dur = 2.0
    return motions, pattern_loads, init_conds, resolved_dt, total_dur


def excitation(data, case):
    motions, pattern_loads, init_conds, dt, duration = excitation_bundle(data, case)
    if not motions and not pattern_loads and not init_conds:
        raise ValueError("Define at least one ground acceleration function.")
    return motions, dt, duration


def assemble_pattern_force_maps(data, case_name, pattern_names, output_dir):
    """Precompute unit global nodal+FEF force vectors and member FEF vectors per pattern."""
    unique = list(dict.fromkeys(pattern_names))
    if not unique:
        return {}, {}, {}
    from core.solver.modal.modal_engine import DataManager
    from core.solver.linear_static.assembler import GlobalAssembler

    with NamedTemporaryFile(mode="w", encoding="ascii", dir=Path(output_dir), suffix=".mf", delete=False) as f:
        try:
            json.dump(data, f, ensure_ascii=True)
            f.close()
            dm = DataManager(f.name)
            dm.process_all(case_name=case_name)
        finally:
            f.close()
            Path(f.name).unlink(missing_ok=True)

    coords = {node["id"]: np.asarray(node["coords"], dtype=float) for node in dm.nodes}
    total_maps, fef_maps, wrenches = {}, {}, {}
    for pat in unique:
        dm.load_case = {"name": case_name, "patterns": [(pat, 1.0)]}
        asm = GlobalAssembler(dm)
        p_nodal = dm.build_load_vector()
        asm.P = np.zeros(dm.total_dofs)
        asm._add_member_loads()
        p_fef = asm.P.copy()
        asm.P = np.zeros(dm.total_dofs)
        asm._add_shell_loads()
        p_shell = asm.P.copy()
        p_tot = p_nodal + p_fef + p_shell
        t_map, f_map = {}, {}
        wrench = np.zeros(6)
        for node in dm.nodes:
            nid = node["id"]
            if not isinstance(nid, int):
                continue
            s = node["idx"] * 6
            vec_tot = p_tot[s : s + 6]
            vec_fef = p_fef[s : s + 6]
            if np.any(vec_tot != 0.0):
                t_map[nid] = vec_tot.copy()
                wrench += vec_tot
                wrench[3:] += np.cross(coords[nid], vec_tot[:3])
            if np.any(vec_fef != 0.0):
                f_map[nid] = vec_fef.copy()
        total_maps[pat] = t_map
        fef_maps[pat] = f_map
        wrenches[pat] = wrench
    return total_maps, fef_maps, wrenches


def resolved_mass_source_name(data, case):
    sources = data.get("mass_sources") or []
    names = list(sources) if isinstance(sources, dict) else [s["name"] for s in sources]
    name = (case.get("mass_source") or "").strip()
    if not name or (name in ("Default", "MSSSRC1") and name not in names):
        name = next(iter(names), "Default")
    return name


def apply_masses(data, case, output):
    # modal_engine establishes the native solver's import paths. DataManager takes a project path,
    # and may modify its private raw loads while assembling pattern mass.
    from core.solver.modal.modal_engine import DataManager, GlobalMassAssembler
    with NamedTemporaryFile(mode="w", encoding="ascii", dir=Path(output).parent, suffix=".mf", delete=False) as f:
        try:
            json.dump(data, f, ensure_ascii=True)
            f.close()
            dm = DataManager(f.name)
            dm.process_all(case_name=case["name"])
        finally:
            f.close()
            Path(f.name).unlink(missing_ok=True)
    name = resolved_mass_source_name(data, case)
    diagonal = GlobalMassAssembler(dm).build_mass_matrix(name).diagonal().reshape(-1, 6)
    if not np.isfinite(diagonal).all() or np.any(diagonal < 0) or not np.any(diagonal):
        raise ValueError(f"Mass source '{name}' has no usable lumped mass.")
    masses = {nid: diagonal[idx] for nid, idx in dm.node_id_to_idx.items()}
    for nid, m in masses.items():
        ops.mass(nid, *m)
    return masses, name


def eigenvalues(n):
    # ARPACK needs fewer modes than inertial DOFs. FullGenLapack also handles a
    # one-mass oscillator and returns a sentinel for infinite (massless) modes.
    for method in ("-genBandArpack", "-fullGenLapack"):
        try:
            v = np.atleast_1d(ops.eigen(method, n))
            valid = v[np.isfinite(v) & (v > 0.) & (v < 1.e100)]
            if len(valid):
                return valid
        except ops.OpenSeesError:
            pass
    raise ValueError("No positive finite OpenSees eigenvalues for damping. Check mass and restraints.")


def estimate_undamaged_periods(conv, masses, n_modes=3):
    free_mass = sum(
        np.count_nonzero(
            m * np.logical_not(node.get("restraints", [False] * 6))
            * (conv._node_active_local_dofs(nid) if hasattr(conv, "_node_active_local_dofs") else conv.active_dofs)
        )
        for nid, m in masses.items()
        for node in [conv.nodes[nid]]
    )
    if n_modes < 1 or not free_mass:
        raise ValueError("Damping period estimation requires free inertial DOFs.")
    vals = eigenvalues(min(int(n_modes), int(free_mass)))
    return (2 * np.pi / np.sqrt(vals)).tolist()


def damping(conv, case, masses, linear, *, cached_periods=None, region_base_tag=1):
    mode = case.get("th_damping_mode", "Rayleigh")
    zeta = float(case.get("th_zeta", .05))
    if not math.isfinite(zeta) or zeta < 0:
        raise ValueError("Damping ratio must be finite and nonnegative.")
    modal = mode == "Modal"
    if mode not in ("Modal", "Rayleigh") or (modal and not linear):
        raise ValueError("Modal damping is available only for Linear Time History.")
    def period(key):
        value = case.get(key)
        return 0. if value in (None, "Auto", "") else float(value)
    t1, t2 = period("th_t1"), period("th_t2")
    override = case.get("th_rayleigh_override", False)
    vals = []
    periods_source = None
    if modal:
        n = int(case.get("num_modes", 12))
        free_mass = sum(
            np.count_nonzero(
                m * np.logical_not(node.get("restraints", [False] * 6))
                * (conv._node_active_local_dofs(nid) if hasattr(conv, "_node_active_local_dofs") else conv.active_dofs)
            )
            for nid, m in masses.items() for node in [conv.nodes[nid]]
        )
        if n < 1 or not free_mass:
            raise ValueError("Damping period estimation requires free inertial DOFs.")
        vals = eigenvalues(min(n, free_mass))
        periods = (2*np.pi / np.sqrt(vals)).tolist()
    elif not override and zeta and (not t1 or not t2):
        if cached_periods:
            periods = list(cached_periods)
            periods_source = "cached_undamaged"
        else:
            periods = estimate_undamaged_periods(conv, masses, n_modes=3)
    else:
        periods = []
    meta = dict(mode=mode, zeta=zeta, periods=periods)
    if periods_source is not None:
        meta["periods_source"] = periods_source
    if modal:
        ops.modalDamping(*([zeta] * len(vals)))
        # OpenSees applies modal damping at the equation level, outside element
        # reactions. Save mass-weighted shapes to measure damping work independently.
        shapes = np.array([[ops.nodeEigenvector(tag, i+1) for tag in masses] for i in range(len(vals))])
        mass = np.array(list(masses.values()))
        generalized_mass = np.sum(shapes**2 * mass, axis=(1, 2))
        return meta, (shapes*mass, 2*zeta*np.sqrt(vals)/generalized_mass)
    if override:
        a, b = float(case.get("th_alpha_m", 0.)), float(case.get("th_beta_k", 0.))
    elif not zeta:
        a = b = 0.
    else:
        w1 = 2*np.pi/(t1 or periods[0])
        w2 = 2*np.pi/(t2 or periods[-1])
        a, b = 2*zeta*w1*w2/(w1+w2), 2*zeta/(w1+w2)
    choice = case.get("th_rayleigh_stiffness") or ("Initial" if linear else "Committed")
    if choice not in ("Initial", "Committed") or not all(math.isfinite(v) and v >= 0 for v in (a,b,t1,t2)):
        raise ValueError("Invalid Rayleigh coefficients, periods or stiffness choice.")
    frames = [tag for chain in conv.split_info.values() for tag in chain["ele_tags"]]
    shells = list(getattr(conv, "shell_ele_tags", {}).values())
    stiffness_eles = frames + shells
    if a:
        ops.region(region_base_tag, "-nodeOnly", *(n for n,m in masses.items() if np.any(m)), "-rayleigh", a, 0., 0., 0.)
    if b and stiffness_eles:
        ops.region(region_base_tag + 1, "-eleOnly", *stiffness_eles, "-rayleigh", 0., 0., b if choice=="Initial" else 0.,
                   b if choice=="Committed" else 0.)
    meta.update(alpha_M=a, beta_K=b, stiffness=choice, stiffness_elements=stiffness_eles)
    return meta, None

