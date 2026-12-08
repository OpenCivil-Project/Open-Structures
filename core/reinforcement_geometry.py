"""Shared reinforcement drawings in centred section-local (2, 3) metres.

Hoop paths are closed centreline polygons. Cross-ties are straight schematic
segments; hook shapes and anchorage details are not stored by the section data.
This module is independent of Qt and does not calculate confinement properties.
"""
from __future__ import annotations

import math

from core.mander_model import bar_area_m2, effective_leg_count


def _get(record, name, default=None):
    return record.get(name, default) if isinstance(record, dict) else getattr(record, name, default)


def rectangular_covers(record, *, opensees=True):
    """Outside-tie covers measured normal to the ±local2 and ±local3 faces."""
    c2 = _get(record, "clear_cover", 0.)
    override = _get(record, "clear_cover_local3") if opensees else None
    covers = (c2, c2 if override is None else override)
    if any(isinstance(c, bool) or not isinstance(c, (float, int)) or
           not math.isfinite(c) or c < 0 for c in covers):
        raise ValueError("Rectangular clear covers must be finite, nonnegative distances in metres")
    return covers


def _count(value):
    if isinstance(value, bool):
        raise ValueError("bar/leg counts must be integers >= 2")
    number = float(value)
    if not math.isfinite(number) or not number.is_integer() or number < 2:
        raise ValueError("bar/leg counts must be integers >= 2")
    return int(number)


