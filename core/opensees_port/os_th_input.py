"""Ground acceleration, native lumped masses and damping for direct integration."""
import json
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import openseespy.opensees as ops

from core.model import normalize_th_loads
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
        self.dt = sample_interval(record.get("dt", .01))
        values = record.get("values")
        if values is None or len(values) == 0:
            from core.solver.LTHA.ltha_engine import _read_values_from_file
            col = int(record.get("accel_col", 0))
            if record.get("time_col_mode") and col == 0:
                col = 1
            values = _read_values_from_file(record.get("file_path", ""), int(record.get("header_skip", 0)), col)
            selection, _, _ = trim_window(len(values), self.dt,
                                          record.get("trim_start_s"), record.get("trim_end_s"))
            values = values[selection]
        a = np.asarray(values, dtype=float) * scale
        if a.ndim != 1 or len(a) < 2 or not np.isfinite(a).all():
            raise ValueError(f"{direction}: expected at least two finite acceleration samples.")
        times = np.arange(len(a)) * self.dt
        self.end = times[-1]
        if 0 < duration < self.end:
            clipped = times < duration
            a = np.r_[a[clipped], np.interp(duration, times, a)]
            times = np.r_[times[clipped], duration]
        # Preserve the final sample; Path otherwise returns zero at its last timestamp.
        # Drop to zero immediately after the record (including a user-truncated record).
        self.times = np.r_[times, np.nextafter(times[-1], np.inf), times[-1] + self.dt]
        self.values = np.r_[a, 0., 0.]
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


def excitation(data, case):
    rows = normalize_th_loads(case.get("th_loads") or [])
    if not rows:
        raise ValueError("Define at least one ground acceleration function.")
    funcs = data.get("th_functions", [])
    if not isinstance(funcs, dict):
        funcs = {f["name"]: f for f in funcs}
    dt, duration, tail = [float(case.get(k) or 0.) for k in ("th_dt", "th_duration", "th_free_vib_tail")]
    if any(not math.isfinite(x) or x < 0 for x in (dt, duration, tail)):
        raise ValueError("Time step, duration and free vibration tail must be finite and nonnegative.")
    motions = []
    for direction, name, scale in rows:
        if name not in funcs:
            raise ValueError(f"Unknown time history function: {name}")
        motions.append(Motion(direction, funcs[name], scale, duration))
    return motions, dt or min(m.dt for m in motions), (duration or max(m.end for m in motions)) + tail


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
        np.count_nonzero(m * np.logical_not(node.get("restraints", [False] * 6)) * conv.active_dofs)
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
        free_mass = sum(np.count_nonzero(m * np.logical_not(node.get("restraints", [False]*6))
                                         * conv.active_dofs) for nid, m in masses.items() for node in [conv.nodes[nid]])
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
    if a:
        ops.region(region_base_tag, "-nodeOnly", *(n for n,m in masses.items() if np.any(m)), "-rayleigh", a, 0., 0., 0.)
    if b and frames:
        ops.region(region_base_tag + 1, "-eleOnly", *frames, "-rayleigh", 0., 0., b if choice=="Initial" else 0.,
                   b if choice=="Committed" else 0.)
    meta.update(alpha_M=a, beta_K=b, stiffness=choice, stiffness_elements=frames)
    return meta, None

