"""Nonprismatic frame section layout, variation laws, and geometry helpers.

Pure Python + math (+ NumPy in Phase 2) with NO Qt imports so that both the
desktop app and OpenSees portable exports can reuse it directly.

AXIS MAPPING NOTE (ETABS -> OpenCivil):
In OpenCivil (core/properties.py, element_library.py, OS_OP.py), local 2 (y)
is horizontal width `b` and local 3 (z) is vertical depth `h`. Thus OpenCivil's
`I22 = b*h^3/12` is depth-driven bending (what ETABS calls `I33`), while
OpenCivil's `I33 = h*b^3/12` is width-driven bending (what ETABS calls `I22`).
In the UI and segment definition, `ei33_variation` corresponds to ETABS's
depth-driven EI33 and maps to OpenCivil internal `I22`; `ei22_variation`
corresponds to ETABS's width-driven EI22 and maps to OpenCivil internal `I33`.
"""
from __future__ import annotations

import math
import numpy as np

# Hard rule: segments are laid out strictly over the flexible clear span
# between the rigid-zone faces (`ri` at i-end, `rj` at j-end). Rigid zones
# themselves remain constant equal to the outer end sections.
NONPRISMATIC_LAYOUT_DOMAIN = "clear_span"

LENGTH_TYPES = ("Absolute", "Proportional")
VARIATION_TYPES = ("Linear", "Parabolic", "Cubic")
G_ACCEL = 9.80665

CARDINAL_POINT_LABELS = {
    1: "1 (Bottom Left)",
    2: "2 (Bottom Center)",
    3: "3 (Bottom Right)",
    4: "4 (Middle Left)",
    5: "5 (Middle Center)",
    6: "6 (Middle Right)",
    7: "7 (Top Left)",
    8: "8 (Top Center)",
    9: "9 (Top Right)",
    10: "10 (Centroid)",
    11: "11 (Shear Center)",
}


def is_nonprismatic_section(sec) -> bool:
    """True for NonprismaticSection objects and serialized type=='nonprismatic' dicts."""
    if sec is None:
        return False
    if isinstance(sec, dict):
        return sec.get("type") == "nonprismatic"
    return bool(getattr(sec, "is_nonprismatic", False))


def _seg_field(seg, key, default=None):
    if isinstance(seg, dict):
        return seg.get(key, default)
    return getattr(seg, key, default)


def get_cardinal_offset_from_bbox(
    cardinal_point: int,
    y_l: float,
    y_r: float,
    z_b: float,
    z_t: float,
) -> tuple[float, float]:
    """Return (ey, ez) from the cardinal point to the section centroid in local 2-3 coords.

    Matches FrameElement.get_cardinal_offsets() in core/mesh.py exactly.
    """
    table = {
        1: (+y_l, +z_b),
        2: (0.0, +z_b),
        3: (-y_r, +z_b),
        4: (+y_l, 0.0),
        5: (0.0, 0.0),
        6: (-y_r, 0.0),
        7: (+y_l, -z_t),
        8: (0.0, -z_t),
        9: (-y_r, -z_t),
        10: (0.0, 0.0),
        11: (0.0, 0.0),
    }
    return table.get(int(cardinal_point), (0.0, 0.0))


def resolve_segments(segments, span_length: float) -> list[dict]:
    """Resolve Absolute and Proportional segment lengths over `span_length` (metres).

    Returns a list of dicts: {'x0', 'x1', 'length', 'segment', 'index'}.
    Raises ValueError if the layout cannot fit cleanly onto `span_length`.
    """
    if not segments:
        raise ValueError("Nonprismatic section has no segments.")
    span_length = float(span_length)
    if not math.isfinite(span_length) or span_length <= 1e-12:
        raise ValueError(f"Clear span length ({span_length:.6g} m) must be positive.")

    abs_total = 0.0
    prop_total = 0.0
    parsed = []
    for idx, seg in enumerate(segments):
        ltype = _seg_field(seg, "length_type", "Absolute")
        if ltype not in LENGTH_TYPES:
            raise ValueError(f"Segment {idx + 1}: invalid length type {ltype!r}.")
        val = _seg_field(seg, "length", 0.0)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"Segment {idx + 1}: length must be a finite number.")
        val = float(val)
        if val <= 0.0:
            raise ValueError(f"Segment {idx + 1}: length ({val}) must be greater than zero.")
        if ltype == "Absolute":
            abs_total += val
        else:
            prop_total += val
        parsed.append((idx, seg, ltype, val))

    if abs_total > span_length + 1e-9:
        raise ValueError(
            f"Absolute segment lengths ({abs_total:.4f} m) exceed clear span ({span_length:.4f} m)."
        )

    remaining = max(0.0, span_length - abs_total)
    if prop_total > 0.0:
        if remaining <= 1e-12:
            raise ValueError(
                f"Absolute segment lengths ({abs_total:.4f} m) leave no remaining clear span "
                f"({span_length:.4f} m) for proportional segments."
            )
    else:
        if abs(remaining) > 1e-6 * max(1.0, span_length):
            raise ValueError(
                f"Sum of absolute segment lengths ({abs_total:.4f} m) does not equal "
                f"clear span ({span_length:.4f} m) and no proportional segments are defined."
            )

    resolved = []
    cursor = 0.0
    for idx, seg, ltype, val in parsed:
        seg_len = val if ltype == "Absolute" else remaining * (val / prop_total)
        x0 = cursor
        x1 = span_length if idx == len(parsed) - 1 else cursor + seg_len
        resolved.append({
            "index": idx,
            "segment": seg,
            "x0": x0,
            "x1": x1,
            "length": x1 - x0,
        })
        cursor = x1
    return resolved


def resolve_preview_segments(segments, total_preview_length: float | None = None) -> list[dict]:
    """Resolve segments onto a representative preview length for UI elevation plots."""
    if not segments:
        return []
    abs_total = sum(
        float(_seg_field(s, "length", 0.0))
        for s in segments
        if _seg_field(s, "length_type", "Absolute") == "Absolute"
        and float(_seg_field(s, "length", 0.0)) > 0.0
    )
    prop_total = sum(
        float(_seg_field(s, "length", 0.0))
        for s in segments
        if _seg_field(s, "length_type", "Absolute") == "Proportional"
        and float(_seg_field(s, "length", 0.0)) > 0.0
    )
    if total_preview_length is None:
        if prop_total > 0.0:
            prop_span = max(abs_total * 0.75, prop_total, 2.0)
            total_preview_length = abs_total + prop_span
        else:
            total_preview_length = max(abs_total, 1.0)
    return resolve_segments(segments, total_preview_length)


