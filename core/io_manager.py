"""Bounded recent-project history and per-project viewport previews."""

import gzip
import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPolygonF

from core.properties import normalize_link_color, resolve_link_color


def _to_qcolor(val, fallback=(0.5, 0.5, 0.5, 1.0), alpha_override=None):
    if isinstance(val, str):
        qc = QColor(val)
        if qc.isValid():
            if alpha_override is not None:
                qc.setAlpha(int(round(max(0.0, min(1.0, alpha_override)) * 255)))
            return qc
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        try:
            rgb = [float(v) for v in val[:3]]
            if any(v > 1.0 for v in rgb):
                rgb = [v / 255.0 for v in rgb]
            a = float(val[3]) if len(val) >= 4 else 1.0
            if a > 1.0:
                a /= 255.0
            if alpha_override is not None:
                a = alpha_override
            return QColor(
                int(round(max(0.0, min(1.0, rgb[0])) * 255)),
                int(round(max(0.0, min(1.0, rgb[1])) * 255)),
                int(round(max(0.0, min(1.0, rgb[2])) * 255)),
                int(round(max(0.0, min(1.0, a)) * 255)),
            )
        except (TypeError, ValueError):
            pass
    r, g, b = fallback[:3]
    a = alpha_override if alpha_override is not None else (fallback[3] if len(fallback) >= 4 else 1.0)
    return QColor(int(round(r * 255)), int(round(g * 255)), int(round(b * 255)), int(round(a * 255)))


