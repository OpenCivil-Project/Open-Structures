"""Read-only OpenSees section geometry for the optional canvas display.

This module never creates an OpenSees domain or saves a project. Coordinates
are internal metres. Section axes are the shared builder's OpenCivil b/h axes;
the canvas's existing local-axis display convention is kept separately.
"""
from __future__ import annotations

import copy
import math

import numpy as np
from numpy.polynomial.legendre import Legendre

from core.opensees_port.os_fiber_mesh import element_local_axes
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder, hinge_length


def section_model_snapshot(model):
    """Capture only display inputs in memory, including current DOFs/case settings."""
    if isinstance(model, dict):
        return copy.deepcopy(model)
    from core.properties import RectangularSection, CircularSection, OctagonalSection
    from core.units import unit_registry

    materials = []
    for mat in getattr(model, "materials", {}).values():
        if isinstance(mat, dict):
            materials.append(copy.deepcopy(mat))
            continue
        nonlinear = getattr(mat, "nonlinear", None)
        materials.append({"name": mat.name, "E": mat.E, "G": mat.G,
                          "nu": mat.nu, "type": mat.mat_type,
                          "fy": mat.fy, "fu": mat.fu,
                          "nonlinear": nonlinear.to_dict() if nonlinear else None})
    sections = []
    for sec in getattr(model, "sections", {}).values():
        if isinstance(sec, dict):
            sections.append(copy.deepcopy(sec))
            continue
        reinforcement = getattr(sec, "reinforcement", None)
        if reinforcement is None or not isinstance(sec, (RectangularSection, CircularSection, OctagonalSection)):
            continue
        row = {"name": sec.name, "mat_name": sec.material.name,
               "properties": {"A": sec.A, "J": sec.J, "As2": sec.Asy, "As3": sec.Asz,
                              "theta_p": getattr(sec, "theta_p", 0.0)},
               "reinforcement": reinforcement.to_dict()}
        if isinstance(sec, RectangularSection):
            row.update(type="rectangular", b=sec.b, h=sec.h)
        else:
            row.update(type="circular" if isinstance(sec, CircularSection) else "octagonal", d=sec.d)
        sections.append(row)
    nodes = [{"id": n.id, "x": n.x, "y": n.y, "z": n.z,
              "restraints": list(getattr(n, "restraints", [False] * 6))}
             for n in getattr(model, "nodes", {}).values()]
    elements = [{"id": el.id, "n1_id": el.node_i.id, "n2_id": el.node_j.id,
                 "sec_name": el.section.name, "beta": el.beta_angle,
                 "off_i": list(el.joint_offset_i), "off_j": list(el.joint_offset_j),
                 "end_off_i": getattr(el, "end_offset_i", 0.0),
                 "end_off_j": getattr(el, "end_offset_j", 0.0),
                 "rz_factor": getattr(el, "rigid_zone_factor", 0.0)}
                for el in getattr(model, "elements", {}).values()]
    cases = []
    for case in getattr(model, "load_cases", {}).values():
        if isinstance(case, dict):
            cases.append(copy.deepcopy(case))
            continue
        cases.append({"name": case.name, "type": case.case_type,
                      "opensees": copy.deepcopy(getattr(case, "opensees", {})),
                      "nl_params": {"load_application": getattr(case, "load_application", "Full Load"),
                                    "disp_control_dof": getattr(case, "disp_control_dof", "U1"),
                                    "disp_control_node_id": getattr(case, "disp_control_node_id", None)}})
    loads = []
    for load in getattr(model, "loads", []):
        if isinstance(load, dict):
            loads.append(copy.deepcopy(load))
        elif hasattr(load, "force") and hasattr(load, "element_id"):
            loads.append({"type": "member_point", "element_id": load.element_id,
                          "dist": load.dist, "is_rel": load.is_relative})
        elif hasattr(load, "wx") and hasattr(load, "element_id"):
            loads.append({"type": "member_dist", "element_id": load.element_id,
                          "distances": list(getattr(load, "distances", [0, .25, .75, 1.])),
                          "magnitudes": list(getattr(load, "magnitudes", [0.] * 4)),
                          "is_relative": getattr(load, "is_relative", True)})
    return {"info": {"active_dofs": list(getattr(model, "active_dofs", [True] * 6)),
                     "units": unit_registry.current_unit_label},
            "materials": materials, "sections": sections, "nodes": nodes,
            "elements": elements, "load_cases": cases, "loads": loads,
            "rebar_sizes": copy.deepcopy(getattr(model, "rebar_sizes", []))}