def _vary_inertia(i_start: float, i_end: float, s: float, law: str) -> float:
    """Evaluate inertia along normalized coordinate s in [0, 1] for Linear/Parabolic/Cubic."""
    if law not in VARIATION_TYPES:
        raise ValueError(f"Unsupported inertia variation: {law!r}")
    a = max(float(i_start), 0.0)
    b = max(float(i_end), 0.0)
    if a == b:
        return a
    if law == "Linear":
        return a + (b - a) * s
    if law == "Parabolic":
        ra = math.sqrt(a)
        rb = math.sqrt(b)
        val = ra + (rb - ra) * s
        return val * val
    # Cubic
    ca = a ** (1.0 / 3.0)
    cb = b ** (1.0 / 3.0)
    val = ca + (cb - ca) * s
    return val * val * val


def interpolate_section_properties(
    props_i: dict,
    mat_i: dict,
    props_j: dict,
    mat_j: dict,
    s: float,
    ei33_variation: str = "Linear",
    ei22_variation: str = "Linear",
) -> dict:
    """Single source of truth for nonprismatic section interpolation at s in [0, 1].

    Hypotheses (to be validated against ETABS in Phase 5):
      - Bending inertia: Linear / Parabolic / Cubic laws in `_vary_inertia`.
        ETABS EI33 (depth-driven) -> OpenCivil I22;
        ETABS EI22 (width-driven) -> OpenCivil I33.
      - A, J, As2, As3, weight per length, mass per length: linear between ends.
    """
    s = min(1.0, max(0.0, float(s)))
    lerp = lambda v0, v1: float(v0) + (float(v1) - float(v0)) * s

    E = lerp(mat_i["E"], mat_j["E"])
    G = lerp(mat_i["G"], mat_j["G"])
    rho = lerp(mat_i["rho"], mat_j["rho"])

    A = lerp(props_i["A"], props_j["A"])
    A_gross = lerp(props_i.get("A_gross", props_i["A"]), props_j.get("A_gross", props_j["A"]))
    J = lerp(props_i["J"], props_j["J"])
    As2 = lerp(props_i["As2"], props_j["As2"])
    As3 = lerp(props_i["As3"], props_j["As3"])

    # ETABS EI33 (depth-driven) -> OpenCivil I22; ETABS EI22 (width-driven) -> OpenCivil I33.
    I22 = _vary_inertia(props_i["I22"], props_j["I22"], s, ei33_variation)
    I33 = _vary_inertia(props_i["I33"], props_j["I33"], s, ei22_variation)

    w_i = float(props_i.get("A_gross", props_i["A"])) * float(mat_i["rho"]) * float(props_i.get("weight_mod", 1.0))
    w_j = float(props_j.get("A_gross", props_j["A"])) * float(mat_j["rho"]) * float(props_j.get("weight_mod", 1.0))
    weight_per_len = lerp(w_i, w_j)

    m_i = float(props_i.get("A_gross", props_i["A"])) * (float(mat_i["rho"]) / G_ACCEL) * float(props_i.get("mass_mod", 1.0))
    m_j = float(props_j.get("A_gross", props_j["A"])) * (float(mat_j["rho"]) / G_ACCEL) * float(props_j.get("mass_mod", 1.0))
    mass_per_len = lerp(m_i, m_j)

    return {
        "E": E,
        "G": G,
        "rho": rho,
        "A": A,
        "A_gross": A_gross,
        "J": J,
        "I22": I22,
        "I33": I33,
        "As2": As2,
        "As3": As3,
        "EA": E * A,
        "GJ": G * J,
        "EI22": E * I22,
        "EI33": E * I33,
        "GAs2": G * As2,
        "GAs3": G * As3,
        "weight_per_len": weight_per_len,
        "mass_per_len": mass_per_len,
    }


def validate_nonprismatic_segments(segments, sections_map: dict, self_name: str | None = None) -> str:
    """Validate segment definitions against `sections_map` and enforce one material.

    Returns the shared material name. Raises ValueError on any invalid input.
    """
    if not segments:
        raise ValueError("Define at least one segment for the nonprismatic section.")

    mat_names = set()
    for idx, seg in enumerate(segments, start=1):
        s_name = str(_seg_field(seg, "start_section", "") or "").strip()
        e_name = str(_seg_field(seg, "end_section", "") or "").strip()
        ltype = _seg_field(seg, "length_type", "Absolute")
        length = _seg_field(seg, "length", 0.0)
        ei33_var = _seg_field(seg, "ei33_variation", "Linear")
        ei22_var = _seg_field(seg, "ei22_variation", "Linear")

        if not s_name or not e_name:
            raise ValueError(f"Segment {idx}: select both Start Section and End Section.")
        if self_name and (s_name == self_name or e_name == self_name):
            raise ValueError(f"Segment {idx}: a nonprismatic section cannot reference itself.")

        for role, sec_name in (("Start Section", s_name), ("End Section", e_name)):
            sec = sections_map.get(sec_name)
            if sec is None:
                raise ValueError(f"Segment {idx}: {role} '{sec_name}' does not exist.")
            if is_nonprismatic_section(sec):
                raise ValueError(f"Segment {idx}: {role} '{sec_name}' cannot be nonprismatic.")
            mat = sec.get("mat_name") if isinstance(sec, dict) else getattr(getattr(sec, "material", None), "name", None)
            if not mat:
                raise ValueError(f"Segment {idx}: {role} '{sec_name}' has no material assigned.")
            mat_names.add(mat)

        if ltype not in LENGTH_TYPES:
            raise ValueError(f"Segment {idx}: invalid Length Type '{ltype}'.")
        if isinstance(length, bool) or not isinstance(length, (int, float)) or not math.isfinite(float(length)) or float(length) <= 0.0:
            raise ValueError(f"Segment {idx}: Length must be a positive number.")
        if ei33_var not in VARIATION_TYPES:
            raise ValueError(f"Segment {idx}: invalid EI33 Variation '{ei33_var}'.")
        if ei22_var not in VARIATION_TYPES:
            raise ValueError(f"Segment {idx}: invalid EI22 Variation '{ei22_var}'.")

    if len(mat_names) != 1:
        raise ValueError(
            "All start and end sections in a nonprismatic section must share the same material "
            f"(found: {', '.join(sorted(mat_names))})."
        )
    return next(iter(mat_names))


