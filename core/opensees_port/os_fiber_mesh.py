"""Pure DOF and member-axis policy for optional rectangular fiber strips.

Coordinates follow OpenCivil: local2 is b, local3 is h. OpenSees maps
these to z and -y respectively. No solver or UI imports belong here.
"""

import math


WARNING_3D_STRIPS = (
    "3D DOFs are active: out-of-plane fiber count is limited to a minimum of 2 "
    "to prevent weak-axis instability. To use 1-fiber uniaxial strips, lock the "
    "out-of-plane DOFs in the Active DOFs dialog."
)
_NORMAL = {"XZ": (0., 1., 0.), "YZ": (1., 0., 0.), "XY": (0., 0., 1.)}
_AXIS_TOL = 1e-8


def _dofs(active_dofs):
    if not isinstance(active_dofs, (list, tuple)) or len(active_dofs) != 6:
        return None
    if any(value not in (True, False, 0, 1) for value in active_dofs):
        return None
    return tuple(bool(value) for value in active_dofs)


def normalize_active_dofs(active_dofs):
    """Unknown DOF data must retain all spatial DOFs, never authorize strips."""
    return _dofs(active_dofs) or (True,) * 6


def detect_planar_dofs(active_dofs):
    """Identify a bending plane only when its normal/torsional DOFs lock it."""
    dofs = _dofs(active_dofs)
    if dofs is None:
        return None
    for plane, normal_translation, locked_rotations, bending_rotation, translations in (
        ("XZ", 1, (3, 5), 4, (0, 2)),
        ("YZ", 0, (4, 5), 3, (1, 2)),
        ("XY", 2, (3, 4), 5, (0, 1)),
    ):
        if (not dofs[normal_translation] and all(not dofs[i] for i in locked_rotations)
                and dofs[bending_rotation] and any(dofs[i] for i in translations)):
            return plane
    return None


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _cross(a, b):
    return (a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0])


def _unit(vector):
    values = tuple(float(value) for value in vector)
    if len(values) != 3 or not all(math.isfinite(value) for value in values):
        raise ValueError("Member axes require three finite coordinates")
    norm = math.sqrt(_dot(values, values))
    if norm <= 0:
        raise ValueError("Member axes require a nonzero vector")
    return tuple(value / norm for value in values)


def element_local_axes(ni_xyz, nj_xyz, beta_deg=0.):
    """Match OS_OP.element_local_axes without importing OpenSeesPy."""
    vx = _unit(tuple(float(b) - float(a) for a, b in zip(ni_xyz, nj_xyz)))
    temporary = (1., 0., 0.) if abs(vx[2]) > .999 else (0., 0., 1.)
    vy = _unit(_cross(temporary, vx))
    vz = _cross(vx, vy)
    angle = math.radians(float(beta_deg))
    c, s = math.cos(angle), math.sin(angle)
    return (vx, tuple(y*c + z*s for y, z in zip(vy, vz)),
            tuple(-y*s + z*c for y, z in zip(vy, vz)))


def resolve_mesh_policy(active_dofs, local_axes=None, bending_depth="local3"):
    """Allow one strip only for verified planar, aligned member geometry.

    Otherwise both bending modes retain inertia. A planar but oblique section
    keeps its ordinary grid, because reducing either axis would lose accuracy
    in the active bending direction.
    """
    if bending_depth not in ("local2", "local3"):
        raise ValueError("Strip bending depth must be local2 or local3")
    plane = detect_planar_dofs(active_dofs)
    policy = {"mode": "uniaxial", "plane": plane, "bending_depth": bending_depth,
              "transverse_axis": "local2" if bending_depth == "local3" else "local3",
              "transverse_count": 2, "reason": WARNING_3D_STRIPS}
    if plane is None:
        return policy
    try:
        if local_axes is None or len(local_axes) != 3:
            raise ValueError("missing member axes")
        axes = tuple(_unit(axis) for axis in local_axes)
        if any(abs(_dot(axes[i], axes[j])) > _AXIS_TOL
               for i in range(3) for j in range(i)):
            raise ValueError("member axes are not orthogonal")
        normal = _NORMAL[plane]
        if abs(_dot(axes[0], normal)) > _AXIS_TOL:
            raise ValueError("member is outside the bending plane")
        for index, transverse in ((1, "local2"), (2, "local3")):
            if abs(abs(_dot(axes[index], normal)) - 1.) <= _AXIS_TOL:
                policy.update(bending_depth="local3" if transverse == "local2" else "local2",
                              transverse_axis=transverse, transverse_count=1,
                              reason=f"{plane} planar DOFs and aligned member axes: one transverse strip.")
                return policy
    except (TypeError, ValueError, OverflowError):
        pass
    policy.update(mode="grid", transverse_count=None,
                  reason=f"{plane} planar DOFs: member/section axes do not establish an aligned strip direction; retaining the 2D grid.")
    return policy
