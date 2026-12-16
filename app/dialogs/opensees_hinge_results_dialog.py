"""Read the recorded OpenSees integration-section and fiber responses.

This viewer is deliberately independent of the native hinge result reader.
Only converged, saved solver points are plotted; missing responses stay gaps.
OpenSees local y=-OpenCivil local 3 and z=OpenCivil local 2, so M2=Mz,
M3=-My (and the corresponding curvatures use the same signs).

Fiber map convention (one place: _to_display): a recorded fiber (y, z) is shown at
x = z (the width direction, OpenCivil local 3, positive to the left) and y = -y (the depth
direction, OpenCivil local 2, up) -- the same view SAP2000 and the section property preview
use. The fibers stack across the depth (t3) and run along the width (t2). The map also draws the analysis-time
section outline and reinforcement (or current-model geometry for older results).
_build_geometry checks the recorded fibers against that reference layout.
"""

import csv
import json
import math
import os

import numpy as np
from PyQt6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.collections import PolyCollection
from matplotlib.colors import to_rgba
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Circle, Patch, Polygon
from matplotlib.path import Path
from matplotlib.ticker import MaxNLocator

from app.ui.theme import (apply_dialog_style, style_plot_axes, style_legend, PlotNavigator, COLORS,
                          plot_color, on_theme_changed, off_theme_changed, section_map_palette)
from core.units import make_unit_converter, UNIT_SYSTEMS
from core.reinforcement_geometry import opensees_rectangular_bar_stations, section_tie_geometry
from core.fiber_validity import loaded_validity
from app.ui.metrics_panel import material_limit_status
from app.ui.details_panel import DetailsPanel
from app.dialogs.opensees_fiber_mesh import build_fiber_cells

TAG_COLORS = ["#1f77b4", "#ff7f0e", "#2ca02c", "#9467bd", "#17becf",
              "#8c564b", "#e377c2", "#bcbd22", "#7f7f7f", "#d62728"]
REBAR_PICK_PX = 10                                          
FIBER_PICK_PX = 6                                                    
PICK_FALLBACK_PX = 20                                                          

def _vector(value, size, exact=False):
    """Return a finite numeric vector, or None; never fabricate a response."""
    try:
        result = np.asarray(value, dtype=float)
        if result.ndim != 1 or len(result) < size or (exact and len(result) != size):
            return None
        if not np.isfinite(result).all():
            return None
        return result
    except (TypeError, ValueError, OverflowError):
        return None

def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None

def _to_display(y, z):
    """Recorded OpenSees fiber (y, z) -> map position (x = width direction, y = depth direction).
    Every place that shows or picks a fiber goes through this, so a convention
    fix is a one-line change here."""
    return z, -y

def _tag_text(fiber):
    tag = fiber.get("material_tag")
    return "Unknown" if tag is None or tag == "" else str(tag)

def _explicit_kind(fiber):
    """Kind written by the recorder (any of these keys), else None."""
    for key in ("kind", "type", "role", "region", "label", "name"):
        value = fiber.get(key)
        if not isinstance(value, str):
            continue
        text = value.lower()
        if any(word in text for word in ("rebar", "steel", "reinf", "bar")):
            return "Rebar"
        if "core" in text or "confin" in text:
            return "Core concrete"
        if "cover" in text or "unconf" in text:
            return "Cover concrete"
        if "concrete" in text:
            return "Concrete"
    return None

_FRAME_OPS = (
    ("as plotted", ((1, 0), (0, 1))),
    ("mirrored left-right (x -> -x)", ((-1, 0), (0, 1))),
    ("mirrored up-down (y -> -y)", ((1, 0), (0, -1))),
    ("rotated 180 degrees", ((-1, 0), (0, -1))),
    ("local 2 and 3 swapped (x <-> y)", ((0, 1), (1, 0))),
    ("rotated 90 degrees counter-clockwise", ((0, -1), (1, 0))),
    ("rotated 90 degrees clockwise", ((0, 1), (-1, 0))),
    ("swapped and rotated 180 degrees", ((0, -1), (-1, 0))),
)

def _model_section(model, section):
    """The model Section object (outline, rebar) behind a recorded section, or None."""
    secs = getattr(model, "sections", None) or {}
    if not isinstance(secs, dict):
        secs = {}
    try:
        found = secs.get(section.get("section_name"))
    except AttributeError:
        found = None
    if found is not None and hasattr(found, "get_shape_coords"):
        return found
    els = getattr(model, "elements", None) or {}
    if not isinstance(els, dict):
        els = {}
    eid = section.get("element_id")
    element = els.get(eid, els.get(str(eid)))
    if element is None:
        return None
    for attr in ("sec_name", "section_name", "section"):
        value = getattr(element, attr, None)
        if value is None:
            continue
        if hasattr(value, "get_shape_coords"):
            return value
        if isinstance(value, str) and value in secs:
            return secs[value]
    return None

def _match_rebars(pts, area, rebars):
    """Fiber index sitting on each model bar, or None. A hit needs a fiber within the bar's
    tolerance whose area is within 4x of the bar area (a concrete cell is not a bar)."""
    hits = []
    for rx, ry, dia in rebars:
        distance = np.hypot(pts[:, 0] - rx, pts[:, 1] - ry)
        tol = max(0.75 * dia, 0.005)
        bar_area = math.pi * dia * dia / 4.0
        near = np.flatnonzero(distance <= tol)
        if bar_area > 0:
            near = near[(area[near] >= 0.25 * bar_area) & (area[near] <= 4.0 * bar_area)]
        if near.size == 0:
            hits.append(None)
            continue
        cost = distance[near] / tol
        if bar_area > 0:
            cost = cost + 0.5 * np.abs(area[near] / bar_area - 1.0)
        hits.append(int(near[np.argmin(cost)]))
    return hits

def _cells_in_map_frame(cells, fibers):
    """build_fiber_cells may still draw in the older frame (x = -y, y = z). Check where the
    cells really sit relative to the fiber centroids and swap them into the map frame."""
    old_d, new_d = [], []
    for cell, fiber in zip(cells, fibers):
        if cell is None:
            continue
        centre = np.asarray(cell, float).mean(axis=0)
        y, z = float(fiber["y"]), float(fiber["z"])
        nx, ny = _to_display(y, z)
        old_d.append(math.hypot(centre[0] + y, centre[1] - z))
        new_d.append(math.hypot(centre[0] - nx, centre[1] - ny))
    if not old_d or float(np.median(old_d)) >= float(np.median(new_d)) - 1e-12:
        return cells
    return [None if cell is None else np.asarray(cell, float)[:, ::-1].copy() for cell in cells]

def _section_shape(sec):
    if getattr(sec, "b", None) is not None:
        return {"type": "rectangular", "b": sec.b, "h": sec.h}
    if type(sec).__name__ == "TeeSection":
        return {"type": "tee", "h": sec.h, "b_flange": sec.b_flange,
                "t_flange": sec.t_flange, "b_web": sec.b_web,
                "flange_offset": sec.flange_offset}
    if type(sec).__name__ == "OctagonalSection":
        return {"type": "octagonal", "d": sec.d}
    if getattr(sec, "d", None) is not None:
        return {"type": "circular", "d": sec.d}
    return {}


def _mander_layout_ties(sec, outline):
    """Layout-based ties for a Mander section whose saved snapshot holds stored hoops.

    Only used when the model section still has the saved outline's size;
    otherwise the saved drawing is kept (None).
    """
    try:
        shape = _section_shape(sec)
        reinforcement = getattr(sec, "reinforcement", None)
        if shape.get("type") != "rectangular" or reinforcement is None or len(outline) < 3:
            return None
        xs, ys = [p[0] for p in outline], [p[1] for p in outline]
        if (abs((max(xs) - min(xs)) - float(shape["b"])) > 1e-6 or
                abs((max(ys) - min(ys)) - float(shape["h"])) > 1e-6):
            return None
        return shape, reinforcement
    except Exception:
        return None