def interpolate_bbox_offsets(sec_i, sec_j, s: float) -> tuple[float, float, float, float]:
    """Linearly interpolate (y_left, y_right, z_bot, z_top) between two prismatic sections."""
    s = min(1.0, max(0.0, float(s)))
    bi = sec_i.get_bbox_offsets()
    bj = sec_j.get_bbox_offsets()
    return tuple(bi[k] + (bj[k] - bi[k]) * s for k in range(4))


def interpolate_section_polygon(sec_i, sec_j, s: float) -> list[tuple[float, float]]:
    """Interpolate 2D centroid-centered polygon vertices between two prismatic sections.

    Same-type sections with identical vertex counts interpolate point-by-point;
    mismatched shapes fall back cleanly to an interpolated bounding-box rectangle.
    """
    s = min(1.0, max(0.0, float(s)))
    c_i = sec_i.get_shape_coords()
    c_j = sec_j.get_shape_coords()
    if not c_i or not c_j:
        return []
    if type(sec_i) is type(sec_j) and len(c_i) == len(c_j):
        return [
            (p0[0] + (p1[0] - p0[0]) * s, p0[1] + (p1[1] - p0[1]) * s)
            for p0, p1 in zip(c_i, c_j)
        ]
    y_l, y_r, z_b, z_t = interpolate_bbox_offsets(sec_i, sec_j, s)
    return [(y_r, z_t), (-y_l, z_t), (-y_l, -z_b), (y_r, -z_b)]


def sample_nonprismatic_profile_at(
    np_sec,
    sections_map: dict,
    L_total: float,
    end_off_i: float,
    end_off_j: float,
    rz_factor: float,
    x_total: float,
    cardinal_point: int = 10,
) -> tuple[list[tuple[float, float]], tuple[float, float]]:
    """Sample (coords_yz, (y_shift, z_shift)) at axial coordinate `x_total` in [0, L_total].

    Segments lay out over the geometric clear span [eo_i, L_total - eo_j] between the
    end-offset faces (independent of `rz_factor`, matching ETABS and OpenCivil's frame
    end-offset convention); inside [0, eo_i] and [L_total - eo_j, L_total] the profile
    is constant equal to the outer start/end section.
    """
    if not getattr(np_sec, "segments", None):
        return [], (0.0, 0.0)
    eo_i = max(0.0, float(end_off_i))
    eo_j = max(0.0, float(end_off_j))
    if eo_i + eo_j >= L_total and L_total > 1e-9:
        scale = (L_total / (eo_i + eo_j)) * 0.99
        eo_i *= scale
        eo_j *= scale
    L_np = max(L_total - eo_i - eo_j, 1e-9)

    first_sec = sections_map.get(np_sec.segments[0].start_section)
    last_sec = sections_map.get(np_sec.segments[-1].end_section)
    if first_sec is None or last_sec is None:
        return [], (0.0, 0.0)

    if x_total <= eo_i + 1e-12:
        bbox = first_sec.get_bbox_offsets()
        return first_sec.get_shape_coords(), get_cardinal_offset_from_bbox(cardinal_point, *bbox)
    if x_total >= L_total - eo_j - 1e-12:
        bbox = last_sec.get_bbox_offsets()
        return last_sec.get_shape_coords(), get_cardinal_offset_from_bbox(cardinal_point, *bbox)

    x_clear = min(max(0.0, x_total - eo_i), L_np)
    resolved = resolve_segments(np_sec.segments, L_np)
    for item in resolved:
        if x_clear <= item["x1"] + 1e-12 or item is resolved[-1]:
            seg = item["segment"]
            sec_i = sections_map.get(seg.start_section)
            sec_j = sections_map.get(seg.end_section)
            if sec_i is None or sec_j is None:
                return [], (0.0, 0.0)
            s = (x_clear - item["x0"]) / item["length"] if item["length"] > 1e-12 else 0.0
            s = min(1.0, max(0.0, s))
            coords = interpolate_section_polygon(sec_i, sec_j, s)
            bbox = interpolate_bbox_offsets(sec_i, sec_j, s)
            return coords, get_cardinal_offset_from_bbox(cardinal_point, *bbox)
    return [], (0.0, 0.0)


# ==============================================================================
# PHASE 2: FLEXIBILITY-METHOD SOLVER KERNEL (Timoshenko 3D Frame)
# ==============================================================================

_GAUSS_PTS_12, _GAUSS_WTS_12 = np.polynomial.legendre.leggauss(12)


def _get_gauss_rule(n_gp: int = 12):
    if n_gp == 12:
        return _GAUSS_PTS_12, _GAUSS_WTS_12
    return np.polynomial.legendre.leggauss(int(n_gp))


def _section_to_props_dict(sec) -> dict:
    """Normalize either a solver section dict or a Section object into props dict."""
    if isinstance(sec, dict):
        if "properties" in sec:
            p = sec["properties"]
            m = sec.get("modifiers") or {}
            return {
                "mat_name": sec.get("mat_name", ""),
                "A_gross": float(p.get("A", 0.0)),
                "A": float(p.get("A", 0.0)) * float(m.get("A", 1.0)),
                "J": float(p.get("J", 0.0)) * float(m.get("J", 1.0)),
                "I33": float(p.get("I33", 0.0)) * float(m.get("I3", 1.0)),
                "I22": float(p.get("I22", 0.0)) * float(m.get("I2", 1.0)),
                "As2": float(p.get("As2", 0.0)) * float(m.get("As2", 1.0)),
                "As3": float(p.get("As3", 0.0)) * float(m.get("As3", 1.0)),
                "mass_mod": float(m.get("Mass", 1.0)),
                "weight_mod": float(m.get("Weight", 1.0)),
            }
        return sec
    m = getattr(sec, "modifiers", None) or {}
    return {
        "mat_name": getattr(getattr(sec, "material", None), "name", ""),
        "A_gross": float(getattr(sec, "A", 0.0)),
        "A": float(getattr(sec, "A", 0.0)) * float(m.get("A", 1.0)),
        "J": float(getattr(sec, "J", 0.0)) * float(m.get("J", 1.0)),
        "I33": float(getattr(sec, "I33", 0.0)) * float(m.get("I3", 1.0)),
        "I22": float(getattr(sec, "I22", 0.0)) * float(m.get("I2", 1.0)),
        "As2": float(getattr(sec, "Asy", 0.0)) * float(m.get("As2", 1.0)),
        "As3": float(getattr(sec, "Asz", 0.0)) * float(m.get("As3", 1.0)),
        "mass_mod": float(m.get("Mass", 1.0)),
        "weight_mod": float(m.get("Weight", 1.0)),
    }


