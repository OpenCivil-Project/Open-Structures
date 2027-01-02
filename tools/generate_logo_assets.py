"""Generate high-resolution vector branding assets for Open//Structures.

Styles:
- flat   (default): Flat matte 2-color architectural CAD hex stamp
                    (#151A21 charcoal ground, #1677C3 engineering blue truss/frame,
                    #F4F7FA crisp matte white //, sharp parallelogram clearance,
                    zero gradients/glow/shine).
- glossy (backup) : Luminous cyan-gradient dark-navy badge with specular rim.

Outputs:
- app/graphic/logo.svg       (1024x1024 clean vector source)
- app/graphic/logo.png       (1024x1024 RGBA supersampled PNG)
- auth_web/public/logo.png   (256x256 RGBA supersampled PNG)
- app/graphic/logo.ico       (10-frame Win32 ICO: 16..256 px with optical LOD)

Run with the build environment:
    .venv-build\\Scripts\\python.exe tools\\generate_logo_assets.py --style flat
"""

from __future__ import annotations

import argparse
import io
import math
import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image, ImageDraw
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QRadialGradient,
)

ROOT = Path(__file__).resolve().parents[1]
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)

# Flat matte architectural CAD palette
FLAT_CORE = "#151A21"
FLAT_BLUE = "#1677C3"
FLAT_WHITE = "#F4F7FA"


def _ensure_qt_app() -> QGuiApplication:
    app = QGuiApplication.instance()
    if app is None:
        app = QGuiApplication([sys.argv[0]])
    return app


def _sharp_polygon_path(points: list[tuple[float, float]]) -> QPainterPath:
    """Create a closed sharp-corner QPainterPath."""
    path = QPainterPath()
    for i, (x, y) in enumerate(points):
        if i == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    path.closeSubpath()
    return path


def _rounded_polygon_path(points: list[tuple[float, float]], corner_radius: float) -> QPainterPath:
    """Create a closed QPainterPath with smooth quadratic corner rounding."""
    if corner_radius <= 0.0:
        return _sharp_polygon_path(points)
    n = len(points)
    path = QPainterPath()
    for i in range(n):
        px, py = points[(i - 1) % n]
        cx, cy = points[i]
        nx, ny = points[(i + 1) % n]

        v1x, v1y = px - cx, py - cy
        v2x, v2y = nx - cx, ny - cy
        d1 = math.hypot(v1x, v1y)
        d2 = math.hypot(v2x, v2y)
        r = min(corner_radius, 0.45 * d1, 0.45 * d2)

        sx, sy = cx + (v1x / d1) * r, cy + (v1y / d1) * r
        ex, ey = cx + (v2x / d2) * r, cy + (v2y / d2) * r

        if i == 0:
            path.moveTo(sx, sy)
        else:
            path.lineTo(sx, sy)
        path.quadTo(cx, cy, ex, ey)
    path.closeSubpath()
    return path


def _rounded_polygon_svg_d(points: list[tuple[float, float]], corner_radius: float) -> str:
    """Create an SVG path 'd' string matching _rounded_polygon_path."""
    n = len(points)
    parts: list[str] = []
    for i in range(n):
        px, py = points[(i - 1) % n]
        cx, cy = points[i]
        nx, ny = points[(i + 1) % n]

        v1x, v1y = px - cx, py - cy
        v2x, v2y = nx - cx, ny - cy
        d1 = math.hypot(v1x, v1y)
        d2 = math.hypot(v2x, v2y)
        r = min(corner_radius, 0.45 * d1, 0.45 * d2)

        sx, sy = cx + (v1x / d1) * r, cy + (v1y / d1) * r
        ex, ey = cx + (v2x / d2) * r, cy + (v2y / d2) * r

        cmd = "M" if i == 0 else "L"
        parts.append(f"{cmd} {sx:.2f} {sy:.2f}")
        parts.append(f"Q {cx:.2f} {cy:.2f} {ex:.2f} {ey:.2f}")
    parts.append("Z")
    return " ".join(parts)


