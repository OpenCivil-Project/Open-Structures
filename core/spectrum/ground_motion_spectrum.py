"""Elastic SDOF response spectrum calculation from ground-motion accelerograms.

Built on top of the piecewise-exact analytical SDOF integrator (`exact_analytical_sdof`)
and Newmark average-acceleration integrator (`newmark_elastic_sdof`) in
`core/solver/LTHA/newmark_sdof.py`.
"""

import csv
import math
import numpy as np
from scipy.signal import lfilter

from core.solver.LTHA.newmark_sdof import exact_analytical_sdof, newmark_elastic_sdof

G = 9.80665


def normalize_accel_ms2(accel, dt, input_unit="m/s2", scale=1.0):
    """Validate and convert ground acceleration samples to a 1D float array in m/s^2."""
    dt_f = float(dt)
    if not math.isfinite(dt_f) or dt_f <= 0.0:
        raise ValueError(f"Time step dt must be finite and positive (got {dt!r}).")
    scale_f = float(scale)
    if not math.isfinite(scale_f):
        raise ValueError(f"Scale factor must be finite (got {scale!r}).")

    arr = np.asarray(accel, dtype=float).reshape(-1)
    if arr.size < 2 or not np.all(np.isfinite(arr)):
        raise ValueError("Ground acceleration must contain at least 2 finite samples.")

    unit_key = str(input_unit or "m/s2").strip().lower()
    if unit_key in ("g", "gravity", "g (9.80665 m/s²)", "g (9.80665 m/s2)"):
        unit_factor = G
    elif unit_key in ("m/s2", "m/s²", "si", "m/s² (si)", "m/s2 (si)"):
        unit_factor = 1.0
    else:
        raise ValueError(f"Unsupported acceleration input unit: {input_unit!r}")

    return arr * (unit_factor * scale_f), dt_f


def read_ground_motion_file(
    file_path,
    header_skip=0,
    accel_col=0,
    time_col_mode=False,
    dt_fallback=0.005,
):
    """Parse 1-column or 2-column ground motion files (.inp, .txt, .dat, .csv).

    Supports comma-delimited, tab-delimited, and whitespace-delimited formats.
    When `time_col_mode` is True (or auto-detected from 2-column files when `accel_col == 0`
    and `time_col_mode=True`), reads timestamps from column 0 to infer `dt` and reads
    accelerations from column `accel_col` (defaulting to column 1 if `accel_col == 0`).

    Returns:
        (values_array, dt_seconds)
    """
    skip = max(0, int(header_skip))
    col_idx = max(0, int(accel_col))
    target_col = 1 if (time_col_mode and col_idx == 0) else col_idx

    times = []
    values = []

    with open(file_path, "r", encoding="utf-8", errors="replace") as stream:
        sample = stream.read(4096)
        stream.seek(0)
        if "\t" in sample:
            delimiter = "\t"
        elif "," in sample:
            delimiter = ","
        else:
            delimiter = None  # whitespace-delimited (.inp / .txt)

        if delimiter is not None:
            rows = csv.reader(stream, delimiter=delimiter)
        else:
            rows = (line.split() for line in stream)

        for row_i, row in enumerate(rows):
            if row_i < skip or not row:
                continue
            # Clean empty tokens from trailing delimiters
            tokens = [tok.strip() for tok in row if tok.strip() != ""]
            if len(tokens) <= target_col:
                continue
            try:
                val = float(tokens[target_col])
            except ValueError:
                continue
            if not math.isfinite(val):
                continue
            if time_col_mode and len(tokens) > 1:
                try:
                    t_val = float(tokens[0])
                except ValueError:
                    continue
                if not math.isfinite(t_val):
                    continue
                times.append(t_val)
            values.append(val)

    if len(values) < 2:
        raise ValueError(f"Could not read at least 2 numeric acceleration samples from '{file_path}'.")

    dt = float(dt_fallback)
    if time_col_mode and len(times) >= 2:
        diffs = np.diff(np.asarray(times, dtype=float))
        pos_diffs = diffs[diffs > 1e-12]
        if pos_diffs.size > 0:
            dt = float(np.median(pos_diffs))

    return np.asarray(values, dtype=float), dt


