"""Time-history function generators and unified piecewise-linear curve evaluation.

Supports file-backed accelerograms ("FromFile") alongside general dynamic loading
curves ("UserPoints", "RampHold", "Pulse", "Sine") with strictly increasing
timestamps suitable for both native direct integration and OpenSees Path series.
"""

from __future__ import annotations

import csv
import math
import numpy as np

from core.time_history_window import sample_interval, trim_window


SYNTHETIC_TYPES = ("RampHold", "Pulse", "Sine", "UserPoints")


def _finite(value, label, *, nonnegative=False, positive=False):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a finite number.")
    if not math.isfinite(v):
        raise ValueError(f"{label} must be a finite number.")
    if positive and v <= 0.0:
        raise ValueError(f"{label} must be positive.")
    if nonnegative and v < 0.0:
        raise ValueError(f"{label} must be nonnegative.")
    return v


def read_values_from_file(file_path, header_skip=0, col=0):
    values = []
    if not file_path:
        return values
    try:
        with open(file_path, "r", encoding="utf-8-sig") as f:
            sample = f.read(2048)
            f.seek(0)
            if "\t" in sample:
                reader = csv.reader(f, delimiter="\t")
            elif "," in sample:
                reader = csv.reader(f, delimiter=",")
            else:
                reader = (line.split() for line in f)
            for row_i, row in enumerate(reader):
                if row_i < header_skip or not row or len(row) <= col:
                    continue
                try:
                    values.append(float(row[col]))
                except ValueError:
                    continue
    except OSError:
        return []
    return values


def strictly_increasing_times(times, values, dt_hint=0.01):
    """Ensure strictly increasing timestamps so step jumps work in Path / interp."""
    t = np.asarray(times, dtype=float).reshape(-1).copy()
    v = np.asarray(values, dtype=float).reshape(-1).copy()
    if len(t) != len(v) or len(t) < 2:
        raise ValueError("Time history function requires at least two (time, value) points.")
    if not np.isfinite(t).all() or not np.isfinite(v).all():
        raise ValueError("Time history function points must be finite.")
    if t[0] < -1e-12:
        raise ValueError("Time history timestamps must be nonnegative.")
    if t[0] < 0.0:
        t[0] = 0.0

    # Collapse runs of >2 identical timestamps (keeping first and last value)
    # and gently nudge exact step pairs forward while preserving ordering.
    eps = max(1e-9, min(1e-6, 1e-6 * float(dt_hint or 0.01)))
    for i in range(1, len(t)):
        if t[i] < t[i - 1] - 1e-12:
            raise ValueError("Time history timestamps must be nondecreasing.")
        if t[i] <= t[i - 1]:
            # Look ahead so we don't overtake the next distinct timestamp.
            next_t = None
            for j in range(i + 1, len(t)):
                if t[j] > t[i - 1]:
                    next_t = t[j]
                    break
            step = eps
            if next_t is not None:
                step = min(step, 0.25 * (next_t - t[i - 1]))
            candidate = t[i - 1] + step
            if candidate <= t[i - 1]:
                candidate = float(np.nextafter(t[i - 1], np.inf))
            t[i] = candidate
    return t, v


def sample_curve_uniform(times, values, dt, *, max_samples=20000):
    """Uniformly sample a piecewise-linear curve for preview/legacy consumers."""
    t, v = strictly_increasing_times(times, values, dt_hint=dt)
    dt_val = sample_interval(dt)
    t_end = float(t[-1])
    if t_end <= 0.0:
        return np.array([0.0, dt_val]), np.array([v[0], v[-1]]), dt_val
    n = max(2, int(math.ceil(t_end / dt_val - 1e-12)) + 1)
    if n > max_samples:
        dt_val = t_end / (max_samples - 1)
        n = max_samples
    grid = np.linspace(0.0, t_end, n)
    sampled = np.interp(grid, t, v)
    return grid, sampled, dt_val


