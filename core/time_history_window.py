"""Select samples on a uniformly spaced ground-motion record's original time axis."""

import math


def sample_interval(value):
    try:
        dt = float(value)
    except (ValueError, TypeError):
        dt = 0.
    if not math.isfinite(dt) or dt <= 0:
        raise ValueError("Time step must be a positive, finite number.")
    return dt


def _seconds(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0.
    try:
        seconds = float(value)
    except (ValueError, TypeError):
        seconds = math.nan
    if not math.isfinite(seconds):
        raise ValueError("Start and end times must be finite numbers.")
    return seconds


def first_sample_at_or_after(start_s, dt):
    # Include decimal grid points such as 0.07 s at dt=0.01 s despite roundoff.
    position = max(0., _seconds(start_s)) / dt
    if not math.isfinite(position):
        raise ValueError("Start time exceeds the available record.")
    return math.ceil(math.nextafter(position, -math.inf))


def trim_window(count, dt, start_s, end_s, *, first_sample=0, trimmed_end=False):
    """Return a slice and the optional bounds to save. Both end samples are included.

    A cache may begin at an original sample other than zero or end before the
    source record. Its saved bounds must never promise samples it doesn't have.
    """
    start = max(0., _seconds(start_s)) or None
    end = _seconds(end_s) or None
    if end is not None and end <= (start or 0.):
        raise ValueError("End time must be greater than start time.")
    if not count:
        return slice(0, 0), start, end

    last_sample = first_sample + count - 1
    if not math.isfinite(last_sample * dt):
        raise ValueError("Time step is too large for this record.")
    first = first_sample_at_or_after(start, dt)
    if first < first_sample:
        first, start = first_sample, first_sample * dt
    # Cap the ratio before rounding, including very large out-of-range times.
    last = last_sample + 1 if end is None else math.floor(
        math.nextafter(min(end / dt, last_sample + 1), math.inf))
    if last > last_sample:
        last, end = last_sample, last_sample * dt if trimmed_end else None
    if first > last:
        raise ValueError("No acceleration samples fall within this time window.")
    if first == 0 and last == last_sample and not trimmed_end:
        start = end = None
    return slice(first - first_sample, last - first_sample + 1), start, end