def _material_to_dict(mat) -> dict:
    if isinstance(mat, dict):
        E = float(mat["E"])
        G = float(mat["G"]) if mat.get("G") else E / (2.0 * (1.0 + float(mat.get("nu", 0.2))))
        rho = float(mat.get("rho", mat.get("density", 0.0)))
        return {"E": E, "G": G, "rho": rho}
    return {"E": float(mat.E), "G": float(mat.G), "rho": float(mat.density)}


def _resolve_seg_end_dicts(seg, sections_map: dict, materials_map: dict):
    s_name = _seg_field(seg, "start_section")
    e_name = _seg_field(seg, "end_section")
    raw_si = sections_map.get(s_name)
    raw_sj = sections_map.get(e_name)
    if raw_si is None or raw_sj is None:
        raise ValueError(f"Nonprismatic segment references missing section ({s_name!r}, {e_name!r}).")
    pi = _section_to_props_dict(raw_si)
    pj = _section_to_props_dict(raw_sj)
    mi_name = pi.get("mat_name") or getattr(getattr(raw_si, "material", None), "name", "")
    mj_name = pj.get("mat_name") or getattr(getattr(raw_sj, "material", None), "name", "")
    mi = _material_to_dict(materials_map[mi_name]) if mi_name in materials_map else _material_to_dict(raw_si.material)
    mj = _material_to_dict(materials_map[mj_name]) if mj_name in materials_map else _material_to_dict(raw_sj.material)
    return pi, mi, pj, mj


def _equilibrium_matrix(L: float) -> np.ndarray:
    """12x6 static equilibrium matrix B mapping basic forces q=[N, T, Mz_i, Mz_j, My_i, My_j] to local end forces."""
    B = np.zeros((12, 6), dtype=float)
    invL = 1.0 / L
    # Axial N (f6 = +N, f0 = -N)
    B[0, 0] = -1.0
    B[6, 0] = 1.0
    # Torsion T (f9 = +T, f3 = -T)
    B[3, 1] = -1.0
    B[9, 1] = 1.0
    # 1-2 bending Mz_i, Mz_j (DOFs 1, 5, 7, 11)
    B[1, 2] = invL
    B[5, 2] = 1.0
    B[7, 2] = -invL
    B[1, 3] = invL
    B[7, 3] = -invL
    B[11, 3] = 1.0
    # 1-3 bending My_i, My_j (DOFs 2, 4, 8, 10)
    B[2, 4] = -invL
    B[4, 4] = 1.0
    B[8, 4] = invL
    B[2, 5] = -invL
    B[8, 5] = invL
    B[10, 5] = 1.0
    return B


def resolve_flexible_span_segments(
    segments,
    L_clear: float,
    flex_i: float = 0.0,
    flex_j: float = 0.0,
) -> list[dict]:
    """Resolve segments over the clear span between end-offset faces inside [0, L_clear].

    When `rigid_zone_factor < 1.0`, the flexible end-offset stubs `flex_i = end_off_i - ri`
    and `flex_j = end_off_j - rj` carry constant outer start/end sections on `[0, flex_i]`
    and `[L_clear - flex_j, L_clear]`, while the nonprismatic segments themselves span
    `L_np = L_clear - flex_i - flex_j` (= `L_total - end_off_i - end_off_j`).
    """
    L_clear = float(L_clear)
    flex_i = max(0.0, float(flex_i))
    flex_j = max(0.0, float(flex_j))
    L_np = L_clear - flex_i - flex_j
    if L_np <= 1e-12:
        raise ValueError(
            f"End offsets leave no positive clear span ({L_np:.6g} m) for nonprismatic segments."
        )
    resolved_np = resolve_segments(segments, L_np)
    if flex_i <= 1e-12 and flex_j <= 1e-12:
        return resolved_np

    out = []
    if flex_i > 1e-12:
        s0 = _seg_field(resolved_np[0]["segment"], "start_section", "")
        out.append({
            "index": -1,
            "segment": {
                "start_section": s0,
                "end_section": s0,
                "length": flex_i,
                "length_type": "Absolute",
                "ei33_variation": "Linear",
                "ei22_variation": "Linear",
            },
            "x0": 0.0,
            "x1": flex_i,
            "length": flex_i,
        })
    for item in resolved_np:
        out.append({
            "index": item["index"],
            "segment": item["segment"],
            "x0": flex_i + item["x0"],
            "x1": flex_i + item["x1"],
            "length": item["length"],
        })
    if flex_j > 1e-12:
        sN = _seg_field(resolved_np[-1]["segment"], "end_section", "")
        out.append({
            "index": len(resolved_np),
            "segment": {
                "start_section": sN,
                "end_section": sN,
                "length": flex_j,
                "length_type": "Absolute",
                "ei33_variation": "Linear",
                "ei22_variation": "Linear",
            },
            "x0": L_clear - flex_j,
            "x1": L_clear,
            "length": flex_j,
        })
    return out


def get_nonprismatic_station_properties(
    segments,
    sections_map: dict,
    materials_map: dict,
    L_clear: float,
    x_clear: float,
    flex_i: float = 0.0,
    flex_j: float = 0.0,
) -> dict:
    """Evaluate interpolated section & material properties at flexible-span coordinate x_clear in [0, L_clear]."""
    resolved = resolve_flexible_span_segments(segments, L_clear, flex_i=flex_i, flex_j=flex_j)
    x_clear = min(max(0.0, float(x_clear)), float(L_clear))
    for item in resolved:
        if x_clear <= item["x1"] + 1e-12 or item is resolved[-1]:
            seg = item["segment"]
            pi, mi, pj, mj = _resolve_seg_end_dicts(seg, sections_map, materials_map)
            s = (x_clear - item["x0"]) / item["length"] if item["length"] > 1e-12 else 0.0
            return interpolate_section_properties(
                pi, mi, pj, mj, s,
                _seg_field(seg, "ei33_variation", "Linear"),
                _seg_field(seg, "ei22_variation", "Linear"),
            )
    raise ValueError("Unable to locate station inside nonprismatic clear span.")