def _lod_params(target_px: int) -> dict[str, float | bool]:
    """Return optical stroke and geometry tuning for a given icon size."""
    if target_px >= 64:
        return {
            "w_outer": 0.062,
            "w_truss": 0.040,
            "w_star": 0.035,
            "truss_opacity": 1.0,
            "flat_truss_opacity": 1.0,
            "draw_star": True,
            "w_s": 0.168,
            "sep": 0.292,
            "clearance": 0.080,
            "flat_my": 0.064,
            "flat_mx": 0.072,
        }
    if target_px >= 32:
        return {
            "w_outer": 0.074,
            "w_truss": 0.046,
            "w_star": 0.040,
            "truss_opacity": 0.90,
            "flat_truss_opacity": 1.0,
            "draw_star": True,
            "w_s": 0.180,
            "sep": 0.305,
            "clearance": 0.092 if target_px <= 32 else 0.084,
            "flat_my": 0.076,
            "flat_mx": 0.086,
        }
    return {
        "w_outer": 0.092,
        "w_truss": 0.056,
        "w_star": 0.044,
        "truss_opacity": 0.78,
        "flat_truss_opacity": 0.85,
        "draw_star": target_px >= 24,
        "w_s": 0.200,
        "sep": 0.325,
        "clearance": 0.095,
        "flat_my": 0.076,
        "flat_mx": 0.086,
    }


def _build_geometry(size: float, target_px: int) -> dict:
    cx = cy = 0.5 * size
    R = 0.452 * size
    r_H = 0.585 * R
    lod = _lod_params(target_px)

    thetas = [-math.pi / 2.0 + k * (math.pi / 3.0) for k in range(6)]
    outer_pts = [(cx + R * math.cos(t), cy + R * math.sin(t)) for t in thetas]
    inner_pts = [(cx + r_H * math.cos(t), cy + r_H * math.sin(t)) for t in thetas]

    h_s = 0.350 * R
    y_top = cy - h_s
    y_bot = cy + h_s
    dx_slant = 0.47 * h_s
    w_s = float(lod["w_s"]) * R
    sep = float(lod["sep"]) * R

    slash_polys: list[list[tuple[float, float]]] = []
    for offset in (-sep / 2.0, sep / 2.0):
        sx = cx + offset
        slash_polys.append([
            (sx - w_s / 2.0 + dx_slant, y_top),
            (sx + w_s / 2.0 + dx_slant, y_top),
            (sx + w_s / 2.0 - dx_slant, y_bot),
            (sx - w_s / 2.0 - dx_slant, y_bot),
        ])

    # Sharp parallelogram clearance cutout around // (for flat architectural CAD style)
    m_y = float(lod["flat_my"]) * R
    m_x = float(lod["flat_mx"]) * R
    y_c_top = cy - (h_s + m_y)
    y_c_bot = cy + (h_s + m_y)
    dx_c = 0.47 * (h_s + m_y)
    half_w_c = sep / 2.0 + w_s / 2.0 + m_x
    flat_clearance_poly = [
        (cx - half_w_c + dx_c, y_c_top),
        (cx + half_w_c + dx_c, y_c_top),
        (cx + half_w_c - dx_c, y_c_bot),
        (cx - half_w_c - dx_c, y_c_bot),
    ]

    return {
        "S": size,
        "cx": cx,
        "cy": cy,
        "R": R,
        "outer_pts": outer_pts,
        "inner_pts": inner_pts,
        "y_top": y_top,
        "y_bot": y_bot,
        "slash_polys": slash_polys,
        "flat_clearance_poly": flat_clearance_poly,
        "lod": lod,
    }


