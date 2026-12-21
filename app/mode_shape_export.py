"""Mode shape image capture, title overlay, offscreen fallback rendering, and grid stitching."""

import math
import re
import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF

from app.ui.theme import COLORS, SIZES
from core.solver.linear_static.element_library import get_rotation_matrix
from post.deflection import get_deflected_shape


def format_mode_title(mode_index, period_s=None, freq_hz=None):
    """Format a mode overlay banner title: 'Mode i — T = ... s, f = ... Hz'."""
    idx = int(mode_index)
    if (
        period_s is not None
        and freq_hz is not None
        and math.isfinite(float(period_s))
        and math.isfinite(float(freq_hz))
    ):
        return f"Mode {idx} \u2014 T = {float(period_s):.4f} s, f = {float(freq_hz):.4f} Hz"
    return f"Mode {idx}"


def parse_mode_number(mode_key, fallback=1):
    """Extract integer mode number from keys like 'Mode 1'."""
    match = re.search(r"(\d+)", str(mode_key or ""))
    return int(match.group(1)) if match else int(fallback)


def get_modal_period_map(results):
    """Return {'Mode 1': {'mode': 1, 'T': ..., 'f': ..., 'omega': ...}, ...} from modal results."""
    periods = ((results or {}).get("tables") or {}).get("periods") or []
    mapping = {}
    for row in periods:
        try:
            m = int(row["mode"])
            mapping[f"Mode {m}"] = {
                "mode": m,
                "T": float(row.get("T", float("nan"))),
                "f": float(row.get("f", float("nan"))),
                "omega": float(row.get("omega", float("nan"))),
            }
        except (KeyError, TypeError, ValueError):
            continue
    return mapping


def _project_3d_points(pts, mode):
    """Project (N, 3) global coordinates to 2D display plane (x_2d, y_2d)."""
    pts = np.asarray(pts, dtype=float)
    if mode == "XZ":
        return pts[:, 0], pts[:, 2]
    if mode == "XY":
        return pts[:, 0], pts[:, 1]
    if mode == "YZ":
        return pts[:, 1], pts[:, 2]
    # Clean isometric 3D projection for general 3D frames.
    az = math.radians(35.0)
    el = math.radians(22.0)
    ca, sa = math.cos(az), math.sin(az)
    ce, se = math.cos(el), math.sin(el)
    x_p = ca * pts[:, 0] - sa * pts[:, 1]
    y_p = -se * (sa * pts[:, 0] + ca * pts[:, 1]) + ce * pts[:, 2]
    return x_p, y_p


def _detect_projection_mode(coords):
    """Choose planar 2D elevation if the model lies in a coordinate plane, else 3D isometric."""
    if coords.size == 0:
        return "XZ"
    spans = np.ptp(coords, axis=0)
    tol = 1e-6 * max(float(np.max(spans)), 1.0)
    if spans[1] <= tol and (spans[0] > tol or spans[2] > tol):
        return "XZ"
    if spans[2] <= tol and (spans[0] > tol or spans[1] > tol):
        return "XY"
    if spans[0] <= tol and (spans[1] > tol or spans[2] > tol):
        return "YZ"
    return "ISO"


def _node_disp(displacements, node_id):
    if not displacements:
        return [0.0] * 6
    val = displacements.get(str(node_id))
    if val is None:
        val = displacements.get(node_id)
    if val is None:
        return [0.0] * 6
    arr = [float(v) for v in val]
    if len(arr) < 6:
        arr.extend([0.0] * (6 - len(arr)))
    return arr[:6]