def longitudinal_bar_gaps(gaps, count, span=None, diameter=0.0, *, axis):
    """Validate optional centre-to-centre gaps for one pair of faces."""
    if not isinstance(gaps, (list, tuple)):
        raise ValueError(f"Local {axis} bar gaps must be a list of lengths")
    if not gaps:
        return ()
    if len(gaps) != _count(count) - 1:
        raise ValueError(f"Local {axis} needs one bar gap per space between bars (including corners)")
    if any(isinstance(gap, bool) or not isinstance(gap, (int, float))
           or not math.isfinite(gap) or gap <= 0.0 or gap < diameter for gap in gaps):
        raise ValueError(f"Local {axis} bar gaps must be positive, finite and at least the bar diameter")
    total = math.fsum(gaps)
    if span is not None and not math.isclose(total, span, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError(f"Local {axis} bar gaps total {total:.9g} m; corner bar centres are {span:.9g} m apart")
    return tuple(gaps)


def longitudinal_bar_stations(start, end, count, gaps, diameter, *, axis):
    """Local bar centres along a face with fixed corner positions."""
    gaps = longitudinal_bar_gaps(gaps, count, end - start, diameter, axis=axis)
    if not gaps:
        return [start + (end - start) * i / (count - 1) for i in range(count)]
    return [start, *(start + math.fsum(gaps[:i]) for i in range(1, len(gaps))), end]


def uses_longitudinal_bar_gaps(reinforcement):
    """Treat malformed stored values as explicit so that validation rejects them."""
    return any(_get(reinforcement, f"long_bar_gaps_local{axis}", []) not in ([], ()) for axis in (2, 3))


def opensees_rectangular_bar_stations(b, h, reinforcement, tie_diameter, long_diameter):
    """OpenSees rectangular bar lines, with local 2 along b and local 3 along h."""
    c2, c3 = rectangular_covers(reinforcement)
    n2 = _count(_get(reinforcement, "num_bars_2dir"))
    n3 = _count(_get(reinforcement, "num_bars_3dir"))
    eff2, eff3 = c2 + tie_diameter + long_diameter / 2, c3 + tie_diameter + long_diameter / 2
    y0, y1, z0, z1 = -b / 2 + eff2, b / 2 - eff2, -h / 2 + eff3, h / 2 - eff3
    if y1 <= y0 or z1 <= z0:
        raise ValueError("cover leaves no room for longitudinal bars")
    return (longitudinal_bar_stations(y0, y1, n2, _get(reinforcement, "long_bar_gaps_local2", ()),
                                      long_diameter, axis=2),
            longitudinal_bar_stations(z0, z1, n3, _get(reinforcement, "long_bar_gaps_local3", ()),
                                      long_diameter, axis=3))


def rectangular_octagonal_paths(bc, hc, horizontal_count, vertical_count):
    """RO paths from the core lower-left, shared with independent calculators.

    The octagon reaches second and penultimate face stations. Three bars on a
    face collapse consecutive vertices; three on both faces give a diamond.
    """
    nx, ny = _count(horizontal_count), _count(vertical_count)
    if nx < 3 or ny < 3:
        raise ValueError("rectangular + octagonal ties require at least 3 longitudinal bars per face")
    dx, dy = bc / (nx - 1), hc / (ny - 1)
    outer = [[0.0, 0.0], [bc, 0.0], [bc, hc], [0.0, hc]]
    octagon = [[dx, 0.0], [bc - dx, 0.0], [bc, dy], [bc, hc - dy],
               [bc - dx, hc], [dx, hc], [0.0, hc - dy], [0.0, dy]]
    octagon = [p for i, p in enumerate(octagon) if p != octagon[i - 1]]
    return [outer, octagon]


def _diameter(bar_id, lookup):
    value = (lookup or {}).get(bar_id)
    if value is None:
        value = math.sqrt(4.0 * bar_area_m2(bar_id) / math.pi)
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("a valid bar diameter is needed to locate tie centrelines")
    return value


def _closed(points):
    points = [list(point) for point in points]
    if points[0] != points[-1]:
        points.append(list(points[0]))
    return points


def _validate_polygon(points, span):
    """Reject degenerate/self-crossing drawings without imposing solver rules."""
    tolerance = 1e-10 * span
    edges = list(zip(points, points[1:] + points[:1]))
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in edges)
    if abs(area) <= tolerance * tolerance:
        raise ValueError("hoop path must enclose a nonzero area")
    def orientation(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    for i, (a, b) in enumerate(edges):
        if math.hypot(b[0] - a[0], b[1] - a[1]) <= tolerance:
            raise ValueError("hoop contains a zero-length segment")
        for j in range(i + 1, len(edges)):
            if j == i + 1 or (i == 0 and j == len(edges) - 1):
                continue
            c, d = edges[j]
            if (orientation(a, b, c) * orientation(a, b, d) <= 0 and
                    orientation(c, d, a) * orientation(c, d, b) <= 0 and
                    max(min(a[0], b[0]), min(c[0], d[0])) <= min(max(a[0], b[0]), max(c[0], d[0])) and
                    max(min(a[1], b[1]), min(c[1], d[1])) <= min(max(a[1], b[1]), max(c[1], d[1]))):
                raise ValueError("hoop path must not cross itself")


def _support_stations(bars, legs, explicit):
    bars, legs = _count(bars), _count(legs)
    if explicit:
        indices = []
        for value in explicit:
            if isinstance(value, bool):
                raise ValueError("invalid support station")
            number = float(value)
            if not math.isfinite(number) or not number.is_integer() or not 0 <= number < bars:
                raise ValueError("invalid support station")
            indices.append(int(number))
        indices.sort()
        if (len(set(indices)) != legs or len(indices) != legs or
                indices[0] != 0 or indices[-1] != bars - 1):
            raise ValueError("support stations do not locate the declared tie legs")
    else:
        if bars < legs or (bars - 1) % (legs - 1):
            raise ValueError("bar and leg counts do not locate uniform tie supports")
        indices = list(range(0, bars, (bars - 1) // (legs - 1)))
    return [index / (bars - 1) for index in indices[1:-1]]


RJ_LAYOUT = "rect_j_hooks"
OPEN_TIE_LAYOUT = "rect_volumetric_open"
OPEN_TIE_NOTE = ("Open or unreviewed cage: report the effective steel legs in each direction. "
                 "Modified Kent-Park uses their volume; hook anchorage and tie paths are unspecified. "
                 "An Unconfined core is also available.")
RJ_NOTE = ("RJ: one perimeter hoop and open, full-span crosstie shanks at the specified "
           "opposite face bars. Modified Kent–Park uses their geometric steel volume. "
           "Hook returns are not closed hoops; bend lengths, weld strength and anchorage "
           "effectiveness are not modeled.")


def j_hook_stations(nx, ny, legs_x, legs_y, supported_x, supported_y, hoop_paths):
    """Interior shank locations; face lists must be explicit even for a single span."""
    if hoop_paths:
        raise ValueError("RJ uses one perimeter hoop; custom closed hoop polygons cannot describe open J-hooks")
    if not supported_x or not supported_y:
        raise ValueError("RJ requires documented supported face-bar indices in both directions")
    x = _support_stations(nx, legs_x, supported_x)
    y = _support_stations(ny, legs_y, supported_y)
    if not (x or y):
        raise ValueError("RJ needs at least one documented open crosstie")
    return x, y


def hoop_paths_span_core(paths, bc, hc, tolerance=0.01):
    """True when explicit hoops reach every edge of the bc x hc core.

    Hoop coordinates are fixed metres from the core lower-left corner, so they
    stop matching after the section is resized. Ties in a valid set always touch
    all four core edges (outer hoop, or overlapping hoops whose union does).
    """
    try:
        points = [p for path in paths for p in path]
        if not points:
            return True
        xs, ys = [float(p[0]) for p in points], [float(p[1]) for p in points]
        tx, ty = max(tolerance * bc, 1e-4), max(tolerance * hc, 1e-4)
        return (min(xs) <= tx and max(xs) >= bc - tx and
                min(ys) <= ty and max(ys) >= hc - ty)
    except (TypeError, ValueError, IndexError):
        return True


STALE_HOOPS_NOTE = ("Stored hoop coordinates do not span the core (section resized?). "
                    "Re-enter them in Advanced tie geometry.")


def section_tie_geometry(shape, reinforcement, dia_lookup=None, *, opensees=True, confinement_model=None):
    """Return JSON-safe hoop paths, open cross-ties, layout and a display note.

    Explicit paths describe ALL hoops and use core-lower-left coordinates.
    Ordinary layouts use the same support/count convention as the section.
    Undefined geometry is reported instead of inventing overlapping hoops or
    cross-tie stations. Invalid/incomplete editor inputs never raise to Qt.
    """
    layout = _get(reinforcement, "tie_layout", "rect") or "rect"
    result = {"paths": [], "segments": [], "layout": layout, "note": "", "custom": False,
              "stale": False, "ignored_paths": False}
    if reinforcement is None or _get(reinforcement, "design_type", "column") != "column":
        return result
    try:
        cover = float(_get(reinforcement, "clear_cover", 0.0))
        if not math.isfinite(cover) or cover < 0:
            raise ValueError("clear cover must be finite and nonnegative")
        td = _diameter(_get(reinforcement, "tie_bar_size", ""), dia_lookup)
        stype = _get(shape, "type")
        if stype in ("circular", "octagonal"):
            radius = float(_get(shape, "d")) / 2 - cover - td / 2
            if not math.isfinite(radius) or radius <= 0:
                raise ValueError("cover and tie diameter leave no core")
            result["layout"] = "spiral" if _get(reinforcement, "confinement_type") == "spiral" else "hoop"
            result["paths"] = [_closed([[radius * math.cos(2 * math.pi * i / 96),
                                         radius * math.sin(2 * math.pi * i / 96)] for i in range(96)])]
            return result
        if stype != "rectangular":
            return result
        c2, c3 = rectangular_covers(reinforcement, opensees=opensees)
        bc = float(_get(shape, "b")) - 2 * c2 - td
        hc = float(_get(shape, "h")) - 2 * c3 - td
        if not all(math.isfinite(v) and v > 0 for v in (bc, hc)):
            raise ValueError("cover and tie diameter leave no core")
        if layout == OPEN_TIE_LAYOUT:
            result["note"] = OPEN_TIE_NOTE
            return result
        outer = [[0.0, 0.0], [bc, 0.0], [bc, hc], [0.0, hc]]
        raw_paths = _get(reinforcement, "tie_paths", [])
        if confinement_model == "Mander" and layout != RJ_LAYOUT and raw_paths:
            # Mander uses layout and counts only; stored hoop coordinates may be
            # leftovers from another confinement model, so they are not drawn.
            result["ignored_paths"] = True
            raw_paths = []
        custom = opensees and uses_longitudinal_bar_gaps(reinforcement)
        if custom:
            ld = _diameter(_get(reinforcement, "long_bar_size", ""), dia_lookup)
            along2, along3 = opensees_rectangular_bar_stations(
                float(_get(shape, "b")), float(_get(shape, "h")), reinforcement, td, ld)
        if opensees and layout == RJ_LAYOUT:
            result["paths"] = [_closed([[x - bc/2, y - hc/2] for x, y in outer])]
            try:
                sx, sy = j_hook_stations(
                    _get(reinforcement, "num_bars_3dir"), _get(reinforcement, "num_bars_2dir"),
                    _get(reinforcement, "num_ties_3dir"), _get(reinforcement, "num_ties_2dir"),
                    _get(reinforcement, "tie_supported_x"), _get(reinforcement, "tie_supported_y"), raw_paths)
                ld = _diameter(_get(reinforcement, "long_bar_size", ""), dia_lookup)
                for f in sx:
                    y = along3[round(f * (len(along3) - 1))] if custom else (f - .5) * (hc - td - ld)
                    result["segments"].append([[-bc/2, y], [bc/2, y]])
                for f in sy:
                    x = along2[round(f * (len(along2) - 1))] if custom else (f - .5) * (bc - td - ld)
                    result["segments"].append([[x, -hc/2], [x, hc/2]])
                result["note"] = RJ_NOTE
            except ValueError as exc:
                result["note"] = str(exc)
            return result
        if raw_paths:
            paths = []
            for raw in raw_paths:
                if not isinstance(raw, (list, tuple)) or len(raw) < 3:
                    raise ValueError("custom hoop paths need at least three points")
                if any(not isinstance(p, (list, tuple)) or len(p) != 2 for p in raw):
                    raise ValueError("custom hoop paths need coordinate pairs")
                if any(isinstance(value, bool) for point in raw for value in point):
                    raise ValueError("custom hoop coordinates must be numbers")
                points = [[float(p[0]), float(p[1])] for p in raw]
                if points and points[0] == points[-1]:
                    points.pop()
                if (len({tuple(p) for p in points}) != len(points) or len(points) < 3 or
                        not all(math.isfinite(x) and math.isfinite(y) and
                                -1e-10 <= x <= bc + 1e-10 and -1e-10 <= y <= hc + 1e-10
                                for x, y in points)):
                    raise ValueError("custom hoop paths need valid points within the core")
                _validate_polygon(points, max(bc, hc))
                paths.append(points)
            result["custom"] = True
            result["note"] = "Explicit hoop centrelines."
            if not hoop_paths_span_core(paths, bc, hc):
                result["stale"] = True
                result["note"] = STALE_HOOPS_NOTE
        elif layout == "rect_octagonal" and custom:
            paths = [outer]
            result["note"] = "RO with custom bar gaps needs explicit hoop paths for the OpenSees confinement model."
        elif layout == "rect_octagonal":
            try:
                paths = rectangular_octagonal_paths(
                    bc, hc, _get(reinforcement, "num_bars_2dir" if opensees else "num_bars_3dir", 0),
                    _get(reinforcement, "num_bars_3dir" if opensees else "num_bars_2dir", 0))
            except ValueError:
                paths = [outer]
                result["note"] = "RO needs at least three longitudinal bars per face; only the outer hoop is shown."
        else:
            paths = [outer]
            if layout == "rect_interlocking":
                result["note"] = ("Mander uses layout and counts; RI is drawn as the outer hoop only."
                                  if confinement_model == "Mander" else
                                  "RI hoop paths are undefined; only the outer perimeter is shown.")
            elif layout != "rect":
                result["note"] = "This tie layout is undefined; only the outer perimeter is shown."
        result["paths"] = [_closed([[x - bc / 2, y - hc / 2] for x, y in path]) for path in paths]
        if raw_paths or layout != "rect":
            return result

        # Two outer legs already belong to the hoop. Additional legs terminate
        # at the tie centreline and pass through their supported face stations.
        # OS: x stations run vertically (bars3); y stations horizontally (bars2).
        directions = (("x", "3dir" if opensees else "2dir", True),
                      ("y", "2dir" if opensees else "3dir", False))
        incomplete = False
        for axis, face, horizontal in directions:
            legs = _get(reinforcement, "num_ties_" + ("3dir" if axis == "x" else "2dir"), 0)
            try:
                count = round(effective_leg_count(legs)) if opensees else _count(legs)
                if count == 2:
                    continue
                fractions = _support_stations(_get(reinforcement, "num_bars_" + face, 0), count,
                                              _get(reinforcement, "tie_supported_" + axis, []))
                ld = _diameter(_get(reinforcement, "long_bar_size", ""), dia_lookup)
                span = (hc if horizontal else bc) - td - ld
                if span <= 0:
                    raise ValueError("no longitudinal bar span")
                for fraction in fractions:
                    if custom:
                        stations = along3 if horizontal else along2
                        station = stations[round(fraction * (len(stations) - 1))]
                    else:
                        station = (fraction - 0.5) * span
                    result["segments"].append([[-bc / 2, station], [bc / 2, station]] if horizontal else
                                              [[station, -hc / 2], [station, hc / 2]])
            except (TypeError, ValueError, OverflowError):
                incomplete = True
        notes = []
        if opensees and any(float(_get(reinforcement, "num_ties_" + direction, 0)) % 1
                            for direction in ("3dir", "2dir")):
            notes.append("Effective steel legs use nearest-integer support stations in this schematic.")
        if result["segments"]:
            notes.append("Cross-ties are schematic straight centrelines; hooks and anchorage are not defined.")
        if incomplete:
            notes.append("Some cross-tie positions are undefined; specify compatible bar/leg counts or supported bars.")
        result["note"] = " ".join(notes)
    except (TypeError, ValueError, IndexError, OverflowError):
        result["paths"] = []
        result["segments"] = []
        result["note"] = "Tie geometry is incomplete or invalid."
        result["custom"] = False
    return result