def integration_stations(length, integration="Lobatto", n_int_pts=5, lp_i=None, lp_j=None):
    """Positions and integration weights in metres, matching emitted quadrature."""
    length = float(length)
    if str(integration).lower().startswith(("hinge", "radau")):
        li, lj = float(lp_i), float(lp_j)
        alpha = (length - 4 * (li + lj)) / 2
        beta = length / 2 + 2 * (li - lj)
        positions = [0., 8 * li / 3, beta - alpha / math.sqrt(3),
                     beta + alpha / math.sqrt(3), length - 8 * lj / 3, length]
        weights = [li, 3 * li, alpha, alpha, 3 * lj, lj]
    else:
        n = int(n_int_pts)
        if not 2 <= n <= 10:
            raise ValueError("Lobatto display requires 2 to 10 integration points")
        polynomial = Legendre.basis(n - 1)
        roots = [-1., *polynomial.deriv().roots().tolist(), 1.]
        positions = [length * (root + 1) / 2 for root in roots]
        weights = [length / (n * (n - 1) * polynomial(root) ** 2) for root in roots]
    return [{"distance": float(x), "weight": float(w)} for x, w in zip(positions, weights)]


def _split_points(raw, element, length, ri, rj):
    """Mirror the current runner's load-induced segmentation, across all patterns."""
    points = set()
    for load in raw.get("loads", []):
        if load.get("element_id") != element["id"]:
            continue
        if load.get("type") == "member_point":
            distance = float(load.get("dist", 0.))
            if load.get("is_rel", True):
                distance *= length
            if distance <= ri + 1e-6 or distance >= length - rj - 1e-6:
                continue
            t = distance / length
            if 1e-6 < t < 1. - 1e-6:
                points.add(round(t, 9))
        elif load.get("type") == "member_dist":
            distances = load.get("distances") or [0., 1.]
            magnitudes = load.get("magnitudes") or [0., 0.]
            relative = load.get("is_relative", True)
            span = 1. if relative else length
            flat = max(magnitudes) - min(magnitudes) <= 1e-9
            full_span = (abs(distances[0]) <= 1e-6 and
                         abs(distances[-1] - span) <= 1e-6 * max(span, 1.))
            if flat and full_span:
                continue
            controls = [float(d) if relative else float(d) / length for d in distances]
            for a, b in zip(controls, controls[1:]):
                if b - a <= 1e-9:
                    continue
                for t in np.linspace(a, b, 9):
                    if 1e-6 < t < 1. - 1e-6:
                        points.add(round(float(t), 9))
    return sorted(points)


def direction_label(vector):
    """Use a global-axis name only when the direction actually aligns with it."""
    values = np.asarray(vector, dtype=float)
    for index, axis in enumerate("XYZ"):
        if abs(abs(values[index]) - 1.) < 1e-8 and all(
                abs(values[j]) < 1e-8 for j in range(3) if j != index):
            return f"global {'+' if values[index] > 0 else '-'}{axis}"
    return "global (" + ", ".join(f"{axis} {value:+.3f}" for axis, value in zip("XYZ", values)) + ")"


def _outline(section):
    kind = section.get("type")
    if kind == "rectangular":
        b, h = section["b"], section["h"]
        return [[-b/2, -h/2], [b/2, -h/2], [b/2, h/2], [-b/2, h/2]]
    if kind == "octagonal":
        from core.octagonal_geometry import octagon_vertices
        return [list(point) for point in octagon_vertices(section["d"])]
    if kind == "circular":
        radius = section["d"] / 2
        return [[radius * math.cos(a), radius * math.sin(a)]
                for a in np.linspace(0., 2 * math.pi, 65)[:-1]]
    return []


