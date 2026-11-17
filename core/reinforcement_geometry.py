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


def _count(value):
    if isinstance(value, bool):
        raise ValueError("bar/leg counts must be integers >= 2")
    number = float(value)
    if not math.isfinite(number) or not number.is_integer() or number < 2:
        raise ValueError("bar/leg counts must be integers >= 2")
    return int(number)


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


def section_tie_geometry(shape, reinforcement, dia_lookup=None, *, opensees=True):
    """Return JSON-safe hoop paths, open cross-ties, layout and a display note.

    Explicit paths describe ALL hoops and use core-lower-left coordinates.
    Ordinary layouts use the same support/count convention as the section.
    Undefined geometry is reported instead of inventing overlapping hoops or
    cross-tie stations. Invalid/incomplete editor inputs never raise to Qt.
    """
    layout = _get(reinforcement, "tie_layout", "rect") or "rect"
    result = {"paths": [], "segments": [], "layout": layout, "note": "", "custom": False}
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
        bc = float(_get(shape, "b")) - 2 * cover - td
        hc = float(_get(shape, "h")) - 2 * cover - td
        if not all(math.isfinite(v) and v > 0 for v in (bc, hc)):
            raise ValueError("cover and tie diameter leave no core")
        outer = [[0.0, 0.0], [bc, 0.0], [bc, hc], [0.0, hc]]
        raw_paths = _get(reinforcement, "tie_paths", [])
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
                result["note"] = "RI hoop paths are undefined; only the outer perimeter is shown."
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