def _build_geometry(model, section):
    """Recorded fiber cells and reinforcement in the same map coordinate frame."""
    fibers = section.get("fibers", [])
    pts = np.array([_to_display(float(f["y"]), float(f["z"])) for f in fibers], float).reshape(-1, 2)
    area = np.array([float(f["area"]) for f in fibers], float)
    outline, rebars, ties, segments = [], [], [], []
    tie_note, layout, confinement_model = "", "", ""
    sec = _model_section(model, section)
    snapshot = section.get("reinforcement_geometry")
    saved_geometry = isinstance(snapshot, dict)
    incomplete_snapshot = False

    def display_rows(rows, size, minimum=0):
        """Validate saved SI section coordinates (y = width, z = depth), already the map frame."""
        nonlocal incomplete_snapshot
        try:
            if isinstance(rows, (list, tuple)) and not rows and minimum == 0:
                return []
            values = np.asarray(rows, float)
            if (values.ndim != 2 or values.shape[1] != size or len(values) < minimum
                    or not np.isfinite(values).all()):
                raise ValueError("invalid reference coordinates")
            if size == 3 and np.any(values[:, 2] <= 0):
                raise ValueError("invalid reference bar diameter")
            return values.tolist()
        except (TypeError, ValueError, OverflowError):
            incomplete_snapshot = incomplete_snapshot or saved_geometry
            return []

    def path_list(record, field):
        nonlocal incomplete_snapshot
        rows = record.get(field, [])
        if not isinstance(rows, list):
            incomplete_snapshot = incomplete_snapshot or saved_geometry
            return []
        return rows

    if saved_geometry:
        outline = display_rows(snapshot.get("outline", []), 2, 3)
        rebars = display_rows(snapshot.get("rebars", []), 3)
        tie_geometry = snapshot.get("ties", {})
        if isinstance(tie_geometry, dict):
            ties = [path for rows in path_list(tie_geometry, "paths")
                    if (path := display_rows(rows, 2, 3))]
            for rows in path_list(tie_geometry, "segments"):
                segment = display_rows(rows, 2, 2)
                if len(segment) == 2:
                    segments.append(segment)
                else:
                    incomplete_snapshot = True
            tie_note = str(tie_geometry.get("note") or "")
            layout = str(tie_geometry.get("layout") or "")
        else:
            incomplete_snapshot = True
        confinement_model = str(snapshot.get("confinement_model") or "")
        if isinstance(tie_geometry, dict) and tie_geometry.get("custom"):
            if confinement_model == "Mander" and sec is not None:
                # Mander ignores stored hoops; redraw from the layout when the model still matches.
                found = _mander_layout_ties(sec, outline)
                if found is not None:
                    sizes = getattr(model, "rebar_sizes", None) or []
                    dia_lookup = {r["id"]: r["diameter"] for r in sizes}
                    redo = section_tie_geometry(found[0], found[1], dia_lookup, opensees=True,
                                                confinement_model="Mander")
                    ties = [path for rows in redo.get("paths", []) if (path := display_rows(rows, 2, 3))]
                    segments = [segment for rows in redo.get("segments", [])
                                if len(segment := display_rows(rows, 2, 2)) == 2]
                    tie_note = str(redo.get("note") or "")
                    layout = str(redo.get("layout") or layout)
                else:
                    tie_note = (tie_note + " " if tie_note else "") + (
                        "Saved hoop coordinates are not used by Mander; re-run the analysis to redraw from the layout.")
            elif ties and len(outline) >= 3:
                ox, oy = [p[0] for p in outline], [p[1] for p in outline]
                tx, ty = [p[0] for t in ties for p in t], [p[1] for t in ties for p in t]
                if ((max(tx) - min(tx)) < 0.5 * (max(ox) - min(ox)) or
                        (max(ty) - min(ty)) < 0.5 * (max(oy) - min(oy))):
                    tie_note = (tie_note + " " if tie_note else "") + (
                        "Saved hoops cover only part of the section; check the hoop coordinates.")
    elif sec is not None:
        try:
            outline = [(float(p[0]), float(p[1])) for p in (sec.get_shape_coords() or [])]
        except Exception:
            outline = []
        reinforcement = getattr(sec, "reinforcement", None)
        sizes = getattr(model, "rebar_sizes", None) or []
        try:
            from core.properties import RectangularSection, compute_rebar_positions
            if (isinstance(sec, RectangularSection) and reinforcement is not None
                    and getattr(reinforcement, "config", None) == "rectangular"
                    and getattr(reinforcement, "design_type", None) == "column"):
                long_dia = next((r["diameter"] for r in sizes if r["id"] == reinforcement.long_bar_size), .02)
                tie_dia = next((r["diameter"] for r in sizes if r["id"] == reinforcement.tie_bar_size), .01)
                along2, along3 = opensees_rectangular_bar_stations(sec.b, sec.h, reinforcement, tie_dia, long_dia)
                # Section frame, as in the preview: y = width direction (horizontal), z = depth direction (vertical).
                rebars = [(y, z, long_dia) for y in along2 for z in (along3[-1], along3[0])]
                rebars.extend((y, z, long_dia) for z in along3[1:-1] for y in (along2[0], along2[-1]))
            else:
                rebars = [(float(y), float(z), float(dia)) for y, z, dia in compute_rebar_positions(sec, sizes)]
        except Exception:
            rebars = []
        try:
            shape = _section_shape(sec)
            dia_lookup = {r["id"]: r["diameter"] for r in sizes}
            nl_model = getattr(getattr(getattr(sec, "material", None), "nonlinear", None),
                               "os_confinement_model", None)
            tie_geometry = section_tie_geometry(shape, reinforcement, dia_lookup, opensees=True,
                                                confinement_model=nl_model)
            ties = [path for rows in tie_geometry.get("paths", [])
                    if (path := display_rows(rows, 2, 3))]
            segments = [segment for rows in tie_geometry.get("segments", [])
                        if len(segment := display_rows(rows, 2, 2)) == 2]
            tie_note = str(tie_geometry.get("note") or "")
            layout = str(tie_geometry.get("layout") or "")
        except Exception:
            tie_note = "Tie geometry is unavailable for this section."
        nl = getattr(getattr(sec, "material", None), "nonlinear", None)
        if nl is not None:
            confinement_model = str(getattr(nl, "os_confinement_model", "Mander") or "Mander")
    # Recorded cells and section outlines must share the recorder's map frame.
    # Convert both the saved drawing and the fallback current-model drawing.
    if saved_geometry or sec is not None:
        pts = pts[:, ::-1]
        outline = [(z, y) for y, z in outline]
        rebars = [(z, y, dia) for y, z, dia in rebars]
        ties = [[(z, y) for y, z in path] for path in ties]
        segments = [[(z, y) for y, z in line] for line in segments]
    source = "Saved analysis geometry" if saved_geometry else "Current model geometry (older results)"
    reference = "saved analysis" if saved_geometry else "model's"
    layout_names = {"rect": "Rectangular", "rect_octagonal": "RO: outer + octagonal hoop",
                    "rect_interlocking": "RI: overlapping hoops", "rect_j_hooks": "RJ: perimeter hoop + open crossties", "circular": "Circular",
                    "hoop": "Circular hoop", "spiral": "Spiral"}
    notes = [source] if (saved_geometry or outline or rebars or ties or segments or tie_note) else []
    if incomplete_snapshot:
        notes.append("Saved reinforcement geometry is incomplete; recorded fibers remain visible.")
    if layout and (ties or segments):
        notes.append(layout_names.get(layout, layout))
    if confinement_model:
        notes.append("Confinement: " + {"ModifiedKentPark": "Modified Kent–Park",
                                       "SaatciogluRazvi": "Saatcioglu–Razvi"}.get(
                                           confinement_model, confinement_model))
    if tie_note:
        notes.append(tie_note)
    if confinement_model == "Mander" and (ties or segments):
        notes.append("Mander uses tie layout and counts; explicit paths/support lists do not alter confinement.")
    tie = ties[0] if ties else None
    path = Path(np.array(outline, float)) if len(outline) >= 3 else None

    def score(matrix):
        moved = pts @ np.asarray(matrix, float).T
        parts, hits = [], []
        if rebars:
            hits = _match_rebars(moved, area, rebars)
            parts.append(sum(h is not None for h in hits) / len(rebars))
        if path is not None and len(moved):
            parts.append(float(np.mean(path.contains_points(moved))))
        return (float(np.mean(parts)) if parts else None), hits

    warning, use_hits = None, []
    if len(pts) and (rebars or path is not None):
        results = [score(matrix) for _name, matrix in _FRAME_OPS]
        scores = [r[0] for r in results]
        best = int(np.argmax(scores))
        if scores[0] >= scores[best] - 0.02:
            best = 0
        if best != 0 and scores[best] >= 0.8:
            warning = (f"Fiber positions do not line up with the {reference} section outline / rebar layout "
                       f"as plotted, but they do when the fibers are {_FRAME_OPS[best][0]}. "
                       "Check the OpenSees recorder's y/z convention "
                       "(assumed: y = -local 3, z = local 2).")
            use_hits = results[best][1]
        else:
            use_hits = results[0][1]
            if scores[0] < 0.8:
                detail = ("The recorder wrote inconsistent geometry." if saved_geometry else
                          "The section may have changed since the analysis ran, or the recorder wrote different geometry.")
                warning = (f"Fiber positions only partly agree with the {reference} section outline / rebar "
                           f"layout ({100 * scores[0]:.0f}% match, no orientation fits). " + detail)
    kinds = [_explicit_kind(f) for f in fibers]
    for hit in use_hits:
        if hit is not None:
            kinds[hit] = "Rebar"
    matched_bars = sum(h is not None for h in use_hits)
    know_concrete = bool(rebars) and matched_bars >= 0.5 * len(rebars)
    kinds = [k or ("Concrete" if know_concrete else "Fiber") for k in kinds]
    cells = build_fiber_cells(fibers, kinds)
    if not saved_geometry and sec is None:
        cells = _cells_in_map_frame(cells, fibers)
    return {"xy": pts, "area": area, "kind": kinds, "tags": [_tag_text(f) for f in fibers],
            "cells": cells, "cell_paths": [Path(cell) if cell is not None else None for cell in cells],
            "outline": outline, "rebars": rebars, "tie": tie, "ties": ties, "segments": segments,
            "geometry_note": " · ".join(notes), "saved_geometry": saved_geometry,
            "name": str(section.get("section_name") or getattr(sec, "name", "") or ""),
            "warning": warning}