def generate_function_samples(func_data: dict, *, file_reader=None):
    """Return (times, values, nominal_dt) for any supported th_functions dict."""
    if not isinstance(func_data, dict):
        raise ValueError("Time history function must be a dictionary.")

    ftype = func_data.get("type") or ("UserPoints" if func_data.get("points") or func_data.get("times") else "FromFile")

    if ftype == "UserPoints":
        dt = sample_interval(func_data.get("dt", 0.01))
        pts = func_data.get("points")
        if pts is not None and len(pts) > 0:
            arr = np.asarray(pts, dtype=float)
            if arr.ndim != 2 or arr.shape[1] != 2:
                raise ValueError("UserPoints 'points' must be an N x 2 list of [time, value] pairs.")
            t, v = strictly_increasing_times(arr[:, 0], arr[:, 1], dt_hint=dt)
        else:
            t, v = strictly_increasing_times(func_data.get("times", []), func_data.get("values", []), dt_hint=dt)
        return t, v, dt

    if ftype == "RampHold":
        dt = sample_interval(func_data.get("dt", 0.005))
        t_start = _finite(func_data.get("t_start", 0.0), "Start time", nonnegative=True)
        t_rise = _finite(func_data.get("t_rise", 0.5), "Rise time", nonnegative=True)
        t_hold = _finite(func_data.get("t_hold", 1.0), "Hold time", nonnegative=True)
        t_fall = _finite(func_data.get("t_fall", 0.0), "Release / fall time", nonnegative=True)
        t_tail = _finite(func_data.get("t_tail", 0.0), "Zero tail time", nonnegative=True)
        amp = _finite(func_data.get("amplitude", 1.0), "Amplitude")
        if t_rise + t_hold + t_fall + t_tail <= 0.0:
            raise ValueError("Ramp / Hold / Release function must have a positive total duration.")

        pts_t, pts_v = [], []
        if t_start > 0.0:
            pts_t.extend([0.0, t_start])
            pts_v.extend([0.0, 0.0])
            if t_rise > 0.0:
                pts_t.append(t_start + t_rise)
                pts_v.append(amp)
            else:
                pts_t.append(t_start)
                pts_v.append(amp)
        else:
            if t_rise > 0.0:
                pts_t.extend([0.0, t_rise])
                pts_v.extend([0.0, amp])
            else:
                pts_t.append(0.0)
                pts_v.append(amp)

        t1 = t_start + t_rise
        t2 = t1 + t_hold
        if t_hold > 0.0:
            pts_t.append(t2)
            pts_v.append(amp)

        t3 = t2 + t_fall
        if t_fall > 0.0:
            pts_t.append(t3)
            pts_v.append(0.0)
        elif t_tail > 0.0 or t_hold > 0.0 or t_rise > 0.0:
            # Instantaneous release at t2 (let go)
            pts_t.append(t2)
            pts_v.append(0.0)

        if t_tail > 0.0:
            pts_t.append(t3 + t_tail)
            pts_v.append(0.0)
        elif len(pts_t) < 2:
            pts_t.append(max(dt, t3))
            pts_v.append(pts_v[-1])

        t, v = strictly_increasing_times(pts_t, pts_v, dt_hint=dt)
        return t, v, dt

    if ftype == "Pulse":
        dt = sample_interval(func_data.get("dt", 0.005))
        shape = str(func_data.get("pulse_shape", "Rectangular"))
        if shape not in ("Rectangular", "Triangular", "Half-Sine"):
            raise ValueError(f"Unsupported pulse shape: {shape}")
        t_start = _finite(func_data.get("t_start", 0.0), "Start time", nonnegative=True)
        td = _finite(func_data.get("pulse_duration", 0.5), "Pulse duration", positive=True)
        amp = _finite(func_data.get("amplitude", 1.0), "Amplitude")
        t_tail = _finite(func_data.get("t_tail", 0.0), "Zero tail time", nonnegative=True)

        pts_t, pts_v = [], []
        if t_start > 0.0:
            pts_t.extend([0.0, t_start])
            pts_v.extend([0.0, 0.0])

        if shape == "Rectangular":
            pts_t.extend([t_start, t_start + td, t_start + td])
            pts_v.extend([amp, amp, 0.0])
        elif shape == "Triangular":
            if t_start == 0.0:
                pts_t.append(0.0)
                pts_v.append(0.0)
            pts_t.extend([t_start + 0.5 * td, t_start + td])
            pts_v.extend([amp, 0.0])
        else:  # Half-Sine
            n_seg = max(40, int(math.ceil(td / min(dt, td / 40.0))))
            n_seg = min(n_seg, 4000)
            local_t = np.linspace(0.0, td, n_seg + 1)
            local_v = amp * np.sin(np.pi * local_t / td)
            local_v[0] = 0.0
            local_v[-1] = 0.0
            start_idx = 1 if (t_start > 0.0) else 0
            pts_t.extend((t_start + local_t[start_idx:]).tolist())
            pts_v.extend(local_v[start_idx:].tolist())

        if t_tail > 0.0:
            pts_t.append(t_start + td + t_tail)
            pts_v.append(0.0)

        t, v = strictly_increasing_times(pts_t, pts_v, dt_hint=dt)
        return t, v, dt

    if ftype == "Sine":
        dt = sample_interval(func_data.get("dt", 0.005))
        wave = str(func_data.get("wave", "Sine"))
        if wave not in ("Sine", "Cosine"):
            raise ValueError(f"Unsupported harmonic wave: {wave}")
        t_start = _finite(func_data.get("t_start", 0.0), "Start time", nonnegative=True)
        freq = _finite(func_data.get("frequency_hz", 1.0), "Frequency (Hz)", positive=True)
        cycles = _finite(func_data.get("cycles", 5.0), "Cycles", positive=True)
        amp = _finite(func_data.get("amplitude", 1.0), "Amplitude")
        phase_deg = _finite(func_data.get("phase_deg", 0.0), "Phase (deg)")
        t_tail = _finite(func_data.get("t_tail", 0.0), "Zero tail time", nonnegative=True)

        tw = cycles / freq
        step = min(dt, 1.0 / (freq * 32.0))
        n_seg = max(32, int(math.ceil(tw / step)))
        n_seg = min(n_seg, 20000)
        local_t = np.linspace(0.0, tw, n_seg + 1)
        phase = math.radians(phase_deg) + (0.5 * math.pi if wave == "Cosine" else 0.0)
        local_v = amp * np.sin(2.0 * math.pi * freq * local_t + phase)

        pts_t, pts_v = [], []
        if t_start > 0.0:
            pts_t.extend([0.0, t_start])
            pts_v.extend([0.0, 0.0])
        pts_t.extend((t_start + local_t).tolist())
        pts_v.extend(local_v.tolist())
        if t_tail > 0.0:
            pts_t.extend([t_start + tw, t_start + tw + t_tail])
            pts_v.extend([0.0, 0.0])

        t, v = strictly_increasing_times(pts_t, pts_v, dt_hint=dt)
        return t, v, dt

    # Default: "FromFile" (or cached equal-dt samples)
    dt = sample_interval(func_data.get("dt", 0.01))
    values = func_data.get("values")
    if values is None or len(values) == 0:
        col = int(func_data.get("accel_col", 0))
        if func_data.get("time_col_mode") and col == 0:
            col = 1
        reader = file_reader or read_values_from_file
        values = reader(func_data.get("file_path", ""), int(func_data.get("header_skip", 0)), col)
        selection, _, _ = trim_window(
            len(values), dt, func_data.get("trim_start_s"), func_data.get("trim_end_s")
        )
        values = values[selection]
    v = np.asarray(values, dtype=float).reshape(-1)
    if len(v) < 2 or not np.isfinite(v).all():
        raise ValueError("Expected at least two finite function samples.")
    t = np.arange(len(v), dtype=float) * dt
    return t, v, dt