def compute_nonprismatic_flexibility_and_stiffness(
    segments,
    sections_map: dict,
    materials_map: dict,
    L_clear: float,
    ri: float = 0.0,
    rj: float = 0.0,
    n_gp: int = 12,
    flex_i: float = 0.0,
    flex_j: float = 0.0,
) -> dict:
    """Build exact 12x12 local Timoshenko stiffness by Gauss-Legendre flexibility integration.

    Segments are laid out over the geometric clear span between end-offset faces
    (`NONPRISMATIC_LAYOUT_DOMAIN = 'clear_span'`), with optional flexible end-offset
    stubs `flex_i = end_off_i - ri` and `flex_j = end_off_j - rj` carrying constant
    outer end sections when `rigid_zone_factor < 1.0`.
    Axial and torsional flexibilities include the rigid end zones (`ri`, `rj`) using
    the constant outer end sections to remain consistent with `L_tor = L_total` in
    `element_library.get_local_stiffness_matrix`.
    """
    L_clear = float(L_clear)
    if L_clear <= 1e-12:
        raise ValueError("Clear span must be positive for nonprismatic stiffness.")

    resolved = resolve_flexible_span_segments(segments, L_clear, flex_i=flex_i, flex_j=flex_j)
    pts, wts = _get_gauss_rule(n_gp)

    f_ax_clear = 0.0
    f_tor_clear = 0.0
    f_z = np.zeros((2, 2), dtype=float)
    f_y = np.zeros((2, 2), dtype=float)
    invL = 1.0 / L_clear

    for item in resolved:
        x0, x1, seg_len = item["x0"], item["x1"], item["length"]
        if seg_len <= 1e-12:
            continue
        seg = item["segment"]
        pi, mi, pj, mj = _resolve_seg_end_dicts(seg, sections_map, materials_map)
        ei33_var = _seg_field(seg, "ei33_variation", "Linear")
        ei22_var = _seg_field(seg, "ei22_variation", "Linear")

        half_len = 0.5 * seg_len
        mid_x = 0.5 * (x0 + x1)

        for pt, wt in zip(pts, wts):
            x = mid_x + half_len * float(pt)
            w = half_len * float(wt)
            s = (x - x0) / seg_len
            xi = x * invL

            props = interpolate_section_properties(pi, mi, pj, mj, s, ei33_var, ei22_var)
            EA = props["EA"]
            GJ = props["GJ"]
            EI33 = props["EI33"]
            EI22 = props["EI22"]
            GAs2 = props["GAs2"]
            GAs3 = props["GAs3"]

            if EA <= 0.0 or EI33 <= 0.0 or EI22 <= 0.0:
                raise ValueError("Nonprismatic section has non-positive EA, EI22, or EI33 along span.")

            f_ax_clear += w / EA
            if GJ > 0.0:
                f_tor_clear += w / GJ

            m_i = -(1.0 - xi)
            m_j = xi

            # 1-2 bending (I33, As2)
            sh_y = (invL * invL / GAs2) if GAs2 > 0.0 else 0.0
            f_z[0, 0] += w * (m_i * m_i / EI33 + sh_y)
            f_z[1, 1] += w * (m_j * m_j / EI33 + sh_y)
            f_z[0, 1] += w * (m_i * m_j / EI33 + sh_y)

            # 1-3 bending (I22, As3)
            sh_z = (invL * invL / GAs3) if GAs3 > 0.0 else 0.0
            f_y[0, 0] += w * (m_i * m_i / EI22 + sh_z)
            f_y[1, 1] += w * (m_j * m_j / EI22 + sh_z)
            f_y[0, 1] += w * (m_i * m_j / EI22 + sh_z)

    f_z[1, 0] = f_z[0, 1]
    f_y[1, 0] = f_y[0, 1]

    # Axial & torsional rigid-zone flexibilities using constant outer end sections
    first_seg = resolved[0]["segment"]
    last_seg = resolved[-1]["segment"]
    p_start, m_start, _, _ = _resolve_seg_end_dicts(first_seg, sections_map, materials_map)
    _, _, p_end, m_end = _resolve_seg_end_dicts(last_seg, sections_map, materials_map)

    EA_start = m_start["E"] * p_start["A"]
    EA_end = m_end["E"] * p_end["A"]
    GJ_start = m_start["G"] * p_start["J"]
    GJ_end = m_end["G"] * p_end["J"]

    f_ax_stiff = f_ax_clear
    if ri > 0.0 and EA_start > 0.0:
        f_ax_stiff += ri / EA_start
    if rj > 0.0 and EA_end > 0.0:
        f_ax_stiff += rj / EA_end

    f_tor_stiff = f_tor_clear
    if f_tor_clear > 0.0:
        if ri > 0.0 and GJ_start > 0.0:
            f_tor_stiff += ri / GJ_start
        if rj > 0.0 and GJ_end > 0.0:
            f_tor_stiff += rj / GJ_end

    k_ax = 1.0 / f_ax_stiff if f_ax_stiff > 0.0 else 0.0
    k_tor = 1.0 / f_tor_stiff if f_tor_stiff > 0.0 else 0.0
    k_z = np.linalg.inv(f_z)
    k_y = np.linalg.inv(f_y)

    k_basic = np.zeros((6, 6), dtype=float)
    k_basic[0, 0] = k_ax
    k_basic[1, 1] = k_tor
    k_basic[2:4, 2:4] = k_z
    k_basic[4:6, 4:6] = k_y

    B = _equilibrium_matrix(L_clear)
    k_local = B @ k_basic @ B.T
    k_local = 0.5 * (k_local + k_local.T)

    # Clear-span axial/torsion stiffness for exact intra-span FEF compatibility
    k_ax_clear = 1.0 / f_ax_clear if f_ax_clear > 0.0 else 0.0
    k_tor_clear = 1.0 / f_tor_clear if f_tor_clear > 0.0 else 0.0

    return {
        "k_local": k_local,
        "resolved": resolved,
        "B": B,
        "k_z": k_z,
        "k_y": k_y,
        "k_ax_clear": k_ax_clear,
        "k_tor_clear": k_tor_clear,
    }