def draw_fiber_map(figure, ax, geo, fibers, scale=1.0, show_ties=True):
    """Draw shared section geometry and mesh without result/history controls.

    Planned meshes and recorded meshes use the same cells, colors, ties and
    local-coordinate display. Return artists needed by interactive controls.
    """
    points = geo["xy"] * scale
    sizes = 10 + 70 * (geo["area"] / max(float(geo["area"].max()), 1e-30))
    ax.clear()
    style_plot_axes(figure, ax)
    pal = section_map_palette()
    ax.set_facecolor(pal["bg"])
    ax.grid(False)
    ax.set_xticks([])
    ax.set_yticks([])
    xs, ys = list(points[:, 0]), list(points[:, 1])
    if geo["outline"]:
        outline = np.asarray(geo["outline"], float) * scale
        ax.add_patch(Polygon(outline, closed=True, facecolor=pal["fill"],
                             edgecolor=pal["outline"], lw=2, zorder=1))
        xs += list(outline[:, 0])
        ys += list(outline[:, 1])
    tie_artists = []
    tie_paths = geo.get("ties") or ([geo["tie"]] if geo.get("tie") else [])
    for tie_path in tie_paths:
        artist = Polygon(np.asarray(tie_path, float) * scale, closed=True, fill=False,
                         edgecolor=pal["tie"], lw=1.6, ls="--", zorder=3,
                         visible=show_ties)
        ax.add_patch(artist)
        tie_artists.append(artist)
    for segment in geo.get("segments", []):
        coords = np.asarray(segment, float) * scale
        artist, = ax.plot(coords[:, 0], coords[:, 1], color=pal["tie"], lw=1.6,
                          ls="--", zorder=3, visible=show_ties)
        tie_artists.append(artist)
    for rx, ry, dia in geo["rebars"]:
        # The recorded bar cell already draws this bar; avoid a second, red symbol.
        if not any(kind == "Rebar" and cell is not None
                   and np.linalg.norm(point - (rx, ry)) <= max(dia * 0.1, 1e-8)
                   for kind, cell, point in zip(geo["kind"], geo["cells"], geo["xy"])):
            ax.add_patch(Circle((rx * scale, ry * scale), max(dia / 2.0, 1e-4) * scale,
                                facecolor=pal["bar"], edgecolor="#000000", lw=0.8, zorder=3))
        xs.append(rx * scale)
        ys.append(ry * scale)
    ax.axhline(0, color=pal["axis"], alpha=0.14, lw=1, zorder=0)
    ax.axvline(0, color=pal["axis"], alpha=0.14, lw=1, zorder=0)
    tags = geo["tags"]
    order = {tag: n for n, tag in enumerate(dict.fromkeys(tags))}
    base = np.asarray(to_rgba(pal["bg"])[:3])
    if geo["outline"]:
        fill = to_rgba(pal["fill"])
        base = fill[3] * np.asarray(fill[:3]) + (1 - fill[3]) * base
    colors = []
    for i, tag in enumerate(tags):
        color = to_rgba(TAG_COLORS[order[tag] % len(TAG_COLORS)])
        # Bake the soft concrete tint into an opaque color so the legend matches it.
        colors.append(tuple(0.20 * np.asarray(color[:3]) + 0.80 * base)
                      if geo["kind"][i] != "Rebar" and geo["cells"][i] is not None else color)
    for rebar in (False, True):
        members = [i for i, cell in enumerate(geo["cells"])
                   if cell is not None and (geo["kind"][i] == "Rebar") == rebar]
        if members:
            polygons = [geo["cells"][i] * scale for i in members]
            ax.add_collection(PolyCollection(
                polygons, facecolors=[colors[i] for i in members],
                edgecolors=to_rgba(pal["text"], 0.8 if rebar else 0.6),
                linewidths=0.8 if rebar else 0.6, zorder=4 if rebar else 2))
            for polygon in polygons:
                xs.extend(polygon[:, 0])
                ys.extend(polygon[:, 1])
    fallback = [i for i, cell in enumerate(geo["cells"]) if cell is None]
    if fallback:
        ax.scatter(points[fallback, 0], points[fallback, 1], s=sizes[fallback],
                   c=[colors[i] for i in fallback], edgecolors="none", zorder=4)
    handles = []
    for tag, n in order.items():
        members = [i for i, t in enumerate(tags) if t == tag]
        name = str(fibers[members[0]].get("material_name") or f"Tag {tag}")
        if all(geo["kind"][i] == "Rebar" for i in members):
            name += " (rebar)"
        meshed = [i for i in members if geo["cells"][i] is not None and geo["kind"][i] != "Rebar"]
        if meshed:
            handles.append(Patch(facecolor=colors[meshed[0]], edgecolor=to_rgba(pal["text"], 0.6), label=name))
        else:
            handles.append(Line2D([], [], marker="o", ls="", color=colors[members[0]], label=name))
    if tie_artists:
        handles.append(Line2D([], [], color=pal["tie"], lw=1.6, ls="--",
                              label="Ties" if show_ties else "Ties (hidden)"))
    legend = ax.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, 1.02),
                       ncol=2, fontsize=7, borderaxespad=0, handlelength=1.7,
                       columnspacing=.9)
    style_legend(legend)
    tie_legend_label = legend.get_texts()[-1] if tie_artists else None

    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    pad = 0.12 * max(x1 - x0, y1 - y0, 1e-6)
    ax.set_xlim(x0 - pad, x1 + pad)
    ax.set_ylim(y0 - pad - 0.30 * (y1 - y0), y1 + pad)      # clear band under the section for the axes triad
    ax.set_aspect("equal", adjustable="datalim")
    parts = [geo["name"]]
    if geo["rebars"]:
        parts.append(f"{len(geo['rebars'])} bar(s)")
    parts.append(f"{len(fibers)} fiber(s)")
    ax.text(0.02, 0.02, "  --  ".join(p for p in parts if p), transform=ax.transAxes,
            fontsize=7, color=pal["text"], ha="left", va="bottom")
    # Axes triad as SAP2000 draws it: local 2 up, local 3 to the left. Arm lengths are in
    # points, so both arrows are the same size whatever the plot's aspect ratio.
    ox, oy, arm = 0.92, 0.05, 22
    arrow = dict(arrowstyle="<-", color=pal["text"], lw=1.4, shrinkA=0, shrinkB=0)
    for dx, dy, label, lx, ly, ha, va in ((0, arm, "2", 0, arm + 3, "center", "bottom"),
                                          (-arm, 0, "3", -(arm + 4), 0, "right", "center")):
        ax.annotate("", xy=(ox, oy), xycoords="axes fraction", xytext=(dx, dy),
                    textcoords="offset points", arrowprops=arrow, annotation_clip=False)
        ax.annotate(label, xy=(ox, oy), xycoords="axes fraction", xytext=(lx, ly),
                    textcoords="offset points", fontsize=8, color=pal["text"],
                    ha=ha, va=va, annotation_clip=False)
    return {"points": points, "sizes": sizes, "tie_artists": tie_artists,
            "tie_legend_label": tie_legend_label, "palette": pal}