def render_mode_shape_offscreen(
    model,
    displacements,
    scale_factor=1.0,
    show_shadow=True,
    width=1200,
    height=900,
):
    """High-DPI offscreen QImage renderer for deformed mode shapes using cubic-Hermite curves."""
    img = QImage(int(width), int(height), QImage.Format.Format_ARGB32)
    img.fill(QColor(COLORS["bg_panel"]))
    if model is None or not getattr(model, "nodes", None):
        return img

    nodes = model.nodes
    elements = getattr(model, "elements", {}) or {}

    base_coords = np.array([[n.x, n.y, n.z] for n in nodes.values()], dtype=float)
    proj_mode = _detect_projection_mode(base_coords)

    undef_segments = []
    def_polylines = []
    all_pts = [base_coords]

    for el in elements.values():
        ni, nj = el.node_i, el.node_j
        p1 = np.array([ni.x, ni.y, ni.z], dtype=float)
        p2 = np.array([nj.x, nj.y, nj.z], dtype=float)
        undef_segments.append((p1, p2))

        d_i = _node_disp(displacements, ni.id)
        d_j = _node_disp(displacements, nj.id)
        R = get_rotation_matrix(p1, p2, float(getattr(el, "beta_angle", getattr(el, "beta", 0.0)) or 0.0))
        pts_info = get_deflected_shape(
            p1, p2, d_i, d_j, R[0], R[1], R[2],
            scale=float(scale_factor), num_points=21,
        )
        poly = np.array([pt[0] for pt in pts_info], dtype=float)
        def_polylines.append(poly)
        all_pts.append(poly)

    stacked = np.vstack(all_pts)
    px, py = _project_3d_points(stacked, proj_mode)
    xmin, xmax = float(np.min(px)), float(np.max(px))
    ymin, ymax = float(np.min(py)), float(np.max(py))
    span_x = max(xmax - xmin, 1e-3)
    span_y = max(ymax - ymin, 1e-3)

    # Leave extra top clearance for the title banner.
    pad_left = 0.10 * width
    pad_right = 0.10 * width
    pad_top = 0.15 * height
    pad_bottom = 0.10 * height
    avail_w = max(width - pad_left - pad_right, 10.0)
    avail_h = max(height - pad_top - pad_bottom, 10.0)
    pix_scale = min(avail_w / span_x, avail_h / span_y)
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    ox = pad_left + 0.5 * avail_w
    oy = pad_top + 0.5 * avail_h

    def to_screen(pt3):
        x2, y2 = _project_3d_points(np.asarray(pt3, dtype=float).reshape(-1, 3), proj_mode)
        sx = ox + (x2 - cx) * pix_scale
        sy = oy - (y2 - cy) * pix_scale
        return sx, sy

    painter = QPainter(img)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        if show_shadow and undef_segments:
            shadow_color = QColor(COLORS["text_secondary"])
            shadow_color.setAlpha(135)
            pen_shadow = QPen(shadow_color, 1.8, Qt.PenStyle.DashLine)
            painter.setPen(pen_shadow)
            for p1, p2 in undef_segments:
                sx, sy = to_screen(np.vstack([p1, p2]))
                painter.drawLine(QPointF(sx[0], sy[0]), QPointF(sx[1], sy[1]))

        # Draw restrained supports as crisp triangles at undeformed support joints.
        sup_color = QColor(COLORS["text_secondary"])
        painter.setPen(QPen(sup_color, 1.5))
        painter.setBrush(QBrush(QColor(COLORS["bg_table_header"])))
        for node in nodes.values():
            restraints = getattr(node, "restraints", None) or [False] * 6
            if any(restraints[:3]):
                sx, sy = to_screen(np.array([[node.x, node.y, node.z]]))
                x0, y0 = float(sx[0]), float(sy[0])
                tri = QPolygonF([
                    QPointF(x0, y0),
                    QPointF(x0 - 9.0, y0 + 14.0),
                    QPointF(x0 + 9.0, y0 + 14.0),
                ])
                painter.drawPolygon(tri)

        # Draw smooth cubic-Hermite deformed curves.
        pen_def = QPen(QColor(COLORS["accent"]), 3.2, Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen_def)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for poly in def_polylines:
            sx, sy = to_screen(poly)
            path = QPainterPath(QPointF(float(sx[0]), float(sy[0])))
            for k in range(1, len(sx)):
                path.lineTo(QPointF(float(sx[k]), float(sy[k])))
            painter.drawPath(path)

        # Draw deformed joint markers.
        painter.setPen(QPen(QColor(COLORS["bg_dialog"]), 1.2))
        painter.setBrush(QBrush(QColor(COLORS["accent"])))
        for node in nodes.values():
            d = _node_disp(displacements, node.id)
            p_def = np.array([
                node.x + d[0] * scale_factor,
                node.y + d[1] * scale_factor,
                node.z + d[2] * scale_factor,
            ], dtype=float)
            sx, sy = to_screen(p_def.reshape(1, 3))
            painter.drawEllipse(QPointF(float(sx[0]), float(sy[0])), 4.0, 4.0)
    finally:
        painter.end()

    return img


def capture_canvas_or_offscreen(
    canvas,
    model,
    displacements,
    scale_factor=1.0,
    show_shadow=True,
    width=1200,
    height=900,
):
    """Grab the live OpenGL framebuffer when valid; otherwise render offscreen."""
    if canvas is not None and hasattr(canvas, "grabFramebuffer"):
        try:
            is_visible_fn = getattr(canvas, "isVisible", None)
            visible = bool(is_visible_fn()) if callable(is_visible_fn) else True
            if visible:
                if hasattr(canvas, "repaint") and callable(canvas.repaint):
                    canvas.repaint()
                img = canvas.grabFramebuffer()
                if isinstance(img, QImage) and not img.isNull() and img.width() >= 16 and img.height() >= 16:
                    return img.convertToFormat(QImage.Format.Format_ARGB32)
        except Exception:
            pass
    return render_mode_shape_offscreen(
        model,
        displacements,
        scale_factor=scale_factor,
        show_shadow=show_shadow,
        width=width,
        height=height,
    )