def _subdivide_piecewise_linear(accel_ms2, dt, n_sub):
    """Subdivide a piecewise-linear record by integer factor `n_sub` without altering the signal."""
    if n_sub <= 1:
        return accel_ms2, dt
    n = len(accel_ms2)
    t_old = np.arange(n, dtype=float)
    t_new = np.linspace(0.0, float(n - 1), (n - 1) * n_sub + 1)
    return np.interp(t_new, t_old, accel_ms2), dt / float(n_sub)


def _lfilter_piecewise_exact_sd(accel_ms2, dt, T, zeta):
    """Exact peak |u(t)| of an elastic SDOF under piecewise-linear ground acceleration.

    Mathematically identical to `exact_analytical_sdof` (Nigam & Jennings 1969), formulated as
    its exact 2nd-order LTI difference equation and executed in compiled C via `scipy.signal.lfilter`.
    """
    P = -np.asarray(accel_ms2, dtype=float).reshape(-1)
    n = P.size
    if n < 2:
        return 0.0

    w = 2.0 * math.pi / T
    wd = w * math.sqrt(1.0 - zeta * zeta)
    k = w * w
    E = math.exp(-zeta * w * dt)
    c = math.cos(wd * dt)
    s = math.sin(wd * dt)

    A11 = E * (c + (zeta * w / wd) * s)
    A12 = E * s / wd
    A21 = -E * (k / wd) * s
    A22 = E * (c - (zeta * w / wd) * s)

    g2 = 2.0 * zeta / (w * k * dt)
    inv_k = 1.0 / k
    inv_kdt = 1.0 / (k * dt)

    p0_u, p0_v = inv_k + g2, -inv_kdt
    p1_u, p1_v = -g2, inv_kdt

    B0_u = -(A11 * p0_u + A12 * p0_v) + g2
    B0_v = -(A21 * p0_u + A22 * p0_v) - inv_kdt
    B1_u = -(A11 * p1_u + A12 * p1_v) + (inv_k - g2)
    B1_v = -(A21 * p1_u + A22 * p1_v) + inv_kdt

    u1 = B0_u * P[0] + B1_u * P[1]
    if n == 2:
        return abs(u1)

    v1 = B0_v * P[0] + B1_v * P[1]
    u2 = A11 * u1 + A12 * v1 + B0_u * P[1] + B1_u * P[2]
    if n == 3:
        return max(abs(u1), abs(u2))

    a1 = -(A11 + A22)
    a2 = E * E
    AB1_u = A11 * B1_u + A12 * B1_v
    AB0_u = A11 * B0_u + A12 * B0_v

    b0 = B1_u
    b1 = B0_u + AB1_u + a1 * B1_u
    b2 = AB0_u + a1 * B0_u

    # Direct Form II transposed initial state so y[0] == u1 and y[1] == u2 exactly.
    z0 = u1 - b0 * P[1]
    z1 = u2 - b0 * P[2] - b1 * P[1] + a1 * u1

    u_pos, _ = lfilter([b0, b1, b2], [1.0, a1, a2], P[1:], zi=np.array([z0, z1]))
    return float(np.max(np.abs(u_pos)))


def evaluate_sdof_peak(accel_ms2, dt, T, zeta=0.05, method="exact"):
    """Evaluate exact elastic SDOF spectral peaks at a single natural period `T` (s).

    Pseudo-spectral quantities:
      - Sd(T) = max_t |u(t)| (m)
      - Sv(T) = omega * Sd(T) (m/s)
      - Sa(T) = omega^2 * Sd(T) / g (g), with rigid limit Sa(0) = PGA / g.
    """
    T_f = float(T)
    zeta_f = float(zeta)
    if not math.isfinite(T_f) or T_f < 0.0:
        raise ValueError(f"Period T must be finite and non-negative (got {T!r}).")
    if not math.isfinite(zeta_f) or zeta_f < 0.0 or zeta_f >= 1.0:
        raise ValueError(f"Damping ratio zeta must satisfy 0 <= zeta < 1 (got {zeta!r}).")

    accel_arr = np.asarray(accel_ms2, dtype=float).reshape(-1)
    pga_ms2 = float(np.max(np.abs(accel_arr)))

    if T_f <= 1e-9:
        return {
            "T": 0.0,
            "f": float("inf"),
            "omega": float("inf"),
            "Sd_m": 0.0,
            "Sv_ms": 0.0,
            "Sa_ms2": pga_ms2,
            "Sa_g": pga_ms2 / G,
        }

    # Linearly sub-step when dt > T / 12 so intra-step response peaks are never missed.
    if dt > T_f / 12.0:
        n_sub = min(16, int(math.ceil(12.0 * dt / max(T_f, 1e-4))))
        accel_work, dt_work = _subdivide_piecewise_linear(accel_arr, dt, n_sub)
    else:
        accel_work, dt_work = accel_arr, dt

    method_key = str(method or "exact").strip().lower()
    if method_key == "exact":
        sd = _lfilter_piecewise_exact_sd(accel_work, dt_work, T_f, zeta_f)
    elif method_key == "newmark":
        u, _v, _a = newmark_elastic_sdof(accel_work, dt_work, T_f, zeta_f)
        sd = float(np.max(np.abs(u)))
    else:
        raise ValueError(f"Unsupported SDOF integration method: {method!r}")

    omega = 2.0 * math.pi / T_f
    freq = 1.0 / T_f
    sv = omega * sd
    sa_ms2 = (omega ** 2) * sd
    return {
        "T": T_f,
        "f": freq,
        "omega": omega,
        "Sd_m": sd,
        "Sv_ms": sv,
        "Sa_ms2": sa_ms2,
        "Sa_g": sa_ms2 / G,
    }