def _load_opensees_case(path, case_name):
    """Load an engine-tagged case with section metadata, preserving saved order."""
    try:
        with open(path, encoding="utf-8-sig") as stream:
            data = json.load(stream)
    except (OSError, ValueError, TypeError):
        return None
    from core.opensees_port.os_th_results import is_opensees_th
    transient = isinstance(data,dict) and is_opensees_th(data.get("info"))
    if not isinstance(data, dict) or (data.get("status") != "SUCCESS" and not (transient and data.get("status")=="INCOMPLETE")):
        return None
    info = data.get("info")
    if not isinstance(info, dict) or (info.get("type") != "Nonlinear Static" and not transient):
        return None
    if info.get("engine") != "opensees":
        return None
    raw_sections = info.get("opensees_hinge_sections")
    if not isinstance(raw_sections, dict) or not raw_sections:
        return None
    warnings = []
    if info.get("failed_steps") or (transient and data.get("status") == "INCOMPLETE"):
        warnings.append("Analysis stopped early. These are partial results through the last converged state.")
    for source in ("opensees_hinge_warnings", "hinge_warnings"):
        values = info.get(source) or []
        if isinstance(values, str):
            values = [values]
        if isinstance(values, list):
            warnings.extend(str(value) for value in values)
    sections = {}
    for key, section in raw_sections.items():
        if not isinstance(section, dict) or section.get("element_id") is None:
            warnings.append(f"Section {key}: invalid section metadata.")
            continue
        fibers = section.get("fibers", [])
        if not isinstance(fibers, list) or any(
            not isinstance(fiber, dict)
            or any(_number(fiber.get(field)) is None for field in ("y", "z", "area"))
            or float(fiber["area"]) <= 0
            for fiber in fibers
        ):
            warnings.append(f"Section {key}: invalid fiber geometry; this section was skipped.")
            continue
        sections[str(key)] = section
    if not sections:
        return None
    raw_steps = data.get("saved_states")
    steps = []
    if isinstance(raw_steps, list):
        for index, state in enumerate(raw_steps):
            state = state if isinstance(state, dict) else {}
            records = state.get("hinge_states")
            steps.append({
                "step": state.get("step", index),
                **({"time_s":state.get("time_s")} if transient else {}),
                "factor": state.get("load_factor", state.get("factor")),
                "records": records if isinstance(records, dict) else {},
            })
    has_record = any(any(key in step["records"] for key in sections) for step in steps)
    if has_record:
                                                                                 
        steps = [step for step in steps if any(key in step["records"] for key in sections)]
    final_records = data.get("hinge_states")
    if not has_record and isinstance(final_records, dict):
        steps = [{"step": "Final", "factor": None, "records": final_records}]
        has_record = any(key in final_records for key in sections)
    if not has_record:
        return None
    return {"case_name": case_name, "sections": sections, "steps": steps,
            "warnings": warnings, "validity": loaded_validity(info.get("opensees_fiber_validity"))}

def _section_history(case, key):
    """Use NaN rows for unrecorded data so matplotlib displays honest gaps."""
    section = case["sections"][key]
    count, fibers = len(case["steps"]), len(section.get("fibers", []))
    deformations = np.full((count, 3), np.nan)
    forces = np.full((count, 3), np.nan)
    strains = np.full((count, fibers), np.nan)
    stresses = np.full((count, fibers), np.nan)
    missing_section = missing_fiber = 0
    for index, step in enumerate(case["steps"]):
        record = step["records"].get(key)
        record = record if isinstance(record, dict) else {}
        deformation = _vector(record.get("section_deformation"), 3)
        force = _vector(record.get("section_force"), 3)
        if deformation is not None:
            deformations[index] = deformation[:3]
        if force is not None:
            forces[index] = force[:3]
        if deformation is None or force is None:
            missing_section += 1
        strain = _vector(record.get("fiber_strain"), fibers, exact=True)
        stress = _vector(record.get("fiber_stress"), fibers, exact=True)
        if fibers and strain is not None:
            strains[index] = strain
        if fibers and stress is not None:
            stresses[index] = stress
        if fibers and (strain is None or stress is None):
            missing_fiber += 1
    return {"d": deformations, "force": forces, "strain": strains,
            "stress": stresses, "missing_section": missing_section,
            "missing_fiber": missing_fiber}

class _Blitter:
    """Redraws only the animated artists (trail + selected-state marker) over a cached background,
    so moving the slider never redraws the whole figure."""

    def __init__(self, canvas, axes):
        self.canvas, self.axes = canvas, axes
        self.artists = []
        self.background = None
        canvas.mpl_connect("draw_event", self._on_draw)

    def reset(self, artists):
        self.artists = list(artists)
        self.background = None

    def _draw_artists(self):
        for artist in self.artists:
            self.axes.draw_artist(artist)

    def _on_draw(self, _event=None):
        self.background = self.canvas.copy_from_bbox(self.canvas.figure.bbox)
        self._draw_artists()

    def update(self):
        canvas = self.canvas
        if self.background is None:
            canvas.draw_idle()
            return
        try:
            canvas.restore_region(self.background)
            self._draw_artists()
            canvas.blit(canvas.figure.bbox)
        except Exception:
            self.background = None
            canvas.draw_idle()

def _fmt(value):
    return f"{value:.6g}" if math.isfinite(value) else "Unavailable"

