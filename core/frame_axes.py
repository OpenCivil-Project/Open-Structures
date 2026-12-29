"""Shared pure-NumPy helpers for Frame Local Axes (display 1-2-3 vs. internal vx/vy/vz).

OpenCivil's internal frame rotation matrix ``R`` (from ``get_rotation_matrix``,
``MCanvas3D._get_consistent_axes``, and ``OS_OP.element_local_axes``) has rows
``(vx, vy, vz)`` where for a horizontal ``+X`` beam ``vy = +Y`` (horizontal)
and ``vz = +Z`` (vertical up).

The displayed Frame Local Axes (``MCanvas3D._draw_local_axes``,
``SectionViewerDialog``, ``DisplayForcesDialog``) form the right-handed
(``det = +1``) basis:
- Frame Local 1 (Red)   = ``+vx`` (internal index 0, sign +1)
- Frame Local 2 (Green) = ``+vz`` (internal index 2, sign +1)
- Frame Local 3 (Blue)  = ``-vy`` (internal index 1, sign -1)

Because ``(vx, +vz, -vy)`` is a proper right-handed orthonormal triad
(``vx x vz = -vy``), both Forces and Moments transform identically between
Frame Local ``(1, 2, 3)`` and internal ``(vx, vy, vz)``.
"""

from __future__ import annotations

import numpy as np


def parse_frame_load_direction(
    dir_str,
    coord_sys: str = "Global",
    *,
    gravity_sign: float = -1.0,
) -> tuple[int | None, float, bool]:
    """Map a frame load direction string and coordinate system into internal axes.

    Returns ``(axis_index, sign, effective_is_local)``:
    - When ``effective_is_local`` is ``False`` (Global or Gravity),
      ``axis_index`` indexes Global ``(X=0, Y=1, Z=2)``.
    - When ``effective_is_local`` is ``True`` (Local),
      ``axis_index`` indexes OpenCivil's internal ``(vx=0, vy=1, vz=2)`` frame,
      mapping Frame Local ``1 -> (0, +1.0)``, ``2 -> (2, +1.0)``, ``3 -> (1, -1.0)``.
    - Returns ``(None, 0.0, is_local)`` if ``dir_str`` is unrecognized.
    """
    d = str(dir_str if dir_str is not None else "Gravity").strip().upper()
    is_local = str(coord_sys or "Global").strip().upper() == "LOCAL"

    if "GRAVITY" in d:
        return 2, float(gravity_sign), False

    if is_local:
        if "1" in d or "X" in d:
            return 0, 1.0, True
        if "2" in d or "Y" in d:
            return 2, 1.0, True
        if "3" in d or "Z" in d:
            return 1, -1.0, True
        return None, 0.0, True

    if "X" in d or "1" in d:
        return 0, 1.0, False
    if "Y" in d or "2" in d:
        return 1, 1.0, False
    if "Z" in d or "3" in d:
        return 2, 1.0, False
    return None, 0.0, False


def frame_local_direction_vec(
    dir_str,
    magnitude: float,
    coord_sys: str = "Global",
    *,
    gravity_sign: float = -1.0,
) -> tuple[np.ndarray, bool]:
    """Return ``(vec3, effective_is_local)`` for a signed load magnitude."""
    idx, sign, is_local = parse_frame_load_direction(
        dir_str, coord_sys, gravity_sign=gravity_sign
    )
    vec = np.zeros(3, dtype=float)
    if idx is not None:
        vec[idx] = sign * float(magnitude)
    return vec, is_local


def drawn_frame_axes(consistent_axes) -> np.ndarray:
    """Convert internal ``(vx, vy, vz)`` rows to drawn ``(1, 2, 3)`` rows."""
    axes = np.asarray(consistent_axes, dtype=float)
    return np.array([axes[0], axes[2], -axes[1]], dtype=float)
