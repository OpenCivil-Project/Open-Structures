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
    """Sample (coords_yz, (y_shift, z_shift)) at axial coordinate `x_total` in [0, L_total]."""
    if not getattr(np_sec, "segments", None):
        return [], (0.0, 0.0)
    ri = max(0.0, float(end_off_i) * float(rz_factor))
    rj = max(0.0, float(end_off_j) * float(rz_factor))
    if ri + rj >= L_total and L_total > 1e-9:
        scale = (L_total / (ri + rj)) * 0.99
        ri *= scale
        rj *= scale
    L_clear = max(L_total - ri - rj, 1e-9)

    first_sec = sections_map.get(np_sec.segments[0].start_section)
    last_sec = sections_map.get(np_sec.segments[-1].end_section)
    if first_sec is None or last_sec is None:
        return [], (0.0, 0.0)

    if x_total <= ri + 1e-12:
        bbox = first_sec.get_bbox_offsets()
        return first_sec.get_shape_coords(), get_cardinal_offset_from_bbox(cardinal_point, *bbox)
    if x_total >= L_total - rj - 1e-12:
        bbox = last_sec.get_bbox_offsets()
        return last_sec.get_shape_coords(), get_cardinal_offset_from_bbox(cardinal_point, *bbox)

    x_clear = min(max(0.0, x_total - ri), L_clear)
    resolved = resolve_segments(np_sec.segments, L_clear)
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