def compute_nonprismatic_local_stiffness(
    segments,
    sections_map: dict,
    materials_map: dict,
    L_clear: float,
    ri: float = 0.0,
    rj: float = 0.0,
    n_gp: int = 12,
    flex_i: float = 0.0,
    flex_j: float = 0.0,
) -> np.ndarray:
    """Return the 12x12 Timoshenko local stiffness matrix for a nonprismatic element."""
    return compute_nonprismatic_flexibility_and_stiffness(
        segments, sections_map, materials_map, L_clear,
        ri=ri, rj=rj, n_gp=n_gp, flex_i=flex_i, flex_j=flex_j,
    )["k_local"]


def _solve_fef_from_virtual_work(bundle: dict, L_clear: float, f0: np.ndarray, v0_ax: float, v0_tor: float, v0_z: np.ndarray, v0_y: np.ndarray) -> np.ndarray:
    q_fef = np.zeros(6, dtype=float)
    q_fef[0] = -bundle["k_ax_clear"] * v0_ax
    q_fef[1] = -bundle["k_tor_clear"] * v0_tor
    q_fef[2:4] = -bundle["k_z"] @ v0_z
    q_fef[4:6] = -bundle["k_y"] @ v0_y
    return f0 + bundle["B"] @ q_fef


def compute_nonprismatic_point_fef(
    segments,
    sections_map: dict,
    materials_map: dict,
    L_clear: float,
    a: float,
    P_vec_local,
    M_vec_local=None,
    n_gp: int = 12,
    flex_i: float = 0.0,
    flex_j: float = 0.0,
) -> np.ndarray:
    """Compute exact fixed-end forces on flexible span [0, L_clear] for a point force/moment at x = a."""
    L_clear = float(L_clear)
    if L_clear <= 1e-12:
        return np.zeros(12, dtype=float)

    P = np.asarray(P_vec_local, dtype=float)
    M = np.zeros(3, dtype=float) if M_vec_local is None else np.asarray(M_vec_local, dtype=float)
    Px, Py, Pz = float(P[0]), float(P[1]), float(P[2])
    Mx, My, Mz = float(M[0]), float(M[1]), float(M[2])

    a = float(a)
    if a <= 1e-12:
        fef = np.zeros(12, dtype=float)
        fef[0:3] = -P
        fef[3:6] = -M
        return fef
    if a >= L_clear - 1e-12:
        fef = np.zeros(12, dtype=float)
        fef[6:9] = -P
        fef[9:12] = -M
        return fef

    bundle = compute_nonprismatic_flexibility_and_stiffness(
        segments, sections_map, materials_map, L_clear,
        ri=0.0, rj=0.0, n_gp=n_gp, flex_i=flex_i, flex_j=flex_j,
    )
    resolved = bundle["resolved"]
    pts, wts = _get_gauss_rule(n_gp)
    invL = 1.0 / L_clear

    # Primary simply-supported reactions (axial/torsion released at j-end, pinned at both ends in bending)
    f0 = np.zeros(12, dtype=float)
    f0[0] = -Px
    f0[3] = -Mx
    f0[1] = -Py * (1.0 - a * invL) + Mz * invL
    f0[7] = -Py * (a * invL) - Mz * invL
    f0[2] = -Pz * (1.0 - a * invL) - My * invL
    f0[8] = -Pz * (a * invL) + My * invL

    v0_ax = 0.0
    v0_tor = 0.0
    v0_z = np.zeros(2, dtype=float)
    v0_y = np.zeros(2, dtype=float)

    for item in resolved:
        x0, x1, seg_len = item["x0"], item["x1"], item["length"]
        if seg_len <= 1e-12:
            continue
        seg = item["segment"]
        pi, mi, pj, mj = _resolve_seg_end_dicts(seg, sections_map, materials_map)
        ei33_var = _seg_field(seg, "ei33_variation", "Linear")
        ei22_var = _seg_field(seg, "ei22_variation", "Linear")

        sub_breaks = [x0, x1]
        if x0 + 1e-12 < a < x1 - 1e-12:
            sub_breaks = [x0, a, x1]

        for k in range(len(sub_breaks) - 1):
            sa, sb = sub_breaks[k], sub_breaks[k + 1]
            sub_len = sb - sa
            if sub_len <= 1e-12:
                continue
            half_len = 0.5 * sub_len
            mid_x = 0.5 * (sa + sb)
            left_of_a = (mid_x < a)

            for pt, wt in zip(pts, wts):
                x = mid_x + half_len * float(pt)
                w = half_len * float(wt)
                s = (x - x0) / seg_len
                xi = x * invL

                props = interpolate_section_properties(pi, mi, pj, mj, s, ei33_var, ei22_var)
                EA = props["EA"]
                GJ = props["GJ"]
                EI33 = props["EI33"]
                EI22 = props["EI22"]
                GAs2 = props["GAs2"]
                GAs3 = props["GAs3"]

                if left_of_a:
                    v0_ax += w * (Px / EA)
                    if GJ > 0.0:
                        v0_tor += w * (Mx / GJ)

                # Primary internal forces on cut [0, x]
                Vy0 = f0[1] if left_of_a else (f0[1] + Py)
                Mz0 = f0[1] * x + (0.0 if left_of_a else (Py * (x - a) - Mz))

                Vz0 = f0[2] if left_of_a else (f0[2] + Pz)
                My0 = -f0[2] * x + (0.0 if left_of_a else (-Pz * (x - a) - My))

                m_i = -(1.0 - xi)
                m_j = xi

                sh_z = (invL * Vy0 / GAs2) if GAs2 > 0.0 else 0.0
                v0_z[0] += w * (m_i * Mz0 / EI33 + sh_z)
                v0_z[1] += w * (m_j * Mz0 / EI33 + sh_z)

                sh_y = (-invL * Vz0 / GAs3) if GAs3 > 0.0 else 0.0
                v0_y[0] += w * (m_i * My0 / EI22 + sh_y)
                v0_y[1] += w * (m_j * My0 / EI22 + sh_y)

    return _solve_fef_from_virtual_work(bundle, L_clear, f0, v0_ax, v0_tor, v0_z, v0_y)