def build_section_overlay(model, case_name=None, selected_frame_ids=None):
    """Plan overview stations and one detailed frame using the shared fiber preview.

    The middle of HingeRadau members also uses the same fiber section in the
    current runner. End bands identify effective hinge lengths, never yielded
    length.
    """
    result = {"case_name": None, "frames": [], "legend": [], "messages": []}
    if model is None:
        result["messages"].append("No model is available.")
        return result
    raw = section_model_snapshot(model)
    cases = [case for case in raw.get("load_cases", []) if case.get("type") == "Nonlinear Static"]
    case = next((case for case in cases if case.get("name") == case_name), None)
    if case is None and case_name is None and cases:
        case = cases[0]
    if case is None:
        result["messages"].append("Choose an existing nonlinear static case in Display Options.")
        return result
    result["case_name"] = case["name"]
    settings = case.get("opensees") or {}
    integration = str(settings.get("integration", "Lobatto"))
    radau = integration.lower().startswith(("hinge", "radau"))
    try:
        builder = NonlinearSectionBuilder(raw, ops=None,
            fiber_size_ratio=settings.get("fiber_size_ratio", 16),
            fiber_mesh_mode=settings.get("fiber_mesh_mode", "grid"),
            strip_bending_depth=settings.get("strip_bending_depth", "local3"))
    except Exception as exc:
        result["messages"].append(f"Fiber preview unavailable: {exc}")
        return result
    nodes = {node["id"]: node for node in raw.get("nodes", [])}
    sections = {section["name"]: section for section in raw.get("sections", [])}
    nl = case.get("nl_params") or {}
    control = None
    control_origin = None
    if str(nl.get("load_application", "")).lower() == "displacement control":
        dof = str(nl.get("disp_control_dof", "U1")).upper()
        if dof in ("U1", "U2", "U3"):
            control = np.eye(3)[int(dof[-1]) - 1].tolist()
            control_node = nodes.get(nl.get("disp_control_node_id"))
            if control_node is not None:
                control_origin = [float(control_node[a]) for a in ("x", "y", "z")]
    for element in raw.get("elements", []):
        eid, name = element["id"], element.get("sec_name")
        section = sections.get(name)
        if not section or not section.get("reinforcement"):
            continue
        try:
            plan = builder.plan_section(name)
            if plan is None:
                result["messages"].append(f"Frame {eid}: fiber conversion unavailable.")
                continue
            n1, n2 = nodes[element["n1_id"]], nodes[element["n2_id"]]
            p1 = np.array([n1[a] for a in ("x", "y", "z")], dtype=float)
            p2 = np.array([n2[a] for a in ("x", "y", "z")], dtype=float)
            p1a = p1 + np.asarray(element.get("off_i", [0.] * 3))
            p2a = p2 + np.asarray(element.get("off_j", [0.] * 3))
            total = float(np.linalg.norm(p2a - p1a))
            beta = float(element.get("beta", 0.)) - math.degrees(float(section.get("properties", {}).get("theta_p", 0.)))
            axes = element_local_axes(p1a, p2a, beta)
            axis1 = np.asarray(axes[0])
            ri = float(element.get("end_off_i", 0.)) * float(element.get("rz_factor", 0.))
            rj = float(element.get("end_off_j", 0.)) * float(element.get("rz_factor", 0.))
            length = total - ri - rj
            if length <= 1e-9:
                raise ValueError("rigid end zones consume the whole member")
            origin, end = p1a + ri * axis1, p2a - rj * axis1
            split = _split_points(raw, element, total, ri, rj)
            boundaries = [origin, *[p1a + t * (p2a - p1a) for t in split], end]
            mesh = builder.mesh_summary(plan, local_axes=axes)
            policy = mesh["policy"]
            depth = strip = None
            labels = [f"Frame {eid} / {name}",
                      f"{integration}: {len(boundaries)-1} element segment(s)",
                      f"{mesh['concrete_count']} concrete + {mesh['fiber_count']-mesh['concrete_count']} rebar fibers / section",
                      "Longitudinal fibers: " + direction_label(axes[0])]
            if policy.get("mode") == "uniaxial":
                depth_index = 1 if policy["bending_depth"] == "local2" else 2
                depth = list(axes[depth_index])
                strip = list(axes[3 - depth_index])
                dimension = "b" if depth_index == 1 else "h"
                labels.extend([f"Fine bending depth ({dimension}): {direction_label(depth)}",
                               f"Cross-section strips: {direction_label(strip)}",
                               f"Transverse subdivision: {policy['transverse_count']} (thin covers retain their count)"])
            else:
                labels.append("2D concrete grid; no preferred strip direction")
                if builder.fiber_mesh_mode == "uniaxial":
                    labels.append(policy.get("reason", "Existing mesh retained for this section shape."))
            if control is not None:
                labels.append(f"Control displacement {nl.get('disp_control_dof', 'U1')}: {direction_label(control)}")
            stations, segments, regions = [], [], []
            lp = None
            if radau:
                lp = float(settings.get("hinge_length") or 0.)
                if lp <= 0.:
                    lp = hinge_length(length, plan.slip["fy"], plan.slip["fu"]) if plan.slip else .08 * length
                    if plan.slip and not bool(settings.get("bar_slip", False)):
                        lp += .022 * plan.slip["fy"] * 1e-6 * plan.slip["db"]
                labels.append(f"Effective end hinge length Lp: {lp:.4g} m each")
                labels.append("HingeRadau end quadrature spans 4 Lp; fiber sections also apply in the middle")
            for segment_index, (a, b) in enumerate(zip(boundaries, boundaries[1:])):
                delta = b - a
                segment_length = float(np.linalg.norm(delta))
                if segment_length <= 1e-9:
                    raise ValueError("zero-length load-induced segment")
                direction = delta / segment_length
                segments.append({"origin": a.tolist(), "end": b.tolist(), "length": segment_length})
                samples = integration_stations(segment_length, integration,
                    settings.get("n_int_pts", 5), lp, lp)
                for index, sample in enumerate(samples):
                    position = a + sample["distance"] * direction
                    stations.append({**sample, "origin": position.tolist(),
                                     "distance": float(np.dot(position - origin, axis1)),
                                     "segment_index": segment_index, "index": index + 1})
                if radau:
                    regions.extend([{"origin": a.tolist(), "end": (a + lp * direction).tolist(), "length": lp},
                                    {"origin": (b - lp * direction).tolist(), "end": b.tolist(), "length": lp}])
                if any(sample["weight"] <= 0 or not -1e-9 <= sample["distance"] <= segment_length + 1e-9
                       for sample in samples):
                    labels.append(f"Segment {segment_index+1}: current integration has nonpositive weights or stations outside its length")
            result["frames"].append({"element_id": eid, "section_name": name,
                "origin": origin.tolist(), "end": end.tolist(), "axes": [list(a) for a in axes],
                "length": length, "stations": stations, "segments": segments, "hinge_regions": regions,
                "integration": integration, "fiber_count": mesh["fiber_count"],
                "concrete_count": mesh["concrete_count"],
                "preview": None, "detailed": False, "outline": _outline(section),
                "control_vector": control, "control_origin": control_origin,
                "depth_vector": depth, "strip_vector": strip, "labels": labels})
        except Exception as exc:
            result["messages"].append(f"Frame {eid}: {exc}")
    selected = list(selected_frame_ids or [])
    focus = next((frame for eid in selected for frame in result["frames"] if frame["element_id"] == eid), None)
    if focus is None and not selected and result["frames"]:
        focus = result["frames"][0]
    if focus is not None:
        try:
            focus["preview"] = builder.preview_section(focus["section_name"], focus["axes"])
            focus["detailed"] = focus["preview"] is not None
        except Exception as exc:
            result["messages"].append(f"Frame {focus['element_id']}: detailed mesh unavailable ({exc})")
    if not result["frames"]:
        result["messages"].append("No supported reinforced-concrete fiber frames are available.")
    result["legend"] = ["Cyan: section integration stations", "Orange: effective end hinge lengths (Lp)",
                        "Concrete cells and rebar: detailed frame section", "Longitudinal fibers run along the member",
                        "Fiber section applies throughout each displayed member",
                        "Integration regions do not indicate yielded length",
                        "Select a frame for its detailed mesh"]
    return result