class OpenSeesHingeResultsDialog(QDialog):
    """Section/hinge and fiber histories from OpenSees, without native backbones."""

    def __init__(self, parent, model, base_name, case_paths,
                 selected_element_ids=None, animation_manager=None):
        super().__init__(parent)
        self.setWindowTitle("Section response — OpenSees")
        self.resize(1120, 800)
        apply_dialog_style(self)
        self.model = model
        self.base_name = base_name
        self._selected_ids = {str(value) for value in (selected_element_ids or [])}
        self._cases = {}
        self._histories = {}
        self._geo_cache = {}
        self._fiber_index = 0
        self._ring = None
        self.build_warnings = []
        for name, path in case_paths.items():
            case = _load_opensees_case(path, name)
            if case is not None:
                self._cases[name] = case
        self.status = "ok" if self._cases else "no_hinge_results"
        if self.status != "ok":
            self.build_warnings = [
                "No available OpenSees nonlinear result contains recorded "
                "section responses. Run the OpenSees analysis again to record them."
            ]
            return
        self._build_ui()

    def _build_ui(self):
        self._map_key = None
        self._ring = None
        self._dirty = {"section": True, "fiber": True}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._render)
        root = QVBoxLayout(self)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.viewport().setAutoFillBackground(False)
        content = QWidget()
        content.setObjectName("sectionResponseScrollBody")
        content.setStyleSheet("#sectionResponseScrollBody { background: transparent; }")
        content.setMinimumWidth(900)
        outer = QVBoxLayout(content)
        outer.setContentsMargins(0, 0, 8, 0)
        self.scroll_area.setWidget(content)
        root.addWidget(self.scroll_area, 1)
        top = QGridLayout()
        self.combo_case = QComboBox()
        self.combo_case.addItems(sorted(self._cases))
        self.combo_section = QComboBox()
        self.chk_selected_only = QCheckBox("Only sections on selected frames")
        self.chk_selected_only.setEnabled(bool(self._selected_ids))
        self.combo_units = QComboBox()
        self.combo_units.addItems(list(UNIT_SYSTEMS))
        self.combo_units.setCurrentText("kN, m, C")
        top.addWidget(QLabel("Load case"), 0, 0)
        top.addWidget(self.combo_case, 0, 1)
        top.addWidget(QLabel("Units"), 0, 2)
        top.addWidget(self.combo_units, 0, 3)
        top.addWidget(QLabel("Section"), 1, 0)
        top.addWidget(self.combo_section, 1, 1, 1, 3)
        top.addWidget(self.chk_selected_only, 2, 1, 1, 3)
        outer.addLayout(top)
        self.lbl_section = QLabel()
        self.lbl_section.setWordWrap(True)
        outer.addWidget(self.lbl_section)
        self.lbl_limits = QLabel()
        self.lbl_limits.setWordWrap(True)
        outer.addWidget(self.lbl_limits)
        self.section_details = DetailsPanel("Section details")
        outer.addWidget(self.section_details)
        step_row = QHBoxLayout()
        step_row.addWidget(QLabel("Saved state"))
        self.slider_step = QSlider(Qt.Orientation.Horizontal)
        self.spin_step = QSpinBox()
        self.lbl_step = QLabel()
        step_row.addWidget(self.slider_step, 1)
        step_row.addWidget(self.spin_step)
        step_row.addWidget(self.lbl_step)
        outer.addLayout(step_row)
        self.lbl_warning = QLabel()
        self.lbl_warning.setWordWrap(True)
        self.lbl_warning.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.lbl_warning)
        self.warning_details = DetailsPanel("Warnings")
        self.warning_details.hide()
        outer.addWidget(self.warning_details)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_section_tab(), "Section response")
        self.tabs.addTab(self._build_fiber_tab(), "Fiber Response")
        self.tabs.setMinimumHeight(500)
        outer.addWidget(self.tabs, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        footer.addWidget(close)
        root.addLayout(footer)
        for control in (self.combo_case, self.combo_section, self.combo_units,
                        self.combo_dof, self.slider_step, self.spin_step):
            control.installEventFilter(self)
        self.combo_case.currentIndexChanged.connect(self._case_changed)
        self.combo_section.currentIndexChanged.connect(self._section_changed)
        self.chk_selected_only.toggled.connect(self._populate_sections)
        self.combo_units.currentIndexChanged.connect(self._units_changed)
        self.slider_step.valueChanged.connect(self._step_changed)
        self.spin_step.valueChanged.connect(self._step_changed)
        self.tabs.currentChanged.connect(lambda _i: self._render())
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(120)
        self._relayout_timer.timeout.connect(self._relayout_all)
        for canvas in (self.h_canvas, self.f_canvas, self.s_canvas):
            canvas.mpl_connect("resize_event", lambda _event: self._relayout_timer.start())
        self._case_changed()
        on_theme_changed(self._on_theme_changed)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel:
            if not isinstance(watched, QComboBox) or not watched.view().isVisible():
                # Scroll the body without changing the displayed case, units or state.
                QCoreApplication.sendEvent(self.scroll_area.viewport(), event)
                return True
        return super().eventFilter(watched, event)

    def _on_theme_changed(self, _name):
        """Light/Dark switched while open: restyle widgets and rebuild every plot."""
        apply_dialog_style(self)
        self._style_fiber_table()
        self._map_key = None
        self._refresh()

    def _style_fiber_table(self):
        self.f_table.setStyleSheet(f"QTableWidget {{ color: {COLORS['text_primary']}; }}")

    def done(self, r):
        off_theme_changed(self._on_theme_changed)
        super().done(r)

    @staticmethod
    def _relayout(figure):
        try:
            figure.tight_layout()
        except Exception:
            pass

    def _relayout_all(self):
        for figure, canvas in ((self.h_fig, self.h_canvas), (self.f_fig, self.f_canvas),
                               (self.s_fig, self.s_canvas)):
            if canvas.isVisible():
                self._relayout(figure)
                canvas.draw_idle()

    @staticmethod
    def _plot():
        figure = Figure(figsize=(5, 4))
        canvas = FigureCanvas(figure)
        # Let the scroll body use the chart minimum, not Matplotlib's size hint.
        canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        canvas.setMinimumHeight(300)
        axes = figure.add_subplot(111)
        style_plot_axes(figure, axes)
        return figure, canvas, axes

    def _build_section_tab(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        row = QHBoxLayout()
        self.combo_dof = QComboBox()
        self.combo_dof.addItems(["M2", "M3"])
        self.chk_rotation = QCheckBox("End-section rotation contribution (curvature × Lp)")
        self.chk_rotation.setToolTip("At a Radau hinge end station, curvature times its integration weight Lp is this section's contribution to rotation. It is not the total end-region or plastic rotation.")
        row.addWidget(QLabel("Bending axis"))
        row.addWidget(self.combo_dof)
        row.addWidget(self.chk_rotation)
        row.addStretch(1)
        export = QPushButton("Export section history…")
        export.clicked.connect(lambda: self._export(False))
        row.addWidget(export)
        layout.addLayout(row)
        self.h_fig, self.h_canvas, self.h_ax = self._plot()
        self.h_nav = PlotNavigator(self.h_canvas, self.h_ax)
        self._h_blit = _Blitter(self.h_canvas, self.h_ax)
        layout.addWidget(self.h_canvas, 1)
        self.lbl_response = QLabel()
        self.lbl_response.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.lbl_response)
        self.combo_dof.currentIndexChanged.connect(self._refresh)
        self.chk_rotation.toggled.connect(self._refresh)
        return widget

    def _build_fiber_tab(self):
        widget = QWidget()
        layout = QHBoxLayout(widget)
        left = QVBoxLayout()
        self.f_table = QTableWidget(0, 8)
        self._style_fiber_table()
        self.f_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.f_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.f_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.f_table.setMinimumHeight(150)
        self.f_table.verticalHeader().setVisible(False)
        self.f_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.f_table.itemSelectionChanged.connect(self._fiber_selected)
        left.addWidget(self.f_table, 2)
        self.s_fig, self.s_canvas, self.s_ax = self._plot()
        self.s_canvas.setMinimumHeight(240)
        self.s_canvas.mpl_connect("button_press_event", self._map_clicked)
        self.s_nav = PlotNavigator(self.s_canvas, self.s_ax, pan_buttons=(2, 3))
        self.s_canvas.setToolTip("Left-click: pick a fiber cell (rebar first; click it again for the concrete under it)   |   "
                                 "Mouse wheel: zoom   |   Right/middle-drag: pan   |   Double-click: reset view")
        left.addWidget(self.s_canvas, 3)
        map_controls = QHBoxLayout()
        self.btn_centroids = QPushButton("Show centroids")
        self.btn_centroids.setCheckable(True)
        self.btn_centroids.setFixedHeight(28)
        self.btn_centroids.setToolTip("Show the recorded centroid of each fiber.")
        self.btn_centroids.toggled.connect(self._centroids_toggled)
        map_controls.addWidget(self.btn_centroids)
        self.chk_show_ties = QCheckBox("Show ties")
        self.chk_show_ties.setChecked(True)
        self.chk_show_ties.setToolTip("Show hoop centerlines and cross-ties. Concrete fiber colors show the recorded materials.")
        self.chk_show_ties.toggled.connect(self._ties_toggled)
        map_controls.addWidget(self.chk_show_ties)
        map_controls.addStretch()
        left.addLayout(map_controls)
        self.lbl_geometry = QLabel()
        self.lbl_geometry.setWordWrap(True)
        self.lbl_geometry.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        left.addWidget(self.lbl_geometry)
        layout.addLayout(left, 4)
        right = QVBoxLayout()
        self.f_fig, self.f_canvas, self.f_ax = self._plot()
        self.f_nav = PlotNavigator(self.f_canvas, self.f_ax)
        self._f_blit = _Blitter(self.f_canvas, self.f_ax)
        right.addWidget(self.f_canvas, 1)
        self.lbl_fiber = QLabel()
        self.lbl_fiber.setWordWrap(True)
        self.lbl_fiber.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.addWidget(self.lbl_fiber)
        self.btn_export_fiber = QPushButton("Export selected fiber history…")
        self.btn_export_fiber.clicked.connect(lambda: self._export(True))
        right.addWidget(self.btn_export_fiber)
        layout.addLayout(right, 5)
        return widget

    def _case(self):
        return self._cases.get(self.combo_case.currentText())

    def _section(self):
        case, key = self._case(), self.combo_section.currentData()
        return case["sections"].get(key) if case else None

    def _history(self):
        key = self.combo_section.currentData()
        case = self._case()
        if not case or key is None:
            return None
        cache_key = (case["case_name"], key)
        if cache_key not in self._histories:
            self._histories[cache_key] = _section_history(case, key)
        return self._histories[cache_key]

    def _units(self):
        units = make_unit_converter(self.combo_units.currentText())
        return {"L": units.length_scale, "F": units.force_scale,
                "M": units.force_scale * units.length_scale,
                "S": units.force_scale / units.length_scale ** 2,
                "length": units.length_unit_name,
                "moment": f"{units.force_unit_name}·{units.length_unit_name}",
                "stress": f"{units.force_unit_name}/{units.length_unit_name}²"}

    def _case_changed(self, *_):
        count = len(self._case()["steps"])
        for widget in (self.slider_step, self.spin_step):
            widget.blockSignals(True)
            widget.setRange(0, max(0, count - 1))
            widget.setValue(count - 1)
            widget.blockSignals(False)
        self._populate_sections()

    def _populate_sections(self, *_):
        case = self._case()
        old_key = self.combo_section.currentData()
        self.combo_section.blockSignals(True)
        self.combo_section.clear()
        for key, section in case["sections"].items():
            if self.chk_selected_only.isChecked() and str(section["element_id"]) not in self._selected_ids:
                continue
            text = (f"Frame {section['element_id']} — {section.get('section_name', 'Section')} "
                    f"— integration point {section.get('section_index', '?')} "
                    f"(element {section.get('element_tag', '?')})")
            self.combo_section.addItem(text, key)
        old_index = self.combo_section.findData(old_key)
        if old_index >= 0:
            self.combo_section.setCurrentIndex(old_index)
        self.combo_section.blockSignals(False)
        self._section_changed()

    def _section_changed(self, *_):
        self._fiber_index = 0
        section = self._section()
        length = _number(section.get("hinge_length_m")) if section else None
        valid_length = length is not None and length > 0
        self.chk_rotation.blockSignals(True)
        self.chk_rotation.setEnabled(valid_length)
        if not valid_length:
            self.chk_rotation.setChecked(False)
        self.chk_rotation.blockSignals(False)
        self._populate_fibers()
        self._refresh()

    def _units_changed(self, *_):
        self._populate_fibers()
        self._refresh()

    def _centroids_toggled(self, checked):
        markers = getattr(self, "_centroid_markers", None)
        if markers is not None:
            markers.set_visible(checked)
            self.s_canvas.draw_idle()

    def _ties_toggled(self, checked):
        for artist in getattr(self, "_tie_artists", []):
            artist.set_visible(checked)
        label = getattr(self, "_tie_legend_label", None)
        if label is not None:
            label.set_text("Ties" if checked else "Ties (hidden)")
        self.s_canvas.draw_idle()

    def _geometry(self):
        """Cached map geometry (positions, kinds, model outline/rebar) of the selected section."""
        case, section = self._case(), self._section()
        if not case or section is None or not section.get("fibers"):
            return None
        key = (case["case_name"], self.combo_section.currentData())
        if key not in self._geo_cache:
            self._geo_cache[key] = _build_geometry(self.model, section)
        return self._geo_cache[key]

    def _populate_fibers(self):
        section, units = self._section(), self._units()
        fibers = section.get("fibers", []) if section else []
        geo = self._geometry()
        self.f_table.blockSignals(True)
        self.f_table.setUpdatesEnabled(False)
        self.f_table.setHorizontalHeaderLabels([
            "Fiber", "Kind", "Material tag", f"Coord 2 ({units['length']})",
            f"Coord 3 ({units['length']})", f"Area ({units['length']}²)",
            "Strain", f"Stress ({units['stress']})",
        ])
        self.f_table.setRowCount(len(fibers))
        for row, fiber in enumerate(fibers):
            values = [str(row + 1), geo["kind"][row], geo["tags"][row],
                      f"{float(fiber['z']) * units['L']:.6g}",
                      f"{-float(fiber['y']) * units['L']:.6g}",
                      f"{fiber['area'] * units['L'] ** 2:.6g}", "—", "—"]
            for column, value in enumerate(values):
                self.f_table.setItem(row, column, QTableWidgetItem(value))
        self._fiber_index = min(self._fiber_index, max(0, len(fibers) - 1))
        if fibers:
            self.f_table.selectRow(self._fiber_index)
        self.f_table.resizeColumnsToContents()
        for column in (6, 7):
            self.f_table.setColumnWidth(column, max(self.f_table.columnWidth(column), 110))
        self.f_table.setUpdatesEnabled(True)
        self.f_table.blockSignals(False)
        self.btn_export_fiber.setEnabled(bool(fibers))

    def _step_changed(self, value):
        for widget in (self.slider_step, self.spin_step):
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)
        self._timer.start(0)                                                                     

    def _fiber_selected(self):
                                                                                            
        rows = self.f_table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if row != self._fiber_index:
            self._fiber_index = row
            self._dirty["fiber"] = True
            self._render()

    def _map_clicked(self, event):
        """Pick anywhere inside a cell, with rebar priority and repeat-click access to concrete."""
        geo = self._geometry()
        if event.inaxes is not self.s_ax or event.button != 1 or geo is None:
            return
        points = geo["xy"] * self._units()["L"]
        display = self.s_ax.transData.transform(points)
        distance = np.hypot(display[:, 0] - event.x, display[:, 1] - event.y)
        is_rebar = np.array([kind == "Rebar" for kind in geo["kind"]])
        radius = np.where(is_rebar, REBAR_PICK_PX, FIBER_PICK_PX)
        position = self.s_ax.transData.inverted().transform((event.x, event.y)) / self._units()["L"]
        in_cell = np.array([path is not None and path.contains_point(position)
                            for path in geo["cell_paths"]])
        # Small bars remain easy to click; only unreconstructed concrete uses marker picking.
        marker_pick = (is_rebar | np.array([cell is None for cell in geo["cells"]])) & (distance <= radius)
        inside = np.flatnonzero(in_cell | marker_pick)
        if inside.size == 0:
            nearest = int(np.argmin(distance))
            if distance[nearest] > PICK_FALLBACK_PX:
                return
            inside = np.array([nearest])
        order = sorted((int(i) for i in inside), key=lambda i: (not is_rebar[i], distance[i]))
        pick = order[0]
        if pick == self._fiber_index and is_rebar[pick]:
            below = [i for i in order if not is_rebar[i]]
            if below:
                pick = below[0]
        self.f_table.selectRow(pick)

    @staticmethod
    def _format(value):
        return f"{value:.6g}" if np.isfinite(value) else "Unavailable"

    @staticmethod
    def _init_history_axes(figure, axes, x, y):
        axes.clear()
        style_plot_axes(figure, axes)
        axes.xaxis.set_major_locator(MaxNLocator(nbins=5))
        line, = axes.plot(x, y, "o-", color=plot_color("history"), markersize=3, linewidth=1, label="Saved history")
        trail, = axes.plot([], [], "o-", color=plot_color("trail"), markersize=4, linewidth=1.5,
                           label="Through selected state", animated=True)
        mark, = axes.plot([], [], "o", color=plot_color("marker"), markersize=9, label="Selected state", animated=True)
        warn = axes.text(.5, .96, "Response unavailable at this saved state", ha="center", va="top",
                         transform=axes.transAxes, animated=True, visible=False,
                         color=COLORS["text_primary"], fontsize=9)
        if not (np.isfinite(x) & np.isfinite(y)).any():
            axes.text(.5, .5, "No recorded response for this selection", ha="center",
                      va="center", transform=axes.transAxes, color=COLORS["text_secondary"])
        style_legend(axes.legend(handles=[line, trail, mark], loc="best", fontsize=8))
        return {"trail": trail, "mark": mark, "warn": warn}

    @staticmethod
    def _move_history(art, x, y, index, blit):
        """Cheap per-step update: only the animated artists change."""
        art["trail"].set_data(x[:index + 1], y[:index + 1])
        ok = bool(np.isfinite(x[index]) and np.isfinite(y[index]))
        art["mark"].set_data([x[index]] if ok else [], [y[index]] if ok else [])
        art["warn"].set_visible(not ok)
        blit.update()

    def _tab_name(self):
        return "section" if self.tabs.currentIndex() == 0 else "fiber"

    def _refresh(self, *_):
        """Section / unit / axis changed: rebuild what is visible, mark the other tab stale."""
        self._dirty = {"section": True, "fiber": True}
        self._render()

    def _render(self):
        case, section = self._case(), self._section()
        index = self.spin_step.value()
        step = case["steps"][index]
        self.lbl_step.setText(f"Step {step['step']} · {index + 1} / {len(case['steps'])}")
        if step.get("time_s") is not None:
            self.lbl_step.setText(f"t = {step['time_s']:.3f} s · {index+1} / {len(case['steps'])}")
        if section is None:
            self.lbl_section.setText("No recorded sections match the selected-frame filter.")
            self.lbl_warning.setText("")
            self.lbl_limits.setText("")
            self.section_details.hide()
            self.warning_details.hide()
            self.lbl_response.setText("")
            self.lbl_fiber.setText("")
            self.lbl_geometry.setText("")
            self._tie_artists = []
            self._tie_legend_label = None
            self.chk_show_ties.setEnabled(False)
            for figure, axes, canvas in ((self.h_fig, self.h_ax, self.h_canvas),
                                         (self.f_fig, self.f_ax, self.f_canvas),
                                         (self.s_fig, self.s_ax, self.s_canvas)):
                axes.clear()
                style_plot_axes(figure, axes)
                canvas.draw_idle()
            self._map_key = None
            return
        history, units = self._history(), self._units()
        if self._dirty.get("header", True) or self._header_key != (case["case_name"], self.combo_section.currentData(), self.combo_units.currentText()):
            self._update_header(case, section, history, units)
        tab = self._tab_name()
        if tab == "section":
            if self._dirty["section"]:
                self._rebuild_section(section, history, units)
                self._dirty["section"] = False
            self._step_section(history, units, index)
        else:
            if self._dirty["fiber"]:
                self._rebuild_fiber(case, section, history, units)
                self._dirty["fiber"] = False
            self._step_fiber(section, history, units, index)

    _header_key = None

    def _update_header(self, case, section, history, units):
        self._header_key = (case["case_name"], self.combo_section.currentData(), self.combo_units.currentText())
        self._dirty["header"] = False
        position = _number(section.get("position_m"))
        length = _number(section.get("hinge_length_m"))
        details = [str(section.get("integration", "Integration section"))]
        if position is not None:
            details.append(f"Position from element {section.get('element_tag', '?')} i-end: {position * units['L']:.6g} {units['length']}")
        if length is not None and length > 0:
            details.append(f"Lp: {length * units['L']:.6g} {units['length']}")
        else:
            details.append("Distributed section: response shown as moment–curvature")
        self.lbl_section.setText(f"Frame {section['element_id']}")
        self.lbl_limits.setText(material_limit_status(case.get("validity")))
        self.lbl_limits.setToolTip((case.get("validity") or {}).get("reason", ""))
        details.append("Recorded solver points. ABCDE hinge states are not defined for these OpenSees materials.")
        self.section_details.setText("\n".join(details))
        self.section_details.show()
        warnings = list(case["warnings"])
        geo = self._geometry()
        if geo is not None and geo["warning"]:
            warnings.insert(0, geo["warning"])
        if history["missing_section"]:
            warnings.append(f"Section responses are missing or invalid at {history['missing_section']} saved state(s).")
        if history["missing_fiber"]:
            warnings.append(f"Fiber responses are missing or invalid at {history['missing_fiber']} saved state(s).")
        if not section.get("fibers"):
            warnings.append("No fiber geometry was recorded for this section.")
        self.lbl_warning.setText(f"Recorded data warnings: {len(warnings)}. Some geometry or responses may be unavailable." if warnings else "")
        self.lbl_warning.setVisible(bool(warnings))
        self.warning_details.button.setText(f"Warnings ({len(warnings)})")
        self.warning_details.setText("\n".join(warnings))
        self.warning_details.setVisible(bool(warnings))

    def _rebuild_section(self, section, history, units):
        length = _number(section.get("hinge_length_m"))
        column, sign = (1, 1.0) if self.combo_dof.currentText() == "M2" else (2, -1.0)
        rotation = self.chk_rotation.isChecked() and self.chk_rotation.isEnabled()
        x = history["d"][:, column] * sign
        if rotation:
            x = x * length
            x_label = "End-section rotation contribution (rad)"
        else:
            x = x / units["L"]
            x_label = f"Curvature (1/{units['length']})"
        y = history["force"][:, column] * sign * units["M"]
        self._h_x, self._h_y, self._h_xlabel = x, y, x_label
        self._h_art = self._init_history_axes(self.h_fig, self.h_ax, x, y)
        self.h_ax.set_xlabel(x_label)
        self.h_ax.set_ylabel(f"{self.combo_dof.currentText()} ({units['moment']})")
        self.h_ax.set_title("Recorded section response", fontsize=9)
        first = (self._case().get("validity") or {}).get("first_exceedance")
        if first and first.get("section") == str(self.combo_section.currentData()):
            d, force = first.get("section_deformation"), first.get("section_force")
            if d and force:
                vx = d[column] * sign * (length if rotation else 1 / units["L"])
                vy = force[column] * sign * units["M"]
                self.h_ax.plot([vx], [vy], marker="X", markersize=9, linestyle="none",
                               color=COLORS.get("danger", "#c0392b"))
                self.h_ax.annotate(f"Ultimate strain: step {first['step']}", (vx, vy),
                                   xytext=(8, 8), textcoords="offset points", fontsize=8)
        self._relayout(self.h_fig)
        self._h_blit.reset(self._h_art.values())

    def _step_section(self, history, units, index):
        x, y = self._h_x, self._h_y
        force_unit = make_unit_converter(self.combo_units.currentText()).force_unit_name
        self.lbl_response.setText(
            f"{self.combo_dof.currentText()}: {_fmt(y[index])} {units['moment']}   |   "
            f"{self._h_xlabel}: {_fmt(x[index])}   |   "
            f"Axial force: {_fmt(history['force'][index, 0] * units['F'])} {force_unit}")
        self._move_history(self._h_art, x, y, index, self._h_blit)

    def _rebuild_fiber(self, case, section, history, units):
        fibers = section.get("fibers", [])
        self.f_ax.clear()
        style_plot_axes(self.f_fig, self.f_ax)
        if not fibers:
            self._f_art = None
            self._f_blit.reset([])
            self.s_ax.clear()
            style_plot_axes(self.s_fig, self.s_ax)
            self._map_key = None
            self.lbl_fiber.setText("Fiber responses are unavailable for this section.")
            self.lbl_geometry.setText("")
            self._tie_artists = []
            self._tie_legend_label = None
            self.chk_show_ties.setEnabled(False)
            self.f_canvas.draw_idle()
            self.s_canvas.draw_idle()
            return
        fiber_index = min(self._fiber_index, len(fibers) - 1)
        fx = history["strain"][:, fiber_index]
        fy = history["stress"][:, fiber_index] * units["S"]
        self._f_x, self._f_y, self._f_units = fx, fy, units
        self._f_art = self._init_history_axes(self.f_fig, self.f_ax, fx, fy)
        self.f_ax.set_xlabel("Strain")
        self.f_ax.set_ylabel(f"Stress ({units['stress']})")
        self.f_ax.set_title(f"Fiber {fiber_index + 1}: recorded stress–strain", fontsize=9)
        first = (case.get("validity") or {}).get("first_exceedance")
        if first and first.get("section") == str(self.combo_section.currentData()) and first.get("fiber") == fiber_index + 1:
            try:
                saved_steps = np.asarray([step["step"] for step in case["steps"]], dtype=float)
            except (ValueError, TypeError):
                saved_steps = np.full(len(fy), np.nan)
            finite = np.isfinite(fy) & np.isfinite(saved_steps)
            if finite.any() and saved_steps[finite][0] <= first["step"] <= saved_steps[finite][-1]:
                stress = np.interp(first["step"], saved_steps[finite], fy[finite])
                self.f_ax.plot([first["strain"]], [stress], marker="X", markersize=9, linestyle="none",
                               color=COLORS.get("danger", "#c0392b"))
                self.f_ax.annotate(f"Ultimate strain: step {first['step']} (stress interpolated)",
                                   (first["strain"], stress), xytext=(8, 8),
                                   textcoords="offset points", fontsize=8)
        self._relayout(self.f_fig)
        self._f_blit.reset(self._f_art.values())
        self._rebuild_map(case, section, units, fiber_index)

    def _rebuild_map(self, case, section, units, fiber_index):
        """Recorded fiber cell edges, reference reinforcement and the selected cell outline."""
        geo = self._geometry()
        fibers = section.get("fibers", [])
        scale = units["L"]
        points = geo["xy"] * scale
        sizes = 10 + 70 * (geo["area"] / max(float(geo["area"].max()), 1e-30))
        key = (case["case_name"], self.combo_section.currentData(), self.combo_units.currentText())
        if key == self._map_key and self._ring is not None:
            self._highlight_fiber(geo, scale, points, sizes, fiber_index)
            self.s_canvas.draw_idle()
            return
        self._map_key = key
        ax = self.s_ax
        rendered = draw_fiber_map(self.s_fig, ax, geo, fibers, scale, self.chk_show_ties.isChecked())
        pal = rendered["palette"]
        self._tie_artists = rendered["tie_artists"]
        self._tie_legend_label = rendered["tie_legend_label"]
        self.chk_show_ties.setEnabled(bool(self._tie_artists))
        self.lbl_geometry.setText(geo.get("geometry_note", ""))
        self._ring = ax.scatter([points[fiber_index, 0]], [points[fiber_index, 1]],
                                s=sizes[fiber_index] * 3 + 60, facecolors="none",
                                edgecolors=pal["ring"], linewidths=1.6, zorder=5)
        self._cell_outline, = ax.plot([], [], color=pal["ring"], linewidth=2, zorder=5)
        self._centroid_markers = ax.scatter(points[:, 0], points[:, 1], s=7,
                                            color=pal["ring"], edgecolors="none", zorder=6,
                                            visible=self.btn_centroids.isChecked())
        self._highlight_fiber(geo, scale, points, sizes, fiber_index)
        self._relayout(self.s_fig)
        self.s_nav.mark_home()
        self.s_nav.user_zoomed = False
        self.s_canvas.draw_idle()

    def _highlight_fiber(self, geo, scale, points, sizes, fiber_index):
        cell = geo["cells"][fiber_index]
        self._ring.set_visible(cell is None)
        if cell is None:
            self._ring.set_offsets(points[[fiber_index]])
            self._ring.set_sizes([sizes[fiber_index] * 3 + 60])
            self._cell_outline.set_data([], [])
        else:
            closed = np.vstack((cell, cell[0])) * scale
            self._cell_outline.set_data(closed[:, 0], closed[:, 1])

    def _step_fiber(self, section, history, units, index):
        fibers = section.get("fibers", [])
        if not fibers or self._f_art is None:
            return
        strains = history["strain"][index].tolist()
        stresses = (history["stress"][index] * units["S"]).tolist()
        table = self.f_table
        table.setUpdatesEnabled(False)
        for row in range(len(fibers)):
            table.item(row, 6).setText(_fmt(strains[row]))
            table.item(row, 7).setText(_fmt(stresses[row]))
        table.setUpdatesEnabled(True)
        fiber_index = min(self._fiber_index, len(fibers) - 1)
        fx, fy = self._f_x, self._f_y
        self.lbl_fiber.setText(f"Fiber {fiber_index + 1}   |   Strain: {_fmt(fx[index])}   |   "
                               f"Stress: {_fmt(fy[index])} {units['stress']}")
        self._move_history(self._f_art, fx, fy, index, self._f_blit)

    def export_history(self, path, fiber=False):
        """Export recorded points in the selected display units; gaps are blank."""
        case, section, history = self._case(), self._section(), self._history()
        if section is None:
            raise ValueError("Select a section first.")
        if fiber and not section.get("fibers"):
            raise ValueError("No fibers are recorded for this section.")
        units = self._units()
        with open(path, "w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            common = ["case", "frame", "element_tag", "section_index", "saved_state", "step"]
            if fiber:
                writer.writerow(common + ["fiber", "kind", "material_tag", f"coord2_{units['length']}",
                                          f"coord3_{units['length']}", "strain", f"stress_{units['stress']}"])
            else:
                writer.writerow(common + ["axial_strain", f"curvature2_1/{units['length']}",
                    f"curvature3_1/{units['length']}", f"N_{make_unit_converter(self.combo_units.currentText()).force_unit_name}",
                    f"M2_{units['moment']}", f"M3_{units['moment']}", "end_section_rotation_contribution2_rad", "end_section_rotation_contribution3_rad"])
            length = _number(section.get("hinge_length_m"))
            for index, step in enumerate(case["steps"]):
                values = [case["case_name"], section["element_id"], section.get("element_tag"),
                          section.get("section_index"), index, step["step"]]
                if fiber:
                    fiber_record = section["fibers"][self._fiber_index]
                    geo = self._geometry()
                    values += [self._fiber_index + 1, geo["kind"][self._fiber_index],
                               fiber_record.get("material_tag"),
                               float(fiber_record["z"]) * units["L"],
                               -float(fiber_record["y"]) * units["L"],
                               history["strain"][index, self._fiber_index],
                               history["stress"][index, self._fiber_index] * units["S"]]
                else:
                    d, force = history["d"][index], history["force"][index]
                    values += [d[0], d[1] / units["L"], -d[2] / units["L"],
                               force[0] * units["F"], force[1] * units["M"], -force[2] * units["M"],
                               d[1] * length if length is not None and length > 0 else None,
                               -d[2] * length if length is not None and length > 0 else None]
                writer.writerow(["" if value is None or isinstance(value, (float, np.floating)) and not np.isfinite(value)
                                 else value for value in values])

    def _export(self, fiber):
        section = self._section()
        if section is None:
            return
        suffix = f"fiber_{self._fiber_index + 1}" if fiber else "section"
        default = (f"{self.base_name}_{self.combo_case.currentText()}_opensees_"
                   f"{section['element_id']}_{section.get('element_tag', '')}_"
                   f"{section.get('section_index', '')}_{suffix}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Export recorded OpenSees history", default, "CSV files (*.csv)")
        if not path:
            return
        try:
            self.export_history(path, fiber=fiber)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Export failed", str(error))

def show_opensees_hinge_results(window):
    """Engine-specific entry point; leave the native handler untouched."""
    import glob

    model = window.model
    if not model or not getattr(model, "file_path", None):
        QMessageBox.warning(window, "No Results", "Please run an OpenSees nonlinear static analysis first.")
        return
    base_name = os.path.splitext(model.file_path)[0]
    paths = getattr(model, "valid_result_paths", None) or glob.glob(f"{base_name}_*_results.json")
    prefix = os.path.basename(base_name) + "_"
    cases = {}
    for path in sorted(paths):
        filename = os.path.basename(path)
        if filename.startswith(prefix) and filename.endswith("_results.json"):
            name = filename[len(prefix):-len("_results.json")]
            if name:
                cases[name] = path
    previous = getattr(window, "_opensees_hinge_results_dlg", None)
    if previous is not None:
        if previous.isVisible():
            previous.raise_()
            previous.activateWindow()
            return
        previous.deleteLater()
        window._opensees_hinge_results_dlg = None
    dialog = OpenSeesHingeResultsDialog(
        window, model, base_name, cases,
        selected_element_ids=list(getattr(window, "selected_ids", [])),
        animation_manager=getattr(window.canvas, "animation_manager", None),
    )
    if dialog.status != "ok":
        QMessageBox.information(
            window, "No OpenSees Hinge / Section Results",
            "No recorded OpenSees fiber-section responses were found.\n\n"
            "Run a Nonlinear Static case using OpenSees and a frame section with supported "
            "reinforcement and nonlinear material data. Choose Multiple States for response "
            "curves; Final State Only shows the final recorded point.\n\n"
            "Existing result files must be regenerated with the updated OpenSees recorder.",
        )
        dialog.deleteLater()
        return
    window._opensees_hinge_results_dlg = dialog
    dialog.setWindowModality(Qt.WindowModality.NonModal)
    dialog.show()