def overlay_mode_title(image, title_text, subtitle_text=""):
    """Paint a dark-mode-consistent translucent title banner onto a copy of `image`."""
    out = image.convertToFormat(QImage.Format.Format_ARGB32).copy()
    w, h = out.width(), out.height()
    if w <= 0 or h <= 0 or not title_text:
        return out

    painter = QPainter(out)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        base_pt = max(11, min(18, int(round(w / 68.0))))
        title_font = QFont(SIZES["font_family"], base_pt, QFont.Weight.Bold)
        sub_font = QFont(SIZES["font_family"], max(9, base_pt - 3))

        banner_h = int(base_pt * (3.6 if subtitle_text else 2.6))
        margin = max(10, int(w * 0.015))
        rect = QRectF(margin, margin, w - 2 * margin, banner_h)

        bg = QColor(COLORS["bg_dialog"])
        bg.setAlpha(226)
        border = QColor(COLORS["border"])
        accent = QColor(COLORS["accent"])

        painter.setPen(QPen(border, 1.2))
        painter.setBrush(QBrush(bg))
        painter.drawRoundedRect(rect, 6.0, 6.0)

        # Left accent bar
        stripe = QRectF(rect.left(), rect.top() + 3.0, 4.5, rect.height() - 6.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(accent))
        painter.drawRoundedRect(stripe, 2.0, 2.0)

        text_left = rect.left() + 16.0
        text_width = rect.width() - 26.0
        painter.setFont(title_font)
        painter.setPen(QColor(COLORS["text_primary"]))
        if subtitle_text:
            painter.drawText(
                QRectF(text_left, rect.top() + 4.0, text_width, rect.height() * 0.56),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                title_text,
            )
            painter.setFont(sub_font)
            painter.setPen(QColor(COLORS["text_secondary"]))
            painter.drawText(
                QRectF(text_left, rect.top() + rect.height() * 0.52, text_width, rect.height() * 0.44),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                subtitle_text,
            )
        else:
            painter.drawText(
                QRectF(text_left, rect.top(), text_width, rect.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                title_text,
            )
    finally:
        painter.end()

    return out


def stitch_mode_grid(panels, cols=None, header_text=""):
    """Stitch rendered mode panels into a clean multi-panel PNG (2x2 for N=4)."""
    valid = [p.convertToFormat(QImage.Format.Format_ARGB32) for p in panels if p is not None and not p.isNull()]
    if not valid:
        raise ValueError("No valid mode shape panels to stitch.")

    n = len(valid)
    if cols is None:
        if n == 1:
            cols = 1
        elif n <= 6:
            cols = 2
        else:
            cols = 3
    cols = max(1, int(cols))
    rows = int(math.ceil(n / cols))

    pw = max(p.width() for p in valid)
    ph = max(p.height() for p in valid)
    outer_pad = 16
    gutter = 12
    header_h = 44 if header_text else 0

    total_w = 2 * outer_pad + cols * pw + (cols - 1) * gutter
    total_h = 2 * outer_pad + header_h + rows * ph + (rows - 1) * gutter

    canvas = QImage(total_w, total_h, QImage.Format.Format_ARGB32)
    canvas.fill(QColor(COLORS["bg_dialog"]))

    painter = QPainter(canvas)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if header_text:
            hfont = QFont(SIZES["font_family"], 14, QFont.Weight.Bold)
            painter.setFont(hfont)
            painter.setPen(QColor(COLORS["text_primary"]))
            painter.drawText(
                QRectF(outer_pad, outer_pad * 0.5, total_w - 2 * outer_pad, header_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                header_text,
            )

        border_pen = QPen(QColor(COLORS["border"]), 1.5)
        for idx, panel in enumerate(valid):
            r = idx // cols
            c = idx % cols
            x = outer_pad + c * (pw + gutter)
            y = outer_pad + header_h + r * (ph + gutter)
            if panel.width() != pw or panel.height() != ph:
                panel = panel.scaled(
                    pw, ph,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            painter.drawImage(int(x), int(y), panel)
            painter.setPen(border_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(x, y, pw, ph))
    finally:
        painter.end()

    return canvas