def compute_nonprismatic_varying_fef(
    segments,
    sections_map: dict,
    materials_map: dict,
    L_clear: float,
    L_total: float,
    ri: float,
    rj: float,
    distances,
    w_vectors_local,
    n_gp: int = 12,
    flex_i: float = 0.0,
    flex_j: float = 0.0,
):
    """Compute FEF + rigid-zone end forces for piecewise-linear distributed loads.

    Matches `element_library.get_varying_fef_via_integration()` return signature:
    `(fef_local, F_ri, M_ri_cent, F_rj, M_rj_cent)`.
    """
    fef_local = np.zeros(12, dtype=float)
    F_ri = np.zeros(3, dtype=float)
    M_ri_cent = np.zeros(3, dtype=float)
    F_rj = np.zeros(3, dtype=float)
    M_rj_cent = np.zeros(3, dtype=float)

    L_clear = float(L_clear)
    L_total = float(L_total)
    ri = float(ri)
    rj = float(rj)
    rj_start = L_total - rj

    clear_intervals = []
    for i in range(len(distances) - 1):
        xA = float(distances[i])
        xB = float(distances[i + 1])
        if xB - xA <= 1e-12:
            continue
        wA = np.asarray(w_vectors_local[i], dtype=float)
        wB = np.asarray(w_vectors_local[i + 1], dtype=float)

        # Clip to [0, ri], [ri, rj_start], [rj_start, L_total]
        bps = sorted({xA, xB, *(b for b in (ri, rj_start) if xA + 1e-12 < b < xB - 1e-12)})
        for j in range(len(bps) - 1):
            sa, sb = bps[j], bps[j + 1]
            L_sub = sb - sa
            if L_sub <= 1e-12:
                continue
            ta = (sa - xA) / (xB - xA)
            tb = (sb - xA) / (xB - xA)
            wa = wA + ta * (wB - wA)
            wb = wA + tb * (wB - wA)
            mid = 0.5 * (sa + sb)

            if mid <= ri + 1e-12:
                F_rect = wa * L_sub
                F_tri = 0.5 * (wb - wa) * L_sub
                F_ri += F_rect + F_tri
                M_ri_cent += np.cross(np.array([sa + 0.5 * L_sub, 0.0, 0.0]), F_rect)
                M_ri_cent += np.cross(np.array([sa + (2.0 / 3.0) * L_sub, 0.0, 0.0]), F_tri)
            elif mid >= rj_start - 1e-12:
                F_rect = wa * L_sub
                F_tri = 0.5 * (wb - wa) * L_sub
                F_rj += F_rect + F_tri
                arm_rect = -(L_total - (sa + 0.5 * L_sub))
                arm_tri = -(L_total - (sa + (2.0 / 3.0) * L_sub))
                M_rj_cent += np.cross(np.array([arm_rect, 0.0, 0.0]), F_rect)
                M_rj_cent += np.cross(np.array([arm_tri, 0.0, 0.0]), F_tri)
            else:
                clear_intervals.append((sa - ri, sb - ri, wa, wb))

    if not clear_intervals or L_clear <= 1e-12:
        return fef_local, F_ri, M_ri_cent, F_rj, M_rj_cent

    bundle = compute_nonprismatic_flexibility_and_stiffness(
        segments, sections_map, materials_map, L_clear,
        ri=0.0, rj=0.0, n_gp=n_gp, flex_i=flex_i, flex_j=flex_j,
    )
    resolved = bundle["resolved"]
    pts, wts = _get_gauss_rule(n_gp)
    invL = 1.0 / L_clear

    # Primary reactions from all clear-span trapezoidal load intervals
    f0 = np.zeros(12, dtype=float)
    for xA, xB, wA, wB in clear_intervals:
        L_sub = xB - xA
        F_rect = wA * L_sub
        F_tri = 0.5 * (wB - wA) * L_sub
        c_rect = xA + 0.5 * L_sub
        c_tri = xA + (2.0 / 3.0) * L_sub

        F_tot = F_rect + F_tri
        My_about_i_y = F_rect[1] * c_rect + F_tri[1] * c_tri
        My_about_i_z = F_rect[2] * c_rect + F_tri[2] * c_tri

        f0[0] -= F_tot[0]
        f0[7] -= My_about_i_y * invL
        f0[1] -= F_tot[1] - My_about_i_y * invL
        f0[8] -= My_about_i_z * invL
        f0[2] -= F_tot[2] - My_about_i_z * invL

    load_bps = {0.0, L_clear}
    for xA, xB, _, _ in clear_intervals:
        load_bps.add(xA)
        load_bps.add(xB)

    v0_ax = 0.0
    v0_tor = 0.0
    v0_z = np.zeros(2, dtype=float)
    v0_y = np.zeros(2, dtype=float)

    def _primary_internal_at(x: float):
        """Exact primary internal forces (N0, Vy0, Mz0, Vz0, My0) at x in [0, L_clear]."""
        cum_F = np.zeros(3, dtype=float)
        cum_Mx = np.zeros(3, dtype=float)  # moment about cut x from load left of x
        for xA, xB, wA, wB in clear_intervals:
            if x <= xA:
                continue
            x_end = min(x, xB)
            dx = x_end - xA
            if dx <= 1e-15:
                continue
            L_sub = xB - xA
            w_end = wA + (wB - wA) * (dx / L_sub)
            f_rect = wA * dx
            f_tri = 0.5 * (w_end - wA) * dx
            arm_rect = (x - xA) - 0.5 * dx
            arm_tri = (x - xA) - (2.0 / 3.0) * dx
            cum_F += f_rect + f_tri
            cum_Mx += f_rect * arm_rect + f_tri * arm_tri

        N0 = -f0[0] - cum_F[0]
        Vy0 = f0[1] + cum_F[1]
        Mz0 = f0[1] * x + cum_Mx[1]
        Vz0 = f0[2] + cum_F[2]
        My0 = -f0[2] * x - cum_Mx[2]
        return N0, Vy0, Mz0, Vz0, My0

    for item in resolved:
        x0, x1, seg_len = item["x0"], item["x1"], item["length"]
        if seg_len <= 1e-12:
            continue
        seg = item["segment"]
        pi, mi, pj, mj = _resolve_seg_end_dicts(seg, sections_map, materials_map)
        ei33_var = _seg_field(seg, "ei33_variation", "Linear")
        ei22_var = _seg_field(seg, "ei22_variation", "Linear")

        sub_bps = sorted({x0, x1, *(b for b in load_bps if x0 + 1e-12 < b < x1 - 1e-12)})
        for k in range(len(sub_bps) - 1):
            sa, sb = sub_bps[k], sub_bps[k + 1]
            sub_len = sb - sa
            if sub_len <= 1e-12:
                continue
            half_len = 0.5 * sub_len
            mid_x = 0.5 * (sa + sb)

            for pt, wt in zip(pts, wts):
                x = mid_x + half_len * float(pt)
                w = half_len * float(wt)
                s = (x - x0) / seg_len
                xi = x * invL

                props = interpolate_section_properties(pi, mi, pj, mj, s, ei33_var, ei22_var)
                EA = props["EA"]
                EI33 = props["EI33"]
                EI22 = props["EI22"]
                GAs2 = props["GAs2"]
                GAs3 = props["GAs3"]

                N0, Vy0, Mz0, Vz0, My0 = _primary_internal_at(x)
                v0_ax += w * (N0 / EA)

                m_i = -(1.0 - xi)
                m_j = xi

                sh_z = (invL * Vy0 / GAs2) if GAs2 > 0.0 else 0.0
                v0_z[0] += w * (m_i * Mz0 / EI33 + sh_z)
                v0_z[1] += w * (m_j * Mz0 / EI33 + sh_z)

                sh_y = (-invL * Vz0 / GAs3) if GAs3 > 0.0 else 0.0
                v0_y[0] += w * (m_i * My0 / EI22 + sh_y)
                v0_y[1] += w * (m_j * My0 / EI22 + sh_y)

    fef_local = _solve_fef_from_virtual_work(bundle, L_clear, f0, v0_ax, v0_tor, v0_z, v0_y)
    return fef_local, F_ri, M_ri_cent, F_rj, M_rj_cent