def _extract_thumbnail_geometry(model_or_data):
    """Extract lightweight (nodes, frames, areas, links, grid_lines) from a StructuralModel or .mf dict."""
    nodes = {}
    frames = []
    areas = []
    links = []
    grid_segs = []

    if isinstance(model_or_data, dict):
        sec_colors = {}
        for s in model_or_data.get("sections", []) or []:
            if isinstance(s, dict) and s.get("name"):
                sec_colors[s["name"]] = s.get("color")
        area_sec_colors = {}
        for s in model_or_data.get("area_sections", []) or []:
            if isinstance(s, dict) and s.get("name"):
                area_sec_colors[s["name"]] = s.get("display_color", "#808080")
        link_props = {}
        for lp in model_or_data.get("link_properties", []) or []:
            if isinstance(lp, dict) and lp.get("name"):
                link_props[lp["name"]] = lp

        for n in model_or_data.get("nodes", []) or []:
            if isinstance(n, dict) and "id" in n:
                try:
                    pt = (float(n["x"]), float(n["y"]), float(n["z"]))
                    nodes[n["id"]] = pt
                    nodes[str(n["id"])] = pt
                except (KeyError, TypeError, ValueError):
                    pass

        for el in model_or_data.get("elements", []) or []:
            if not isinstance(el, dict):
                continue
            p1 = nodes.get(el.get("n1_id")) or nodes.get(str(el.get("n1_id")))
            p2 = nodes.get(el.get("n2_id")) or nodes.get(str(el.get("n2_id")))
            if p1 is not None and p2 is not None:
                frames.append((p1, p2, sec_colors.get(el.get("sec_name"))))

        for ae in model_or_data.get("area_elements", []) or []:
            if not isinstance(ae, dict):
                continue
            pts = []
            for nid in ae.get("node_ids", []) or []:
                pt = nodes.get(nid) or nodes.get(str(nid))
                if pt is not None:
                    pts.append(pt)
            if len(pts) >= 3:
                areas.append((pts, area_sec_colors.get(ae.get("sec_name"), "#808080")))

        for lk in model_or_data.get("links", []) or []:
            if not isinstance(lk, dict):
                continue
            prop = link_props.get(lk.get("prop_name"))
            col = resolve_link_color(lk, prop)
            lk_nodes = lk.get("nodes", []) or []
            if len(lk_nodes) == 1:
                p1 = nodes.get(lk_nodes[0]) or nodes.get(str(lk_nodes[0]))
                if p1 is not None:
                    links.append(("1j", p1, None, col))
            elif len(lk_nodes) >= 2:
                p1 = nodes.get(lk_nodes[0]) or nodes.get(str(lk_nodes[0]))
                p2 = nodes.get(lk_nodes[1]) or nodes.get(str(lk_nodes[1]))
                if p1 is not None and p2 is not None:
                    links.append(("2j", p1, p2, col))

        grid = model_or_data.get("grid")
        if isinstance(grid, dict) and not nodes:
            xs = [float(v.get("coord", v)) for v in (grid.get("x") or []) if isinstance(v, (int, float, dict))]
            ys = [float(v.get("coord", v)) for v in (grid.get("y") or []) if isinstance(v, (int, float, dict))]
            zs = [float(v.get("coord", v)) for v in (grid.get("z") or []) if isinstance(v, (int, float, dict))]
            z0 = zs[0] if zs else 0.0
            if len(xs) >= 2 and len(ys) >= 2:
                xmin, xmax = min(xs), max(xs)
                ymin, ymax = min(ys), max(ys)
                for x in xs:
                    grid_segs.append(((x, ymin, z0), (x, ymax, z0)))
                for y in ys:
                    grid_segs.append(((xmin, y, z0), (xmax, y, z0)))
    else:
        model = model_or_data
        raw_nodes = getattr(model, "nodes", None) or {}
        for nid, n in raw_nodes.items():
            try:
                pt = (float(n.x), float(n.y), float(n.z))
                nodes[nid] = pt
                nodes[str(nid)] = pt
            except (AttributeError, TypeError, ValueError):
                pass

        for el in (getattr(model, "elements", None) or {}).values():
            try:
                p1 = (float(el.node_i.x), float(el.node_i.y), float(el.node_i.z))
                p2 = (float(el.node_j.x), float(el.node_j.y), float(el.node_j.z))
                col = getattr(getattr(el, "section", None), "color", None)
                frames.append((p1, p2, col))
            except (AttributeError, TypeError, ValueError):
                pass

        for ae in (getattr(model, "area_elements", None) or {}).values():
            try:
                pts = [(float(n.x), float(n.y), float(n.z)) for n in ae.nodes]
                col = getattr(getattr(ae, "section", None), "display_color", "#808080")
                if len(pts) >= 3:
                    areas.append((pts, col))
            except (AttributeError, TypeError, ValueError):
                pass

        link_props = getattr(model, "link_properties", None) or {}
        for lk in (getattr(model, "links", None) or {}).values():
            if not isinstance(lk, dict):
                continue
            prop = link_props.get(lk.get("prop_name"))
            col = resolve_link_color(lk, prop)
            lk_nodes = lk.get("nodes", []) or []
            if len(lk_nodes) == 1:
                p1 = nodes.get(lk_nodes[0]) or nodes.get(str(lk_nodes[0]))
                if p1 is not None:
                    links.append(("1j", p1, None, col))
            elif len(lk_nodes) >= 2:
                p1 = nodes.get(lk_nodes[0]) or nodes.get(str(lk_nodes[0]))
                p2 = nodes.get(lk_nodes[1]) or nodes.get(str(lk_nodes[1]))
                if p1 is not None and p2 is not None:
                    links.append(("2j", p1, p2, col))

        if not nodes and hasattr(model, "grid") and model.grid is not None:
            try:
                xs = [float(g["coord"]) if isinstance(g, dict) else float(g) for g in getattr(model.grid, "x_lines", [])]
                ys = [float(g["coord"]) if isinstance(g, dict) else float(g) for g in getattr(model.grid, "y_lines", [])]
                zs = [float(g["coord"]) if isinstance(g, dict) else float(g) for g in getattr(model.grid, "z_lines", [])]
                z0 = zs[0] if zs else 0.0
                if len(xs) >= 2 and len(ys) >= 2:
                    xmin, xmax = min(xs), max(xs)
                    ymin, ymax = min(ys), max(ys)
                    for x in xs:
                        grid_segs.append(((x, ymin, z0), (x, ymax, z0)))
                    for y in ys:
                        grid_segs.append(((xmin, y, z0), (xmax, y, z0)))
            except Exception:
                pass

    unique_nodes = list({pt for pt in nodes.values()})
    return unique_nodes, frames, areas, links, grid_segs


