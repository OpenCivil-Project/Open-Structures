"""Display-only geometry for the planned OpenSees section overlay.

The planner owns integration locations and mesh policy. This module only maps
that geometry to world coordinates; it never creates solver objects.
"""

import math

import numpy as np


OVERLAY_COLORS = {
    "stations": (0.03, 0.43, 0.53, 1.0),
    "radau": (0.39, 0.30, 0.57, 1.0),
    "core": (0.25, 0.44, 0.47, 0.84),
    "cover": (0.56, 0.45, 0.31, 0.88),
    "rebar": (0.48, 0.25, 0.39, 1.0),
    "regions": (0.68, 0.40, 0.12, 0.94),
    "depth": (0.12, 0.32, 0.56, 1.0),
    "strip": (0.13, 0.41, 0.25, 1.0),
    "control": (0.63, 0.20, 0.15, 1.0),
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
    """Return GL mesh layers and world anchors for the painter's annotations."""
    layers, annotations = [], []
    stations = frame.get("stations") or []
    axes = np.asarray(frame["axes"], dtype=float)
    preview = frame.get("preview") or {}
    geometry = preview.get("reinforcement_geometry") or {}
    outline = np.asarray(geometry.get("outline") or frame.get("outline") or [], dtype=float)
    detailed = bool(frame.get("detailed") and preview.get("fibers"))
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
    planes = {tuple(np.round(s["origin"], 12)): s for s in stations}
    centers = [s["origin"] for s in planes.values()]
    if centers:
        colors = [OVERLAY_COLORS["radau" if s.get("family") == "Radau" else "stations"] for s in planes.values()]
        layers.append({"kind": "points", "positions": np.asarray(centers),
                       "color": np.asarray(colors), "size": 5})
        for center, color in zip(centers, colors):
            ring(center, color)

    for region in frame.get("hinge_regions") or []:
        a, b = np.asarray(region["root"]), np.asarray(region["quadrature_boundary"])
        if len(outline) >= 3:
            offsets = outline[:, :1] * axes[1] + outline[:, 1:2] * axes[2]
            # A bracket alongside the member, not an extra section plane.
            # End ticks mark the limits of 4*Lp; neither tick is a station.
            width = float(np.ptp(outline[:, 1]))
            face = np.isclose(outline[:, 1], max(outline[:, 1]), rtol=0, atol=width*1e-7)
            side = offsets[face].mean(axis=0) + .13 * width * axes[2]
            tick = .09 * width * axes[2]
            lines([a+side-tick, a+side, b+side-tick, b+side], OVERLAY_COLORS["regions"])
            for t in np.arange(12)/12:
                lines([a+side+t*(b-a), a+side+(t+.052)*(b-a)], OVERLAY_COLORS["regions"])
            if detailed and frame.get("integration") == "CantileverRadau":
                annotations.append({"position": (a+b)/2+side, "text": "4 Lp span", "color": OVERLAY_COLORS["regions"]})

    mesh_centers = centers
    if detailed and not centers and frame.get("integration_error"):
        # This is an inspection plane, never a station or a hinge marker.
        mesh_centers = [(np.asarray(frame["origin"]) + np.asarray(frame["end"])) / 2]
        annotations.append({"position": mesh_centers[0], "text": "Section mesh only",
                            "color": OVERLAY_COLORS["core"]})
    if detailed and mesh_centers:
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
            positions = (np.asarray(mesh_centers)[:, None, :] + template[None, :, :]).reshape(-1, 3)
            layers.append({"kind": "lines", "role": "mesh", "positions": positions,
                           "color": np.tile(template_colors, (len(mesh_centers), 1)), "width": 1.4})

        width = float(np.ptp(outline, axis=0).max()) if len(outline) else .25
        arrow_length = max(width * .4, min(float(frame["length"]) * .12, .3))
        boundary = outline[:, :1] * axes[1] + outline[:, 1:2] * axes[2] if len(outline) else np.zeros((1, 3))
        # Put the direction callout on a section away from the support when possible.
        midpoint = (np.asarray(frame["origin"]) + np.asarray(frame["end"])) / 2
        center = min((np.asarray(c) for c in mesh_centers), key=lambda c: np.linalg.norm(c-midpoint))
        # Only the outline corners are needed for screen-space annotation clearance.
        section_yz = boundary @ axes[1:].T
        y0, z0 = section_yz.min(axis=0)
        y1, z1 = section_yz.max(axis=0)
        corners = np.array([y*axes[1]+z*axes[2] for y,z in ((y0,z0),(y0,z1),(y1,z0),(y1,z1))])
        for key, label, vector, axis_origin in (
            ("depth", "Depth", frame.get("depth_vector"), center),
            ("strip", "Strips", frame.get("strip_vector"), center),
            ("control", "Control", frame.get("control_vector"), frame.get("control_origin")),
        ):
            if vector is None or axis_origin is None:
                continue
            vector = np.asarray(vector, dtype=float)
            axis_origin = np.asarray(axis_origin, dtype=float)
            annotations.append({"position": axis_origin + vector * arrow_length,
                                "anchor": axis_origin, "direction": vector, "axis": key,
                                "text": label, "color": OVERLAY_COLORS[key]})
        for annotation in annotations:
            closest = min((np.asarray(c) for c in mesh_centers),
                          key=lambda c: np.linalg.norm(c-annotation.get("anchor", annotation["position"])))
            annotation["section_corners"] = closest + corners
            annotation["member_ends"] = (frame["origin"], frame["end"])

    if line_positions:
        layers.append({"kind": "lines", "positions": np.asarray(line_positions),
                       "color": np.asarray(line_colors), "width": 1.3})
    # Paint the station outlines and markers over the mesh.
    layers.sort(key=lambda layer: 0 if layer.get("role") == "mesh" else
                {"fill": 0, "lines": 1, "points": 2}[layer["kind"]])
    return layers, annotations


def draw_section_annotations(painter, labels, project, mvp, width, height, panel):
    """Draw section directions at a readable screen size as the camera moves."""
    from PyQt6.QtCore import QPointF, QRect, QRectF, Qt
    from PyQt6.QtGui import QColor, QFontMetricsF, QPen, QPolygonF, QRegion

    if not labels:
        return
    metrics = QFontMetricsF(painter.font())
    viewport = QRectF(3, 3, max(0, width-6), max(0, height-6))
    occupied = [QRectF(panel).adjusted(-3, -3, 3, 3)] if not panel.isEmpty() else []
    toward_eye = np.cross(mvp[0, :3], mvp[1, :3])
    toward_eye /= max(np.linalg.norm(toward_eye), 1e-15)

    def point(p):
        xy = project(*p, mvp, width, height)
        return QPointF(*xy) if xy is not None else None

    def box(points):
        return QPolygonF(points).boundingRect().adjusted(-3, -3, 3, 3)

    def callout(text, tip, direction, obstacles, color):
        tw, th = metrics.horizontalAdvance(text) + 4, metrics.height() + 2
        side = 1 if direction.x() >= 0 else -1
        dx = 5 if side > 0 else -tw-5
        other = -tw-5 if side > 0 else 5
        candidates = ((dx,-th/2), (dx,-th-4), (dx,4), (-tw/2,-th-6),
                      (-tw/2,6), (other,-th-4), (other,4), (other,-th/2))
        for x, y in candidates:
            rect = QRectF(tip.x()+x, tip.y()+y, tw, th)
            if viewport.contains(rect) and not any(rect.intersects(r) for r in (*occupied, *obstacles)):
                painter.fillRect(rect, QColor(255, 255, 255, 235))
                painter.setPen(color)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
                occupied.append(rect)
                return

    painter.save()
    if not panel.isEmpty():
        visible = QRegion(QRect(0, 0, width, height)).subtracted(QRegion(panel))
        painter.setClipRegion(visible, Qt.ClipOperation.IntersectClip)
    for label in labels:
        origin = point(label.get("anchor", label["position"]))
        if origin is None or not viewport.contains(origin):
            continue
        color = QColor.fromRgbF(*label["color"])
        corners = [p for c in label.get("section_corners", ()) if (p := point(c)) is not None]
        obstacles = [box(corners)] if corners else []
        for end in label.get("member_ends", ()):
            if (p := point(end)) is not None:
                obstacles.append(QRectF(p.x()-9, p.y()-9, 18, 18))
        axis = label.get("axis")
        direction = QPointF(1, 0)
        tip = origin
        if axis:
            nominal = point(label["position"])
            if nominal is None:
                continue
            vector = np.asarray(label["direction"])
            facing = float(toward_eye @ vector)
            delta = nominal - origin
            norm = math.hypot(delta.x(), delta.y())
            end_on = abs(facing) > .985 or norm < 1e-6
            if end_on:
                # The circle marks the true out-of-plane direction. Its grey
                # leader is a reference line, never a fabricated in-plane axis.
                direction = QPointF(-.8, .6) if axis == "strip" else QPointF(.8, -.6)
            else:
                direction = delta / norm
            # Annotations attached to a remote control node need no clearance
            # from a section which isn't at that node.
            on_section = corners and box(corners).adjusted(-3,-3,3,3).contains(origin)
            clearance = max((QPointF.dotProduct(p-origin, direction) for p in corners), default=0.) if on_section else 0.
            start = origin + direction * (max(0., clearance) + 5)
            tip = start + direction * (13 if end_on else 30)
            if not viewport.contains(tip) or (not panel.isEmpty() and QRectF(panel).contains(tip)):
                continue
            if end_on or axis == "control":
                painter.setPen(QPen(QColor(110, 119, 126, 160), 1, Qt.PenStyle.DotLine))
                painter.drawLine(origin, tip if end_on else start)
            painter.setPen(QPen(color, 1.5))
            if end_on:
                painter.setBrush(QColor(255,255,255))
                painter.drawEllipse(tip, 4.5, 4.5)
                if facing >= 0:
                    painter.setBrush(color)
                    painter.drawEllipse(tip, 1.3, 1.3)
                else:
                    for flip in (-1, 1):
                        d = QPointF(2.4, flip*2.4)
                        painter.drawLine(tip-d, tip+d)
            else:
                painter.drawLine(start, tip)
                base = tip - direction*7
                side = QPointF(-direction.y(), direction.x())*2.9
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawPolygon(QPolygonF([tip, base+side, base-side]))
        elif corners and label["text"] == "Section mesh only":
            edge = max(corners, key=lambda p: p.x())
            tip = edge + QPointF(15, -10)
            painter.setPen(QPen(color, 1))
            painter.drawLine(edge, tip)
        callout(label["text"], tip, direction, obstacles, color)
    painter.restore()
