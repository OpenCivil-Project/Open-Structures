"""Display-only geometry for the planned OpenSees section overlay.

The planner owns integration locations and mesh policy. This module only maps
that geometry to world coordinates; it never creates solver objects.
"""

import math

import numpy as np


OVERLAY_COLORS = {
    "stations": (0.05, 0.58, 0.70, 1.0),
    "core": (0.03, 0.40, 0.43, 0.90),
    "cover": (0.65, 0.36, 0.08, 0.90),
    "rebar": (0.65, 0.15, 0.53, 1.0),
    "regions": (0.93, 0.43, 0.10, 0.50),
    "depth": (0.14, 0.42, 0.85, 1.0),
    "strip": (0.15, 0.61, 0.24, 1.0),
    "control": (0.90, 0.18, 0.18, 1.0),
}


def arrow_segments(origin, direction, length, head=None):
    """A shaft and four head edges, readable from either viewing plane."""
    origin = np.asarray(origin, dtype=float)
    direction = np.asarray(direction, dtype=float)
    norm = np.linalg.norm(direction)
    if norm < 1e-12 or length <= 0:
        return np.empty((0, 3), dtype=float)
    direction = direction / norm
    reference = np.eye(3)[int(np.argmin(np.abs(direction)))]
    side = np.cross(direction, reference)
    side /= np.linalg.norm(side)
    other = np.cross(direction, side)
    head = float(head if head is not None else length * .24)
    tip = origin + direction * length
    base = tip - direction * head
    result = [origin, tip]
    for perpendicular in (side, other):
        for sign in (-1., 1.):
            result.extend((tip, base + sign * perpendicular * head * .40))
    return np.asarray(result, dtype=float)


def frame_overlay_geometry(frame):
    """Return batched GL layers and world-space arrow labels for one frame."""
    layers, annotations = [], []
    stations = frame.get("stations") or []
    axes = np.asarray(frame["axes"], dtype=float)
    preview = frame.get("preview") or {}
    geometry = preview.get("reinforcement_geometry") or {}
    outline = np.asarray(geometry.get("outline") or frame.get("outline") or [], dtype=float)
    detailed = bool(frame.get("detailed") and preview.get("fibers") and stations)
    line_positions, line_colors = [], []

    def lines(points, color):
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        if len(points):
            line_positions.extend(points)
            line_colors.extend([color] * len(points))

    def ring(center, color):
        if len(outline) < 3:
            return
        points = np.asarray(center) + outline[:, :1] * axes[1] + outline[:, 1:2] * axes[2]
        lines(np.stack((points, np.roll(points, -1, axis=0)), axis=1).reshape(-1, 3), color)

    # Two solver segments can share an integration plane at their common end.
    # Draw that plane once while leaving the planner's station list untouched.
    centers = list({tuple(np.round(s["origin"], 12)): s["origin"] for s in stations}.values())
    if centers:
        layers.append({"kind": "points", "positions": np.asarray(centers),
                       "color": OVERLAY_COLORS["stations"], "size": 4})
        for center in centers:
            ring(center, OVERLAY_COLORS["stations"])

    for region in frame.get("hinge_regions") or []:
        a, b = np.asarray(region["origin"]), np.asarray(region["end"])
        lines([a, b], OVERLAY_COLORS["regions"])
        ring(a, OVERLAY_COLORS["regions"])
        ring(b, OVERLAY_COLORS["regions"])
        if len(outline) >= 3:
            offsets = outline[:, :1] * axes[1] + outline[:, 1:2] * axes[2]
            # A sparse sleeve shows the actual integration-region extent.
            for index in np.linspace(0, len(offsets) - 1, min(4, len(offsets)), dtype=int):
                lines([a + offsets[index], b + offsets[index]], OVERLAY_COLORS["regions"])

    if detailed:
        center = np.asarray(centers[0], dtype=float)
        # Build one wire template and translate it to every integration plane.
        # Shared cell edges are emitted once, avoiding darker doubled lines.
        edges = {}
        for fiber in preview["fibers"]:
            role = fiber.get("role", "cover")
            color = OVERLAY_COLORS.get(role, OVERLAY_COLORS["cover"])
            polygon = np.asarray(fiber.get("polygon") or [], dtype=float)
            if role == "rebar":
                radius = math.sqrt(float(fiber["area"]) / math.pi)
                angle = np.linspace(0., 2. * math.pi, 17)[:-1]
                polygon = np.column_stack((float(fiber["y"]) + radius * np.cos(angle),
                                           float(fiber["z"]) + radius * np.sin(angle)))
            if len(polygon) >= 3:
                points = -polygon[:, :1] * axes[2] + polygon[:, 1:2] * axes[1]
                for a, b in zip(points, np.roll(points, -1, axis=0)):
                    key = tuple(sorted((tuple(np.round(a, 12)), tuple(np.round(b, 12)))))
                    if key[0] != key[1]:
                        edges.setdefault(key, (a, b, color))
        if edges:
            template = np.asarray([[a, b] for a, b, _ in edges.values()]).reshape(-1, 3)
            template_colors = np.repeat(np.asarray([color for _, _, color in edges.values()]), 2, axis=0)
            positions = (np.asarray(centers)[:, None, :] + template[None, :, :]).reshape(-1, 3)
            layers.append({"kind": "lines", "role": "mesh", "positions": positions,
                           "color": np.tile(template_colors, (len(centers), 1)), "width": 1.4})

        width = float(np.ptp(outline, axis=0).max()) if len(outline) else .25
        arrow_length = max(width * .4, min(float(frame["length"]) * .12, .3))
        boundary = outline[:, :1] * axes[1] + outline[:, 1:2] * axes[2] if len(outline) else np.zeros((1, 3))
        for key, label, vector, axis_origin in (
            ("depth", "Depth", frame.get("depth_vector"), center),
            ("strip", "Strips", frame.get("strip_vector"), center),
            ("control", "Control", frame.get("control_vector"), frame.get("control_origin")),
        ):
            if vector is None or axis_origin is None:
                continue
            vector = np.asarray(vector, dtype=float)
            axis_origin = np.asarray(axis_origin, dtype=float)
            if key in ("depth", "strip"):
                axis_origin = axis_origin + vector * (float(np.max(boundary @ vector)) + width * .06)
            segments = arrow_segments(axis_origin, vector, arrow_length)
            lines(segments, OVERLAY_COLORS[key])
            if len(segments):
                annotations.append({"position": segments[1], "text": label,
                                    "color": OVERLAY_COLORS[key]})

    if line_positions:
        layers.append({"kind": "lines", "positions": np.asarray(line_positions),
                       "color": np.asarray(line_colors), "width": 1.3})
    # Mesh first, then the station markers and direction arrows.
    layers.sort(key=lambda layer: 0 if layer.get("role") == "mesh" else
                {"fill": 0, "lines": 1, "points": 2}[layer["kind"]])
    return layers, annotations