def render_model_thumbnail(model_or_data, width=320, height=180):
    """Render a crisp 3D isometric offscreen QImage preview for a model or parsed .mf dict."""
    if model_or_data is None:
        return None
    try:
        unique_nodes, frames, areas, links, grid_segs = _extract_thumbnail_geometry(model_or_data)
    except Exception:
        return None

    all_pts = list(unique_nodes)
    for p1, p2, _ in frames:
        all_pts.append(p1); all_pts.append(p2)
    for pts, _ in areas:
        all_pts.extend(pts)
    for _, p1, p2, _ in links:
        all_pts.append(p1)
        if p2 is not None:
            all_pts.append(p2)
    for p1, p2 in grid_segs:
        all_pts.append(p1); all_pts.append(p2)

    if not all_pts:
        return None

    # Isometric 3D view matching standard Open//Structures 3D orientation (az=-135 deg, el=30 deg)
    az = math.radians(-135.0)
    el = math.radians(30.0)
    ca, sa = math.cos(az), math.sin(az)
    ce, se = math.cos(el), math.sin(el)
    # Right, Up, Forward camera basis
    rx, ry, rz = -sa, ca, 0.0
    ux, uy, uz = -ca * se, -sa * se, ce
    fx, fy, fz = ca * ce, sa * ce, se

    def _proj_raw(pt):
        x, y, z = pt
        return (x * rx + y * ry + z * rz,
                x * ux + y * uy + z * uz,
                x * fx + y * fy + z * fz)

    proj_pts = [_proj_raw(p) for p in all_pts]
    xs = [p[0] for p in proj_pts]
    ys = [p[1] for p in proj_pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(max_x - min_x, 1e-6)
    span_y = max(max_y - min_y, 1e-6)
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)

    pad = 0.14
    scale = min((width * (1.0 - 2.0 * pad)) / span_x,
                (height * (1.0 - 2.0 * pad)) / span_y)
    if span_x <= 1e-5 and span_y <= 1e-5:
        scale = 1.0

    def _to_screen(pt):
        px, py, pz = _proj_raw(pt)
        sx = width * 0.5 + (px - cx) * scale
        sy = height * 0.5 - (py - cy) * scale
        return QPointF(sx, sy), pz

    img = QImage(int(width), int(height), QImage.Format.Format_ARGB32)
    img.fill(QColor("#FFFFFF"))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    try:
        if grid_segs:
            painter.setPen(QPen(QColor("#D0D7DE"), 1.0))
            for p1, p2 in grid_segs:
                s1, _ = _to_screen(p1)
                s2, _ = _to_screen(p2)
                painter.drawLine(s1, s2)

        # Painter's algorithm for translucent areas (furthest first)
        area_draw = []
        for pts, col in areas:
            scr = [_to_screen(p) for p in pts]
            avg_depth = sum(d for _, d in scr) / len(scr)
            area_draw.append((avg_depth, [pt for pt, _ in scr], col))
        area_draw.sort(key=lambda item: item[0])
        for _, poly_pts, col in area_draw:
            fill = _to_qcolor(col, fallback=(0.55, 0.65, 0.78, 0.35), alpha_override=0.35)
            edge = _to_qcolor(col, fallback=(0.35, 0.45, 0.58, 0.8), alpha_override=0.8)
            painter.setBrush(QBrush(fill))
            painter.setPen(QPen(edge, 1.0))
            painter.drawPolygon(QPolygonF(poly_pts))

        # Frame elements
        for p1, p2, col in frames:
            s1, _ = _to_screen(p1)
            s2, _ = _to_screen(p2)
            qc = _to_qcolor(col, fallback=(0.45, 0.50, 0.56, 1.0), alpha_override=1.0)
            painter.setPen(QPen(qc, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(s1, s2)

        # Link elements (with zigzag/coil motif)
        for kind, p1, p2, col in links:
            qc = _to_qcolor(col, fallback=(0.0, 0.0, 0.0, 1.0), alpha_override=1.0)
            painter.setPen(QPen(qc, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            s1, _ = _to_screen(p1)
            if kind == "1j":
                s2 = QPointF(s1.x(), s1.y() + 18.0)
            else:
                s2, _ = _to_screen(p2)
            dx, dy = s2.x() - s1.x(), s2.y() - s1.y()
            dist = math.hypot(dx, dy)
            if dist < 4.0:
                painter.drawLine(s1, s2)
            else:
                ux2, uy2 = dx / dist, dy / dist
                nx2, ny2 = -uy2, ux2
                amp = min(4.0, dist * 0.12)
                pts_coil = [s1]
                lead = 0.25
                pts_coil.append(QPointF(s1.x() + dx * lead, s1.y() + dy * lead))
                n_zags = 6
                for k in range(1, n_zags):
                    frac = lead + (1.0 - 2.0 * lead) * (k / n_zags)
                    sign = 1.0 if (k % 2 == 1) else -1.0
                    pts_coil.append(QPointF(s1.x() + dx * frac + nx2 * amp * sign,
                                            s1.y() + dy * frac + ny2 * amp * sign))
                pts_coil.append(QPointF(s1.x() + dx * (1.0 - lead), s1.y() + dy * (1.0 - lead)))
                pts_coil.append(s2)
                for a, b in zip(pts_coil[:-1], pts_coil[1:]):
                    painter.drawLine(a, b)

        # Joints (capped for very large meshes so preview stays crisp and fast)
        if unique_nodes and len(unique_nodes) <= 400:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor("#5B6775")))
            r = 2.4 if len(unique_nodes) <= 60 else 1.5
            for pt in unique_nodes:
                sp, _ = _to_screen(pt)
                painter.drawEllipse(sp, r, r)

        # Subtle bottom-left XYZ triad
        origin = QPointF(20.0, height - 18.0)
        triad_len = 13.0
        for vec, col_hex in (((1.0, 0.0, 0.0), "#D9534F"),
                             ((0.0, 1.0, 0.0), "#5CB85C"),
                             ((0.0, 0.0, 1.0), "#4A7FB0")):
            vx, vy, _ = _proj_raw(vec)
            painter.setPen(QPen(QColor(col_hex), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(origin, QPointF(origin.x() + vx * triad_len, origin.y() - vy * triad_len))
    finally:
        painter.end()

    return img


def render_project_file_thumbnail(project_path, width=320, height=180):
    """Read a .mf project file from disk and render an isometric fallback preview."""
    if not project_path or not os.path.isfile(project_path):
        return None
    try:
        if os.path.getsize(project_path) > 30 * 1024 * 1024:
            return None
        with open(project_path, "rb") as stream:
            raw = stream.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict):
            return None
        return render_model_thumbnail(data, width=width, height=height)
    except Exception:
        return None


class RecentProjectsManager:
    DEFAULT_LIMIT = 8
    LIMIT_OPTIONS = (5, 8, 10, 15, 20)

    def __init__(self, storage_dir=None):
        self.docs_dir = os.fspath(storage_dir) if storage_dir is not None else os.path.join(
            os.path.expanduser("~"), "Documents", "OpenStructures"
        )
        self.thumb_dir = os.path.join(self.docs_dir, "Thumbnails")
        self.registry_file = os.path.join(self.docs_dir, "recent_projects.json")
        self.settings_file = os.path.join(self.docs_dir, "recent_projects_settings.json")
                                                                                        
        try:
            os.makedirs(self.thumb_dir, exist_ok=True)
        except OSError as error:
            print(f"Recent projects cache unavailable: {error}")
        settings = self._read_json(self.settings_file, {})
        limit = settings.get("limit", self.DEFAULT_LIMIT) if isinstance(settings, dict) else self.DEFAULT_LIMIT
        self.max_projects = limit if type(limit) is int and limit in self.LIMIT_OPTIONS else self.DEFAULT_LIMIT

    @staticmethod
    def _path_key(path):
        return os.path.normcase(os.path.abspath(os.path.normpath(path)))

    @staticmethod
    def _read_json(path, fallback):
        try:
            with open(path, "r", encoding="utf-8") as stream:
                return json.load(stream)
        except (OSError, ValueError, UnicodeError):
            return fallback

    @staticmethod
    def _write_json(path, data):
        temporary_path = None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=os.path.dirname(path),
                prefix=".recent-", suffix=".tmp", delete=False
            ) as stream:
                temporary_path = stream.name
                json.dump(data, stream, ensure_ascii=False, indent=4)
            os.replace(temporary_path, path)
            return True
        except (OSError, TypeError, ValueError) as error:
            print(f"Could not update recent projects: {error}")
            return False
        finally:
            if temporary_path and os.path.exists(temporary_path):
                try:
                    os.remove(temporary_path)
                except OSError:
                    pass

    def _resolve_existing_thumbnail(self, project_path, recorded_thumb):
        if isinstance(recorded_thumb, str) and recorded_thumb.strip() and os.path.isfile(recorded_thumb):
            return recorded_thumb
        expected = self._thumbnail_path(project_path)
        if os.path.isfile(expected):
            return expected
        return ""

    def _load_registry(self):
        raw = self._read_json(self.registry_file, [])
        if not isinstance(raw, list):
            return []
        projects, seen = [], set()
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            if not isinstance(path, str) or not path.strip() or "\x00" in path:
                continue
            path = os.path.abspath(os.path.normpath(path))
            key = self._path_key(path)
            if key in seen:
                continue
            seen.add(key)
            filename = os.path.basename(path)
            name = entry.get("name")
                                                                       
            if not isinstance(name, str) or not name.strip() or (
                name == filename and "last_opened" not in entry
            ):
                name = os.path.splitext(filename)[0]
            thumb = self._resolve_existing_thumbnail(path, entry.get("thumbnail"))
            projects.append({
                "name": name.strip(),
                "path": path,
                "thumbnail": thumb,
                "last_saved": entry.get("last_saved") if isinstance(entry.get("last_saved"), str) else "",
                "last_opened": entry.get("last_opened") if isinstance(entry.get("last_opened"), str) else "",
            })
            if len(projects) >= self.max_projects:
                break
        return projects

    def _save_registry(self, data):
        return self._write_json(self.registry_file, data[:self.max_projects])

    def _thumbnail_path(self, project_path):
        key = self._path_key(project_path).encode("utf-8")
        return os.path.join(self.thumb_dir, hashlib.sha256(key).hexdigest()[:24] + ".png")

    def _save_thumbnail(self, project_path, image):
        if image is None or image.isNull():
            return None
        temporary_path = None
        try:
            os.makedirs(self.thumb_dir, exist_ok=True)
            descriptor, temporary_path = tempfile.mkstemp(prefix=".preview-", suffix=".png", dir=self.thumb_dir)
            os.close(descriptor)
            thumbnail = image.scaled(
                320, 180, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            if not thumbnail.save(temporary_path, "PNG"):
                return None
            thumb_path = self._thumbnail_path(project_path)
            os.replace(temporary_path, thumb_path)
            return thumb_path
        except (OSError, RuntimeError) as error:
            print(f"Could not refresh project preview: {error}")
            return None
        finally:
            if temporary_path and os.path.exists(temporary_path):
                try:
                    os.remove(temporary_path)
                except OSError:
                    pass

    def _prune_thumbnails(self, projects):
        """Remove only this manager's generated previews, never arbitrary registry paths."""
        used = {self._path_key(p["thumbnail"]) for p in projects if p.get("thumbnail")}
        try:
            for filename in os.listdir(self.thumb_dir):
                if not re.fullmatch(r"[a-f0-9]{24}\.png", filename):
                    continue
                path = os.path.join(self.thumb_dir, filename)
                if self._path_key(path) not in used:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        except OSError:
            pass

    def record_project(self, project_path, project_name=None, image=None, saved=False, model=None):
        """Record a successful open/save, updating or backfilling the preview reliably."""
        if not project_path:
            return False
        path = os.path.abspath(os.path.normpath(os.fspath(project_path)))
        if "\x00" in path:
            return False
        key = self._path_key(path)
        projects = self._load_registry()
        previous = next((p for p in projects if self._path_key(p["path"]) == key), {})
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        name = project_name.strip() if isinstance(project_name, str) and project_name.strip() else (
            previous.get("name") or os.path.splitext(os.path.basename(path))[0]
        )
        prev_thumb = self._resolve_existing_thumbnail(path, previous.get("thumbnail", ""))
        thumbnail = self._save_thumbnail(path, image)
        if not thumbnail and (saved or not prev_thumb):
            fallback_img = render_model_thumbnail(model) if model is not None else None
            if fallback_img is None:
                fallback_img = render_project_file_thumbnail(path)
            thumbnail = self._save_thumbnail(path, fallback_img)
        item = {
            "name": name,
            "path": path,
            "thumbnail": thumbnail or prev_thumb,
            "last_saved": now if saved else previous.get("last_saved", ""),
            "last_opened": previous.get("last_opened", "") if saved else now,
        }
        projects = [item] + [p for p in projects if self._path_key(p["path"]) != key]
        projects = projects[:self.max_projects]
        if not self._save_registry(projects):
            return False
        self._prune_thumbnails(projects)
        return True

    def update_thumbnail(self, project_path, image):
        """Refresh a recent project's preview without altering order or timestamps."""
        if not project_path or image is None or image.isNull():
            return False
        path = os.path.abspath(os.path.normpath(os.fspath(project_path)))
        key = self._path_key(path)
        projects = self._load_registry()
        target = next((p for p in projects if self._path_key(p["path"]) == key), None)
        if target is None:
            return False
        thumb = self._save_thumbnail(path, image)
        if not thumb:
            return False
        if target.get("thumbnail") != thumb:
            target["thumbnail"] = thumb
            return self._save_registry(projects)
        return True

    def ensure_thumbnails(self, projects=None):
        """Lazily backfill missing previews for existing .mf files on disk."""
        if projects is None:
            projects = self._load_registry()
        changed = False
        for project in projects:
            thumb = project.get("thumbnail", "")
            if thumb and os.path.isfile(thumb):
                continue
            path = project.get("path", "")
            if not path or not os.path.isfile(path):
                continue
            fallback_img = render_project_file_thumbnail(path)
            saved_thumb = self._save_thumbnail(path, fallback_img)
            if saved_thumb:
                project["thumbnail"] = saved_thumb
                changed = True
        if changed:
            self._save_registry(projects)
        return projects

    def save_project_thumbnail(self, project_path, image: QImage, project_name=None):
        """Compatibility entry point for a completed save."""
        return self.record_project(project_path, project_name=project_name, image=image, saved=True)

    def get_recent_projects(self):
        return self.ensure_thumbnails(self._load_registry())

    def set_limit(self, limit):
        if type(limit) is not int or limit not in self.LIMIT_OPTIONS:
            return False
        if not self._write_json(self.settings_file, {"limit": limit}):
            return False
        self.max_projects = limit
        projects = self._load_registry()
        if self._save_registry(projects):
            self._prune_thumbnails(projects)
        return True

    def remove_project(self, project_path):
        key = self._path_key(project_path)
        projects = [p for p in self._load_registry() if self._path_key(p["path"]) != key]
        if not self._save_registry(projects):
            return False
        self._prune_thumbnails(projects)
        return True

    def clear_history(self):
        if not self._save_registry([]):
            return False
        self._prune_thumbnails([])
        return True