def compute_nonprismatic_self_weight_profile(
    segments,
    sections_map: dict,
    materials_map: dict,
    L_clear: float,
    L_total: float,
    ri: float,
    rj: float,
    end_off_i: float | None = None,
    end_off_j: float | None = None,
) -> tuple[list[float], list[float]]:
    """Return (distances, w_per_len_N_per_m) over [0, L_total] for self-weight.

    End-offset zones [0, eo_i] and [L_total - eo_j, L_total] carry constant outer end
    sections; segments along [eo_i, L_total - eo_j] vary linearly between segment end weights.
    Repeated distance entries represent step jumps between adjacent segments.
    """
    L_total = float(L_total)
    eo_i = max(0.0, float(ri if end_off_i is None else end_off_i))
    eo_j = max(0.0, float(rj if end_off_j is None else end_off_j))
    L_np = L_total - eo_i - eo_j if (end_off_i is not None or end_off_j is not None) else float(L_clear)
    resolved = resolve_segments(segments, L_np)

    distances = []
    weights = []

    p0, m0, _, _ = _resolve_seg_end_dicts(resolved[0]["segment"], sections_map, materials_map)
    w_outer_i = interpolate_section_properties(p0, m0, p0, m0, 0.0)["weight_per_len"]
    if eo_i > 1e-12:
        distances.extend([0.0, eo_i])
        weights.extend([w_outer_i, w_outer_i])

    for item in resolved:
        seg = item["segment"]
        pi, mi, pj, mj = _resolve_seg_end_dicts(seg, sections_map, materials_map)
        w_i = interpolate_section_properties(pi, mi, pj, mj, 0.0)["weight_per_len"]
        w_j = interpolate_section_properties(pi, mi, pj, mj, 1.0)["weight_per_len"]
        distances.extend([eo_i + item["x0"], eo_i + item["x1"]])
        weights.extend([w_i, w_j])

    _, _, p1, m1 = _resolve_seg_end_dicts(resolved[-1]["segment"], sections_map, materials_map)
    w_outer_j = interpolate_section_properties(p1, m1, p1, m1, 1.0)["weight_per_len"]
    if eo_j > 1e-12:
        distances.extend([L_total - eo_j, L_total])
        weights.extend([w_outer_j, w_outer_j])

    return distances, weights


def compute_nonprismatic_lumped_mass(
    segments,
    sections_map: dict,
    materials_map: dict,
    L_clear: float,
    L_total: float,
    ri: float,
    rj: float,
    end_off_i: float | None = None,
    end_off_j: float | None = None,
) -> tuple[float, float]:
    """Return (m_i, m_j) in kg by static-moment lumping of varying mass/length over [0, L_total]."""
    L_total = float(L_total)
    eo_i = max(0.0, float(ri if end_off_i is None else end_off_i))
    eo_j = max(0.0, float(rj if end_off_j is None else end_off_j))
    L_np = L_total - eo_i - eo_j if (end_off_i is not None or end_off_j is not None) else float(L_clear)
    resolved = resolve_segments(segments, L_np)

    intervals = []
    p0, m0, _, _ = _resolve_seg_end_dicts(resolved[0]["segment"], sections_map, materials_map)
    mu_outer_i = interpolate_section_properties(p0, m0, p0, m0, 0.0)["mass_per_len"]
    if eo_i > 1e-12:
        intervals.append((0.0, eo_i, mu_outer_i, mu_outer_i))

    for item in resolved:
        seg = item["segment"]
        pi, mi, pj, mj = _resolve_seg_end_dicts(seg, sections_map, materials_map)
        mu_i = interpolate_section_properties(pi, mi, pj, mj, 0.0)["mass_per_len"]
        mu_j = interpolate_section_properties(pi, mi, pj, mj, 1.0)["mass_per_len"]
        intervals.append((eo_i + item["x0"], eo_i + item["x1"], mu_i, mu_j))

    _, _, p1, m1 = _resolve_seg_end_dicts(resolved[-1]["segment"], sections_map, materials_map)
    mu_outer_j = interpolate_section_properties(p1, m1, p1, m1, 1.0)["mass_per_len"]
    if eo_j > 1e-12:
        intervals.append((L_total - eo_j, L_total, mu_outer_j, mu_outer_j))

    m_tot = 0.0
    moment_about_i = 0.0
    for x0, x1, mu0, mu1 in intervals:
        seg_len = x1 - x0
        if seg_len <= 1e-12:
            continue
        m_rect = mu0 * seg_len
        m_tri = 0.5 * (mu1 - mu0) * seg_len
        m_tot += m_rect + m_tri
        moment_about_i += m_rect * (x0 + 0.5 * seg_len) + m_tri * (x0 + (2.0 / 3.0) * seg_len)

    m_j = (moment_about_i / L_total) if L_total > 1e-12 else 0.5 * m_tot
    m_i = m_tot - m_j
    return m_i, m_j