def resolve_th_curve(func_data: dict, *, file_reader=None):
    """Resolve a th_functions entry into (times, values, nominal_dt)."""
    return generate_function_samples(func_data, file_reader=file_reader)


def evaluate_curve_with_cutoff(times, values, dt, duration=0.0, arrival_time=0.0, scale=1.0):
    """Shift by arrival_time, clip at duration (>0), scale, and drop to 0 after end.

    Returns (t_path, v_path, effective_end) ready for OpenSees Path and np.interp.
    """
    arr = _finite(arrival_time, "Arrival time", nonnegative=True)
    sc = _finite(scale, "Scale factor")
    t, v = strictly_increasing_times(times, values, dt_hint=dt)
    t = t + arr
    v = v * sc

    if arr > 0.0:
        eps = max(1e-9, min(1e-6, 1e-6 * float(dt or 0.01)))
        lead_t = max(0.0, arr - eps)
        if lead_t > 0.0:
            t = np.r_[0.0, lead_t, t]
            v = np.r_[0.0, 0.0, v]
        else:
            t = np.r_[0.0, t]
            v = np.r_[0.0, v]
        t, v = strictly_increasing_times(t, v, dt_hint=dt)

    effective_end = float(t[-1])
    if duration and duration > 0.0 and duration < effective_end:
        if duration <= t[0]:
            val_at_dur = float(np.interp(duration, t, v, left=0.0, right=0.0))
            t = np.array([0.0, duration], dtype=float)
            v = np.array([0.0, val_at_dur], dtype=float)
        else:
            clipped = t < duration
            v_end = float(np.interp(duration, t, v))
            t = np.r_[t[clipped], duration]
            v = np.r_[v[clipped], v_end]
        effective_end = float(duration)

    # Preserve final sample, then drop immediately to 0.0 for free-vibration tails.
    t_drop = float(np.nextafter(t[-1], np.inf))
    t_after = float(t[-1] + max(float(dt or 0.01), 1e-6))
    t_out = np.r_[t, t_drop, t_after]
    v_out = np.r_[v, 0.0, 0.0]
    return t_out, v_out, effective_end


def make_synthetic_function_dict(name, ftype, params):
    """Build a complete storable th_functions dict with uniform preview samples."""
    data = {"type": ftype, "name": str(name).strip(), **dict(params)}
    t, v, dt = generate_function_samples(data)
    _, sampled, sample_dt = sample_curve_uniform(t, v, dt)
    data["dt"] = float(dt)
    data["values"] = sampled.tolist()
    if ftype == "UserPoints":
        data["points"] = [[float(ti), float(vi)] for ti, vi in zip(t, v)]
        data["times"] = [float(ti) for ti in t]
    elif "points" in data:
        del data["points"]
    return data
