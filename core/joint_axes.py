"""Shared pure-NumPy math for intrinsic Z-Y'-X'' Joint Local Axes.

Convention:
- Per-joint rotation angles ``(a, b, c)`` in degrees follow the standard
  intrinsic ``Z - Y' - X''`` (``3 - 2 - 1``) Euler sequence:
  1. Rotate by ``a`` about Global ``Z``.
  2. Rotate by ``b`` about the resulting intermediate ``Y'``.
  3. Rotate by ``c`` about the resulting local ``X''``.
- ``R_l2g = Rz(a) @ Ry(b) @ Rx(c)`` has columns ``(e1, e2, e3)`` in Global
  coordinates.
- ``R = R_l2g.T`` has rows ``(e1, e2, e3)`` in Global coordinates, so:
    ``v_local  = R @ v_global``
    ``v_global = R.T @ v_local``
- ``T6 = block_diag(R, R)`` maps 6-DOF nodal vectors
  ``[Ux, Uy, Uz, Rx, Ry, Rz]`` or ``[Fx, Fy, Fz, Mx, My, Mz]`` from Global
  to Joint Local coordinates.
"""

from __future__ import annotations

import math
import numpy as np


def normalize_joint_angles(angles) -> tuple[float, float, float]:
    """Normalize arbitrary angle input to a 3-tuple of floats ``(a, b, c)`` in degrees."""
    if angles is None:
        return (0.0, 0.0, 0.0)
    try:
        seq = list(angles)
    except TypeError:
        return (0.0, 0.0, 0.0)
    while len(seq) < 3:
        seq.append(0.0)
    return (float(seq[0] or 0.0), float(seq[1] or 0.0), float(seq[2] or 0.0))


def is_joint_rotated(angles, tol: float = 1e-12) -> bool:
    """Return True iff any of the three joint local-axis angles is non-zero."""
    if angles is None:
        return False
    a, b, c = normalize_joint_angles(angles)
    return abs(a) > tol or abs(b) > tol or abs(c) > tol


def joint_rotation_matrix(angles) -> np.ndarray:
    """Return 3x3 orthogonal Global-to-Local matrix ``R`` (rows = ``e1, e2, e3``)."""
    if not is_joint_rotated(angles):
        return np.eye(3, dtype=float)
    a_deg, b_deg, c_deg = normalize_joint_angles(angles)
    a = math.radians(a_deg)
    b = math.radians(b_deg)
    c = math.radians(c_deg)

    ca, sa = math.cos(a), math.sin(a)
    cb, sb = math.cos(b), math.sin(b)
    cc, sc = math.cos(c), math.sin(c)

    Rz = np.array(
        [
            [ca, -sa, 0.0],
            [sa, ca, 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=float,
    )
    Ry = np.array(
        [
            [cb, 0.0, sb],
            [0.0, 1.0, 0.0],
            [-sb, 0.0, cb],
        ],
        dtype=float,
    )
    Rx = np.array(
        [
            [1.0, 0.0, 0.0],
            [0.0, cc, -sc],
            [0.0, sc, cc],
        ],
        dtype=float,
    )

    R_l2g = Rz @ Ry @ Rx
    return R_l2g.T


def joint_transform_6x6(angles) -> np.ndarray:
    """Return 6x6 orthogonal Global-to-Local block-diagonal matrix ``diag(R, R)``."""
    R = joint_rotation_matrix(angles)
    T6 = np.zeros((6, 6), dtype=float)
    T6[0:3, 0:3] = R
    T6[3:6, 3:6] = R
    return T6