def _downsample_premultiplied(premul_rgba: np.ndarray, target_px: int) -> Image.Image:
    """Downsample premultiplied RGBA uint8 array with Lanczos without dark fringes."""
    arr_f = premul_rgba.astype(np.float32)
    channels = []
    for c in range(4):
        ch_img = Image.fromarray(arr_f[:, :, c], mode="F")
        resized = ch_img.resize((target_px, target_px), Image.Resampling.LANCZOS)
        channels.append(np.asarray(resized, dtype=np.float32))

    out_p = np.stack(channels, axis=-1)
    alpha = np.clip(out_p[:, :, 3], 0.0, 255.0)
    rgb = np.zeros((target_px, target_px, 3), dtype=np.float32)
    mask = alpha > 0.5
    scale = np.zeros_like(alpha)
    scale[mask] = 255.0 / alpha[mask]
    for c in range(3):
        rgb[:, :, c] = np.clip(out_p[:, :, c] * scale, 0.0, 255.0)
        rgb[~mask, c] = 0.0

    rgba = np.empty((target_px, target_px, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.rint(rgb).astype(np.uint8)
    rgba[:, :, 3] = np.rint(alpha).astype(np.uint8)
    return Image.fromarray(rgba, mode="RGBA")


def _extract_qimage_and_downsample(qimg: QImage, target_px: int) -> Image.Image:
    S = qimg.width()
    stride = qimg.bytesPerLine()
    ptr = qimg.constBits()
    ptr.setsize(S * stride)
    raw = np.frombuffer(ptr, dtype=np.uint8).reshape((S, stride))
    premul = raw[:, : S * 4].reshape((S, S, 4)).copy()
    return _downsample_premultiplied(premul, target_px)


def _render_flat(target_px: int, supersample: int = 4) -> Image.Image:
    """Render flat matte architectural CAD hex stamp (zero gradients/glow/shine)."""
    _ensure_qt_app()
    S = target_px * supersample
    g = _build_geometry(float(S), target_px)
    cx, cy, R = g["cx"], g["cy"], g["R"]
    outer_pts = g["outer_pts"]
    inner_pts = g["inner_pts"]
    lod = g["lod"]

    qimg = QImage(S, S, QImage.Format.Format_RGBA8888_Premultiplied)
    qimg.fill(Qt.GlobalColor.transparent)

    painter = QPainter(qimg)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    core_color = QColor(FLAT_CORE)
    blue_color = QColor(FLAT_BLUE)
    white_color = QColor(FLAT_WHITE)

    # Crisp architectural outer hexagon (tiny 0.010*R micro-fillet, not a bubbly shield)
    outer_hex_path = _rounded_polygon_path(outer_pts, 0.010 * R)

    # Layer 1: Flat matte charcoal ground fill
    painter.setPen(Qt.PenStyle.NoPen)
    painter.fillPath(outer_hex_path, core_color)

    # Layer 2: Flat matte engineering-blue space-truss web (clipped inside outer hex)
    painter.save()
    painter.setClipPath(outer_hex_path)
    painter.setOpacity(float(lod["flat_truss_opacity"]))

    truss_pen = QPen(blue_color, float(lod["w_truss"]) * R)
    truss_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    truss_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    painter.setPen(truss_pen)

    for k in range(6):
        vx, vy = outer_pts[k]
        painter.drawLine(QPointF(vx, vy), QPointF(cx, cy))
        for j in ((k - 1) % 6, (k + 1) % 6):
            hx, hy = inner_pts[j]
            painter.drawLine(QPointF(vx, vy), QPointF(hx, hy))

    if lod["draw_star"]:
        star_pen = QPen(blue_color, float(lod["w_star"]) * R)
        star_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        star_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(star_pen)
        for k in range(6):
            ax, ay = inner_pts[k]
            bx, by = inner_pts[(k + 2) % 6]
            painter.drawLine(QPointF(ax, ay), QPointF(bx, by))
    painter.restore()

    # Layer 3: Sharp parallelogram architectural clearance cut around // (no rounded bubble)
    clearance_path = _sharp_polygon_path(g["flat_clearance_poly"])
    painter.save()
    painter.setClipPath(outer_hex_path.intersected(clearance_path))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.fillPath(outer_hex_path, core_color)
    painter.restore()

    # Layer 4: Single crisp flat outer hexagon frame (no specular rim, no gradient)
    frame_pen = QPen(blue_color, float(lod["w_outer"]) * R)
    frame_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    frame_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(frame_pen)
    painter.drawPath(outer_hex_path)

    # Layer 5: Crisp flat matte white // slashes (no shadow, no stroke, no gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    for poly in g["slash_polys"]:
        slash_path = _rounded_polygon_path(poly, 0.005 * R)
        painter.fillPath(slash_path, white_color)

    painter.end()
    return _extract_qimage_and_downsample(qimg, target_px)


def _render_glossy(target_px: int, supersample: int = 4) -> Image.Image:
    """Render the backup glossy gradient/specular-rim style."""
    _ensure_qt_app()
    S = target_px * supersample
    g = _build_geometry(float(S), target_px)
    cx, cy, R = g["cx"], g["cy"], g["R"]
    outer_pts = g["outer_pts"]
    inner_pts = g["inner_pts"]
    lod = g["lod"]

    qimg = QImage(S, S, QImage.Format.Format_RGBA8888_Premultiplied)
    qimg.fill(Qt.GlobalColor.transparent)

    painter = QPainter(qimg)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    outer_hex_path = _rounded_polygon_path(outer_pts, 0.032 * R)

    def fill_core_background(p: QPainter) -> None:
        base_grad = QLinearGradient(cx - 0.8 * R, cy - R, cx + 0.8 * R, cy + R)
        base_grad.setColorAt(0.0, QColor("#0f2238"))
        base_grad.setColorAt(0.55, QColor("#0a1626"))
        base_grad.setColorAt(1.0, QColor("#060d18"))
        p.fillPath(outer_hex_path, QBrush(base_grad))

        rad_grad = QRadialGradient(QPointF(cx, cy - 0.04 * R), 0.82 * R)
        rad_grad.setColorAt(0.0, QColor(22, 156, 232, 92))
        rad_grad.setColorAt(0.55, QColor(14, 96, 164, 38))
        rad_grad.setColorAt(1.0, QColor(6, 16, 30, 0))
        p.fillPath(outer_hex_path, QBrush(rad_grad))

    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    fill_core_background(painter)
    painter.restore()

    painter.save()
    painter.setClipPath(outer_hex_path)
    painter.setOpacity(float(lod["truss_opacity"]))

    truss_grad = QLinearGradient(cx - 0.85 * R, cy - R, cx + 0.85 * R, cy + R)
    truss_grad.setColorAt(0.0, QColor("#47c2ff"))
    truss_grad.setColorAt(0.5, QColor("#1894d8"))
    truss_grad.setColorAt(1.0, QColor("#0d6da8"))

    truss_pen = QPen(QBrush(truss_grad), float(lod["w_truss"]) * R)
    truss_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    truss_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(truss_pen)

    for k in range(6):
        vx, vy = outer_pts[k]
        painter.drawLine(QPointF(vx, vy), QPointF(cx, cy))
        for j in ((k - 1) % 6, (k + 1) % 6):
            hx, hy = inner_pts[j]
            painter.drawLine(QPointF(vx, vy), QPointF(hx, hy))

    if lod["draw_star"]:
        star_pen = QPen(QBrush(truss_grad), float(lod["w_star"]) * R)
        star_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        star_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(star_pen)
        for k in range(6):
            ax, ay = inner_pts[k]
            bx, by = inner_pts[(k + 2) % 6]
            painter.drawLine(QPointF(ax, ay), QPointF(bx, by))
    painter.restore()

    slash_paths = [_rounded_polygon_path(poly, 0.016 * R) for poly in g["slash_polys"]]
    combined_slashes = QPainterPath()
    combined_slashes.setFillRule(Qt.FillRule.WindingFill)
    for sp in slash_paths:
        combined_slashes = combined_slashes.united(sp)

    stroker = QPainterPathStroker()
    stroker.setWidth(2.0 * float(lod["clearance"]) * R)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
    clearance_path = combined_slashes.united(stroker.createStroke(combined_slashes))

    painter.save()
    painter.setClipPath(outer_hex_path.intersected(clearance_path))
    painter.setPen(Qt.PenStyle.NoPen)
    fill_core_background(painter)
    painter.restore()

    w_outer = float(lod["w_outer"]) * R
    frame_grad = QLinearGradient(cx - 0.7 * R, cy - R, cx + 0.7 * R, cy + R)
    frame_grad.setColorAt(0.0, QColor("#70dcff"))
    frame_grad.setColorAt(0.35, QColor("#29aff0"))
    frame_grad.setColorAt(0.75, QColor("#0e84c8"))
    frame_grad.setColorAt(1.0, QColor("#095f98"))

    frame_pen = QPen(QBrush(frame_grad), w_outer)
    frame_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    frame_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(frame_pen)
    painter.drawPath(outer_hex_path)

    rim_scale = (R + 0.28 * w_outer) / R
    rim_pts = [(cx + (x - cx) * rim_scale, cy + (y - cy) * rim_scale) for x, y in outer_pts]
    rim_path = _rounded_polygon_path(rim_pts, 0.034 * R)
    rim_w = max(0.013 * R, 0.9 * (S / float(target_px)) * 0.45)
    rim_grad = QLinearGradient(cx - 0.8 * R, cy - R, cx + 0.8 * R, cy + R)
    rim_grad.setColorAt(0.0, QColor(195, 242, 255, 205))
    rim_grad.setColorAt(0.48, QColor(56, 189, 248, 100))
    rim_grad.setColorAt(1.0, QColor(14, 116, 180, 75))
    rim_pen = QPen(QBrush(rim_grad), rim_w)
    rim_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(rim_pen)
    painter.drawPath(rim_path)

    painter.save()
    painter.translate(0.0, 0.020 * R)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.fillPath(combined_slashes, QColor(2, 10, 22, 150))
    painter.restore()

    slash_grad = QLinearGradient(0.0, g["y_top"], 0.0, g["y_bot"])
    slash_grad.setColorAt(0.0, QColor("#ffffff"))
    slash_grad.setColorAt(0.52, QColor("#eef9ff"))
    slash_grad.setColorAt(1.0, QColor("#9be0ff"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.fillPath(combined_slashes, QBrush(slash_grad))

    painter.end()
    return _extract_qimage_and_downsample(qimg, target_px)


def render_icon(target_px: int, *, style: str = "flat", supersample: int = 4) -> Image.Image:
    if style == "flat":
        return _render_flat(target_px, supersample=supersample)
    if style == "glossy":
        return _render_glossy(target_px, supersample=supersample)
    raise ValueError(f"Unsupported icon style: {style!r}")


def _build_svg_flat() -> str:
    S = 1024.0
    g = _build_geometry(S, 1024)
    cx, cy, R = g["cx"], g["cy"], g["R"]
    outer_pts = g["outer_pts"]
    inner_pts = g["inner_pts"]
    lod = g["lod"]

    outer_d = _rounded_polygon_svg_d(outer_pts, 0.010 * R)
    slash_ds = [_rounded_polygon_svg_d(poly, 0.005 * R) for poly in g["slash_polys"]]
    clearance_pts = " ".join(f"{x:.2f},{y:.2f}" for x, y in g["flat_clearance_poly"])

    spoke_and_brace_lines: list[str] = []
    for k in range(6):
        vx, vy = outer_pts[k]
        spoke_and_brace_lines.append(
            f'      <line x1="{vx:.2f}" y1="{vy:.2f}" x2="{cx:.2f}" y2="{cy:.2f}"/>'
        )
        for j in ((k - 1) % 6, (k + 1) % 6):
            hx, hy = inner_pts[j]
            spoke_and_brace_lines.append(
                f'      <line x1="{vx:.2f}" y1="{vy:.2f}" x2="{hx:.2f}" y2="{hy:.2f}"/>'
            )

    star_lines: list[str] = []
    for k in range(6):
        ax, ay = inner_pts[k]
        bx, by = inner_pts[(k + 2) % 6]
        star_lines.append(
            f'      <line x1="{ax:.2f}" y1="{ay:.2f}" x2="{bx:.2f}" y2="{by:.2f}"/>'
        )

    w_outer = float(lod["w_outer"]) * R
    w_truss = float(lod["w_truss"]) * R
    w_star = float(lod["w_star"]) * R

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <defs>
    <clipPath id="hexClip">
      <path d="{outer_d}"/>
    </clipPath>
    <mask id="trussMask">
      <rect x="0" y="0" width="1024" height="1024" fill="#ffffff"/>
      <polygon points="{clearance_pts}" fill="#000000"/>
    </mask>
  </defs>

  <!-- Flat matte charcoal ground -->
  <path d="{outer_d}" fill="{FLAT_CORE}"/>

  <!-- Flat matte engineering-blue space-truss web -->
  <g clip-path="url(#hexClip)" mask="url(#trussMask)">
    <g stroke="{FLAT_BLUE}" stroke-width="{w_truss:.2f}" stroke-linecap="butt" stroke-linejoin="miter" fill="none">
{chr(10).join(spoke_and_brace_lines)}
    </g>
    <g stroke="{FLAT_BLUE}" stroke-width="{w_star:.2f}" stroke-linecap="butt" stroke-linejoin="miter" fill="none">
{chr(10).join(star_lines)}
    </g>
  </g>

  <!-- Single crisp flat outer hexagon frame -->
  <path d="{outer_d}" fill="none" stroke="{FLAT_BLUE}" stroke-width="{w_outer:.2f}" stroke-linejoin="miter" stroke-linecap="butt"/>

  <!-- Flat crisp matte white // slashes -->
  <g fill="{FLAT_WHITE}">
    <path d="{slash_ds[0]}"/>
    <path d="{slash_ds[1]}"/>
  </g>
</svg>
"""


def _build_svg_glossy() -> str:
    S = 1024.0
    g = _build_geometry(S, 1024)
    cx, cy, R = g["cx"], g["cy"], g["R"]
    outer_pts = g["outer_pts"]
    inner_pts = g["inner_pts"]
    lod = g["lod"]

    outer_d = _rounded_polygon_svg_d(outer_pts, 0.032 * R)
    w_outer = float(lod["w_outer"]) * R
    rim_scale = (R + 0.28 * w_outer) / R
    rim_pts = [(cx + (x - cx) * rim_scale, cy + (y - cy) * rim_scale) for x, y in outer_pts]
    rim_d = _rounded_polygon_svg_d(rim_pts, 0.034 * R)
    slash_ds = [_rounded_polygon_svg_d(poly, 0.016 * R) for poly in g["slash_polys"]]

    spoke_and_brace_lines: list[str] = []
    for k in range(6):
        vx, vy = outer_pts[k]
        spoke_and_brace_lines.append(
            f'      <line x1="{vx:.2f}" y1="{vy:.2f}" x2="{cx:.2f}" y2="{cy:.2f}"/>'
        )
        for j in ((k - 1) % 6, (k + 1) % 6):
            hx, hy = inner_pts[j]
            spoke_and_brace_lines.append(
                f'      <line x1="{vx:.2f}" y1="{vy:.2f}" x2="{hx:.2f}" y2="{hy:.2f}"/>'
            )

    star_lines: list[str] = []
    for k in range(6):
        ax, ay = inner_pts[k]
        bx, by = inner_pts[(k + 2) % 6]
        star_lines.append(
            f'      <line x1="{ax:.2f}" y1="{ay:.2f}" x2="{bx:.2f}" y2="{by:.2f}"/>'
        )

    clearance_stroke = 2.0 * float(lod["clearance"]) * R
    w_truss = float(lod["w_truss"]) * R
    w_star = float(lod["w_star"]) * R
    rim_w = 0.013 * R
    slash_shadow_dy = 0.020 * R

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <defs>
    <linearGradient id="coreBase" x1="{cx - 0.8*R:.1f}" y1="{cy - R:.1f}" x2="{cx + 0.8*R:.1f}" y2="{cy + R:.1f}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0f2238"/>
      <stop offset="55%" stop-color="#0a1626"/>
      <stop offset="100%" stop-color="#060d18"/>
    </linearGradient>
    <radialGradient id="coreGlow" cx="{cx:.1f}" cy="{cy - 0.04*R:.1f}" r="{0.82*R:.1f}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#169ce8" stop-opacity="0.36"/>
      <stop offset="55%" stop-color="#0e60a4" stop-opacity="0.15"/>
      <stop offset="100%" stop-color="#06101e" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="trussGrad" x1="{cx - 0.85*R:.1f}" y1="{cy - R:.1f}" x2="{cx + 0.85*R:.1f}" y2="{cy + R:.1f}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#47c2ff"/>
      <stop offset="50%" stop-color="#1894d8"/>
      <stop offset="100%" stop-color="#0d6da8"/>
    </linearGradient>
    <linearGradient id="frameGrad" x1="{cx - 0.7*R:.1f}" y1="{cy - R:.1f}" x2="{cx + 0.7*R:.1f}" y2="{cy + R:.1f}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#70dcff"/>
      <stop offset="35%" stop-color="#29aff0"/>
      <stop offset="75%" stop-color="#0e84c8"/>
      <stop offset="100%" stop-color="#095f98"/>
    </linearGradient>
    <linearGradient id="rimGrad" x1="{cx - 0.8*R:.1f}" y1="{cy - R:.1f}" x2="{cx + 0.8*R:.1f}" y2="{cy + R:.1f}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#c3f2ff" stop-opacity="0.80"/>
      <stop offset="48%" stop-color="#38bdf8" stop-opacity="0.39"/>
      <stop offset="100%" stop-color="#0e74b4" stop-opacity="0.29"/>
    </linearGradient>
    <linearGradient id="slashGrad" x1="0" y1="{g['y_top']:.1f}" x2="0" y2="{g['y_bot']:.1f}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="52%" stop-color="#eef9ff"/>
      <stop offset="100%" stop-color="#9be0ff"/>
    </linearGradient>
    <clipPath id="hexClip">
      <path d="{outer_d}"/>
    </clipPath>
    <mask id="trussMask">
      <rect x="0" y="0" width="1024" height="1024" fill="#ffffff"/>
      <path d="{slash_ds[0]}" fill="#000000" stroke="#000000" stroke-width="{clearance_stroke:.2f}" stroke-linejoin="round" stroke-linecap="round"/>
      <path d="{slash_ds[1]}" fill="#000000" stroke="#000000" stroke-width="{clearance_stroke:.2f}" stroke-linejoin="round" stroke-linecap="round"/>
    </mask>
  </defs>

  <path d="{outer_d}" fill="url(#coreBase)"/>
  <path d="{outer_d}" fill="url(#coreGlow)"/>

  <g clip-path="url(#hexClip)" mask="url(#trussMask)">
    <g stroke="url(#trussGrad)" stroke-width="{w_truss:.2f}" stroke-linecap="round" stroke-linejoin="round" fill="none">
{chr(10).join(spoke_and_brace_lines)}
    </g>
    <g stroke="url(#trussGrad)" stroke-width="{w_star:.2f}" stroke-linecap="round" stroke-linejoin="round" fill="none">
{chr(10).join(star_lines)}
    </g>
  </g>

  <path d="{outer_d}" fill="none" stroke="url(#frameGrad)" stroke-width="{w_outer:.2f}" stroke-linejoin="round" stroke-linecap="round"/>
  <path d="{rim_d}" fill="none" stroke="url(#rimGrad)" stroke-width="{rim_w:.2f}" stroke-linejoin="round"/>

  <g transform="translate(0 {slash_shadow_dy:.2f})" fill="#020a16" fill-opacity="0.59">
    <path d="{slash_ds[0]}"/>
    <path d="{slash_ds[1]}"/>
  </g>
  <g fill="url(#slashGrad)">
    <path d="{slash_ds[0]}"/>
    <path d="{slash_ds[1]}"/>
  </g>
</svg>
"""


def build_svg(*, style: str = "flat") -> str:
    if style == "flat":
        return _build_svg_flat()
    if style == "glossy":
        return _build_svg_glossy()
    raise ValueError(f"Unsupported icon style: {style!r}")


def _encode_ico_dib(img: Image.Image) -> bytes:
    """Encode an RGBA PIL Image (<256x256) as 32-bit BGRA DIB + 1-bpp AND mask."""
    w, h = img.size
    rgba = np.asarray(img.convert("RGBA"), dtype=np.uint8)
    bottom_up = rgba[::-1, :, :]
    bgra = bottom_up[:, :, [2, 1, 0, 3]]
    xor_bytes = bgra.tobytes()

    and_stride = ((w + 31) // 32) * 4
    and_rows = bytearray(and_stride * h)
    transparent = bottom_up[:, :, 3] == 0
    for y in range(h):
        row_offset = y * and_stride
        row_mask = transparent[y]
        for x in range(w):
            if row_mask[x]:
                and_rows[row_offset + (x >> 3)] |= 0x80 >> (x & 7)

    bih = struct.pack(
        "<IIIHHIIIIII",
        40,
        w,
        h * 2,
        1,
        32,
        0,
        len(xor_bytes) + len(and_rows),
        0, 0, 0, 0,
    )
    return bih + xor_bytes + bytes(and_rows)


def _encode_ico_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGBA").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def write_windows_ico(frames: list[Image.Image], output_path: Path) -> None:
    """Write a spec-compliant Microsoft Win32 multi-resolution ICO binary."""
    encoded: list[tuple[int, int, bytes]] = []
    for img in frames:
        w, h = img.size
        payload = _encode_ico_png(img) if (w >= 256 or h >= 256) else _encode_ico_dib(img)
        encoded.append((w, h, payload))

    header = struct.pack("<HHH", 0, 1, len(encoded))
    offset = 6 + 16 * len(encoded)
    entries = bytearray()
    blobs = bytearray()
    for w, h, payload in encoded:
        bw = 0 if w >= 256 else w
        bh = 0 if h >= 256 else h
        entries.extend(struct.pack("<BBBBHHII", bw, bh, 0, 0, 1, 32, len(payload), offset))
        blobs.extend(payload)
        offset += len(payload)

    output_path.write_bytes(header + bytes(entries) + bytes(blobs))


def render_preview_sheet(
    prev_ico_img: Image.Image | None,
    frames_by_size: dict[int, Image.Image],
    out_path: Path,
    *,
    style: str,
) -> None:
    """Render side-by-side comparison preview on dark (#000000) and light (#f3f5f8) swatches."""
    _ensure_qt_app()
    W, H = 1120, 650
    canvas = Image.new("RGBA", (W, H), (18, 22, 28, 255))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([20, 20, W - 20, 320], fill=(0, 0, 0, 255), outline=(45, 55, 70, 255))
    draw.rectangle([20, 338, W - 20, H - 20], fill=(243, 245, 248, 255), outline=(200, 210, 220, 255))

    def paste_alpha(dst: Image.Image, src: Image.Image, xy: tuple[int, int]) -> None:
        dst.alpha_composite(src.convert("RGBA"), dest=xy)

    draw.text((38, 30), f"DARK WINDOWS DESKTOP (#000000) - PREVIOUS vs NEW ({style.upper()} MATTE)", fill=(220, 232, 245, 255))
    draw.text((38, 348), f"LIGHT SURFACE (#f3f5f8) - NEW ({style.upper()} MATTE, anti-fringe & contrast check)", fill=(25, 35, 50, 255))

    x_cursor = 48
    if prev_ico_img is not None:
        for sz in (64, 48):
            up = prev_ico_img.resize((sz, sz), Image.Resampling.LANCZOS)
            y_pos = 180 - sz // 2
            paste_alpha(canvas, up, (x_cursor, y_pos))
            draw.text((x_cursor - 2, y_pos + sz + 8), f"PREV {sz}px", fill=(180, 195, 215, 255))
            x_cursor += sz + 34
        draw.line([(x_cursor - 10, 56), (x_cursor - 10, 300)], fill=(65, 75, 90, 255), width=2)
        x_cursor += 18

    preview_sizes = (256, 128, 64, 48, 32, 24, 16)
    x_light = 48
    for sz in preview_sizes:
        img = frames_by_size[sz]
        y_dark = 175 - sz // 2
        if sz == 256:
            y_dark = 52
        paste_alpha(canvas, img, (x_cursor, y_dark))
        label_y = (y_dark + sz + 6) if sz < 256 else 302
        if sz == 48:
            draw.text((x_cursor - 10, y_dark + sz + 6), "OpenStruct...", fill=(240, 240, 240, 255))
            draw.text((x_cursor + 4, y_dark + sz + 22), f"{sz}px", fill=(130, 200, 245, 255))
        elif sz < 256:
            draw.text((x_cursor, label_y), f"{sz}px", fill=(170, 190, 210, 255))
        x_cursor += sz + 32

        y_light = 490 - sz // 2
        if sz == 256:
            y_light = 368
        paste_alpha(canvas, img, (x_light, y_light))
        if sz < 256:
            draw.text((x_light, y_light + sz + 6), f"{sz}px", fill=(45, 60, 80, 255))
        x_light += sz + 38

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Open//Structures icon & logo assets.")
    parser.add_argument(
        "--style",
        choices=("flat", "glossy"),
        default="flat",
        help="Visual icon style: flat (default architectural matte) or glossy (backup).",
    )
    parser.add_argument("--preview", type=Path, default=None, help="Optional preview comparison PNG path.")
    args = parser.parse_args()

    ico_path = ROOT / "app" / "graphic" / "logo.ico"
    png_path = ROOT / "app" / "graphic" / "logo.png"
    svg_path = ROOT / "app" / "graphic" / "logo.svg"
    web_png_path = ROOT / "auth_web" / "public" / "logo.png"

    prev_ico_img: Image.Image | None = None
    if args.preview is not None and ico_path.exists():
        try:
            prev_ico_img = Image.open(ico_path).convert("RGBA")
        except Exception:
            prev_ico_img = None

    print(f"Rendering 1024x1024 master PNG ({args.style})...")
    master_1024 = render_icon(1024, style=args.style, supersample=4)
    master_1024.save(png_path, format="PNG", optimize=True)

    frames_by_size: dict[int, Image.Image] = {}
    ico_frames: list[Image.Image] = []
    for sz in ICO_SIZES:
        print(f"Rendering {sz}x{sz} ICO frame ({args.style})...")
        frame = render_icon(sz, style=args.style, supersample=4)
        frames_by_size[sz] = frame
        ico_frames.append(frame)

    write_windows_ico(ico_frames, ico_path)
    frames_by_size[256].save(web_png_path, format="PNG", optimize=True)
    svg_path.write_text(build_svg(style=args.style), encoding="utf-8")

    if args.preview is not None:
        render_preview_sheet(prev_ico_img, frames_by_size, args.preview, style=args.style)
        print(f"Wrote preview sheet: {args.preview}")

    print(
        f"Generated ({args.style}):\n"
        f"  {svg_path}\n"
        f"  {png_path} ({png_path.stat().st_size} bytes)\n"
        f"  {ico_path} ({ico_path.stat().st_size} bytes, {len(ico_frames)} frames)\n"
        f"  {web_png_path} ({web_png_path.stat().st_size} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