def _vectorized_piecewise_exact_sd(accel_ms2, dt, periods_vec, zeta):
    """Fast C-accelerated piecewise-exact peak |u| across all requested periods."""
    T_arr = np.asarray(periods_vec, dtype=float)
    out = np.empty(T_arr.shape, dtype=float)
    for idx, T_val in enumerate(T_arr):
        out[idx] = _lfilter_piecewise_exact_sd(accel_ms2, dt, float(T_val), zeta)
    return out


def build_period_grid(T_min=0.01, T_max=4.0, dT=0.01, include_zero_period=True):
    """Construct a sorted, unique period grid (s), automatically prepending T = 0.0 s."""
    t_min = float(T_min)
    t_max = float(T_max)
    step = float(dT)
    if not (math.isfinite(t_min) and math.isfinite(t_max) and math.isfinite(step)):
        raise ValueError("Period range bounds and step must be finite numbers.")
    if t_min < 0.0:
        raise ValueError("T_min must be non-negative.")
    if t_max < t_min:
        raise ValueError("T_max must be greater than or equal to T_min.")
    if step <= 0.0:
        raise ValueError("Period step dT must be strictly positive.")

    n_steps = int(math.floor((t_max - t_min) / step + 1e-9))
    grid = t_min + np.arange(n_steps + 1, dtype=float) * step
    if grid.size == 0 or (t_max - grid[-1]) > 1e-7:
        grid = np.append(grid, t_max)
    else:
        grid[-1] = t_max

    if include_zero_period and (grid.size == 0 or grid[0] > 1e-12):
        grid = np.concatenate(([0.0], grid))

    return np.unique(np.round(grid, 9))


def compute_elastic_response_spectrum(
    accel,
    dt,
    T_min=0.01,
    T_max=4.0,
    dT=0.01,
    zeta=0.05,
    *,
    input_unit="m/s2",
    scale=1.0,
    include_zero_period=True,
    method="exact",
):
    """Compute elastic SDOF response spectra Sa(g), Sv(m/s), Sd(m) over [T_min, T_max].

    Automatically includes T = 0.0 s (Sa = PGA) when `include_zero_period=True`.
    """
    zeta_f = float(zeta)
    if not math.isfinite(zeta_f) or zeta_f < 0.0 or zeta_f >= 1.0:
        raise ValueError(f"Damping ratio zeta must satisfy 0 <= zeta < 1 (got {zeta!r}).")

    accel_ms2, dt_f = normalize_accel_ms2(accel, dt, input_unit=input_unit, scale=scale)
    periods = build_period_grid(T_min=T_min, T_max=T_max, dT=dT, include_zero_period=include_zero_period)
    pga_ms2 = float(np.max(np.abs(accel_ms2)))

    n_p = len(periods)
    sd_m = np.zeros(n_p, dtype=float)
    sv_ms = np.zeros(n_p, dtype=float)
    sa_ms2 = np.zeros(n_p, dtype=float)
    sa_g = np.zeros(n_p, dtype=float)

    method_key = str(method or "exact").strip().lower()
    if method_key not in ("exact", "newmark"):
        raise ValueError(f"Unsupported SDOF integration method: {method!r}")

    zero_mask = periods <= 1e-9
    if np.any(zero_mask):
        sa_ms2[zero_mask] = pga_ms2
        sa_g[zero_mask] = pga_ms2 / G

    pos_idx = np.where(~zero_mask)[0]
    if pos_idx.size > 0:
        if method_key == "exact":
            short_mask = dt_f > (periods[pos_idx] / 12.0)
            vec_idx = pos_idx[~short_mask]
            short_idx = pos_idx[short_mask]

            if vec_idx.size > 0:
                T_vec = periods[vec_idx]
                sd_vec = _vectorized_piecewise_exact_sd(accel_ms2, dt_f, T_vec, zeta_f)
                omega_vec = 2.0 * np.pi / T_vec
                sd_m[vec_idx] = sd_vec
                sv_ms[vec_idx] = omega_vec * sd_vec
                sa_ms2[vec_idx] = (omega_vec ** 2) * sd_vec
                sa_g[vec_idx] = sa_ms2[vec_idx] / G

            for idx in short_idx:
                res = evaluate_sdof_peak(accel_ms2, dt_f, float(periods[idx]), zeta_f, method="exact")
                sd_m[idx] = res["Sd_m"]
                sv_ms[idx] = res["Sv_ms"]
                sa_ms2[idx] = res["Sa_ms2"]
                sa_g[idx] = res["Sa_g"]
        else:
            for idx in pos_idx:
                res = evaluate_sdof_peak(accel_ms2, dt_f, float(periods[idx]), zeta_f, method="newmark")
                sd_m[idx] = res["Sd_m"]
                sv_ms[idx] = res["Sv_ms"]
                sa_ms2[idx] = res["Sa_ms2"]
                sa_g[idx] = res["Sa_g"]

    return {
        "periods": periods,
        "Sa_g": sa_g,
        "Sa_ms2": sa_ms2,
        "Sv_ms": sv_ms,
        "Sd_m": sd_m,
        "pga_g": pga_ms2 / G,
        "pga_ms2": pga_ms2,
        "zeta": zeta_f,
        "dt": dt_f,
        "method": method_key,
    }


def evaluate_modal_spectrum_lookup(
    accel,
    dt,
    modal_periods,
    zeta=0.05,
    *,
    input_unit="m/s2",
    scale=1.0,
    mode_labels=None,
    method="exact",
):
    """Evaluate exact spectral response at each requested modal/manual period T_i."""
    accel_ms2, dt_f = normalize_accel_ms2(accel, dt, input_unit=input_unit, scale=scale)
    rows = []
    for i, raw_t in enumerate(modal_periods):
        T_i = float(raw_t)
        peak = evaluate_sdof_peak(accel_ms2, dt_f, T_i, zeta=zeta, method=method)
        label = (
            str(mode_labels[i])
            if mode_labels is not None and i < len(mode_labels)
            else f"Mode {i + 1}"
        )
        rows.append({
            "mode": i + 1,
            "label": label,
            "T": peak["T"],
            "f": peak["f"],
            "omega": peak["omega"],
            "Sa_g": peak["Sa_g"],
            "Sa_ms2": peak["Sa_ms2"],
            "Sv_ms": peak["Sv_ms"],
            "Sd_m": peak["Sd_m"],
        })
    return rows


def write_spectrum_csv(out_path, spec_dict):
    """Export the full elastic response spectrum curve to CSV."""
    periods = spec_dict["periods"]
    sa_g = spec_dict["Sa_g"]
    sv_ms = spec_dict["Sv_ms"]
    sd_m = spec_dict["Sd_m"]
    with open(out_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["T_s", "Sa_g", "Sv_m_s", "Sd_m"])
        for t, sa, sv, sd in zip(periods, sa_g, sv_ms, sd_m):
            writer.writerow([f"{float(t):.6f}", f"{float(sa):.8g}", f"{float(sv):.8g}", f"{float(sd):.8g}"])


def write_modal_lookup_csv(out_path, lookup_rows):
    """Export the modal period spectrum lookup summary table to CSV."""
    with open(out_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Mode", "T_s", "f_Hz", "Sa_g", "Sv_m_s", "Sd_m"])
        for row in lookup_rows:
            writer.writerow([
                row["label"],
                f"{float(row['T']):.6f}",
                f"{float(row['f']):.6f}" if math.isfinite(float(row["f"])) else "inf",
                f"{float(row['Sa_g']):.8g}",
                f"{float(row['Sv_ms']):.8g}",
                f"{float(row['Sd_m']):.8g}",
            ])
