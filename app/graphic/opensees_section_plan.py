"""Read-only OpenSees section geometry for the optional canvas display.

This module never creates an OpenSees domain or saves a project. Coordinates
are internal metres. Section axes are the shared builder's OpenCivil b/h axes;
the canvas's existing local-axis display convention is kept separately.
"""
from __future__ import annotations

import copy
import math

import numpy as np
from core.opensees_port.os_case_scope import case_patterns, section_mesh_case_type, time_history_subtype
from core.opensees_port.os_fiber_mesh import element_local_axes
from core.opensees_port.os_integration import canonical, cantilever_end, quadrature, signed_hinge_option
from core.opensees_port.os_bond import assigned_ends, connection_settings
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder, hinge_length


def frame_topology_snapshot(model):
    """Frame connectivity and restraints shared by the canvas and the end editor."""
    if isinstance(model, dict):
        return (model.get("nodes", []), model.get("elements", []),
                model.get("info", {}).get("active_dofs", [True]*6))
    nodes = [{"id": n.id, "x": n.x, "y": n.y, "z": n.z,
              "restraints": list(getattr(n, "restraints", [False] * 6)), "diaphragm":getattr(n,"diaphragm_name",None),
              "spring_matrix":None if getattr(n,"spring_matrix",None) is None else np.asarray(n.spring_matrix).tolist()}
             for n in getattr(model, "nodes", {}).values()]
    elements = [{"id": el.id, "n1_id": el.node_i.id, "n2_id": el.node_j.id,
                 "sec_name": el.section.name, "beta": el.beta_angle,
                 "rel_i": list(getattr(el, "releases_i", [False]*6)),
                 "rel_j": list(getattr(el, "releases_j", [False]*6)),
                 "off_i": list(el.joint_offset_i), "off_j": list(el.joint_offset_j),
                 "end_off_i": getattr(el, "end_offset_i", 0.0),
                 "end_off_j": getattr(el, "end_offset_j", 0.0),
                 "rz_factor": getattr(el, "rigid_zone_factor", 0.0)}
                for el in getattr(model, "elements", {}).values()]
    return nodes, elements, list(getattr(model, "active_dofs", [True]*6))


def section_model_snapshot(model):
    """Capture only display inputs in memory, including current DOFs/case settings."""
    if isinstance(model, dict):
        return copy.deepcopy(model)
    from core.properties import RectangularSection, CircularSection, OctagonalSection, TeeSection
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
        if reinforcement is None or not isinstance(sec, (RectangularSection, CircularSection, OctagonalSection, TeeSection)):
            continue
        row = {"name": sec.name, "mat_name": sec.material.name,
               "properties": {"A": sec.A, "J": sec.J, "As2": sec.Asy, "As3": sec.Asz,
                              "theta_p": getattr(sec, "theta_p", 0.0)},
               "reinforcement": reinforcement.to_dict()}
        if isinstance(sec, RectangularSection):
            row.update(type="rectangular", b=sec.b, h=sec.h)
        elif isinstance(sec, TeeSection):
            row.update(type="tee", h=sec.h, b_flange=sec.b_flange, t_flange=sec.t_flange,
                       b_web=sec.b_web, flange_offset=sec.flange_offset)
        else:
            row.update(type="circular" if isinstance(sec, CircularSection) else "octagonal", d=sec.d)
        sections.append(row)
    nodes, elements, active_dofs = frame_topology_snapshot(model)
    cases = []
    for name, case in getattr(model, "load_cases", {}).items():
        if isinstance(case, dict):
            cases.append({"name": name, **copy.deepcopy(case)})
            continue
        row = {"name": case.name, "type": case.case_type, "loads": list(getattr(case, "loads", [])),
               "continue_from_case": getattr(case, "continue_from_case", None),
               "opensees": copy.deepcopy(getattr(case, "opensees", {})),
               "nl_params": {"load_application": getattr(case, "load_application", "Full Load"),
                             "disp_control_dof": getattr(case, "disp_control_dof", "U1"),
                             "disp_control_node_id": getattr(case, "disp_control_node_id", None)}}
        if case.case_type == "Time History":
            row["th_subtype"] = time_history_subtype(case)
        cases.append(row)
    loads = []
    for load in getattr(model, "loads", []):
        if isinstance(load, dict):
            loads.append(copy.deepcopy(load))
        elif hasattr(load, "force") and hasattr(load, "element_id"):
            loads.append({"type": "member_point", "element_id": load.element_id, "pattern": load.pattern_name,
                          "dist": load.dist, "is_rel": load.is_relative})
        elif hasattr(load, "wx") and hasattr(load, "element_id"):
            loads.append({"type": "member_dist", "element_id": load.element_id, "pattern": load.pattern_name,
                          "distances": list(getattr(load, "distances", [0, .25, .75, 1.])),
                          "magnitudes": list(getattr(load, "magnitudes", [0.] * 4)),
                          "is_relative": getattr(load, "is_relative", True)})
    return {"info": {"active_dofs": active_dofs,
                     "units": unit_registry.current_unit_label},
            "materials": materials, "sections": sections, "nodes": nodes,
            "elements": elements, "load_cases": cases, "loads": loads,
            "rebar_sizes": copy.deepcopy(getattr(model, "rebar_sizes", []))}


def integration_stations(length, integration="Lobatto", n_int_pts=5, lp_i=None, lp_j=None, interior=2, *, allow_signed_hinge_radau=False):
    """Positions and integration weights in metres, matching emitted quadrature."""
    positions,weights=quadrature(canonical(integration),float(length),n_int_pts,lp_i or 0.,lp_j or 0.,interior,
                                 allow_signed_hinge_radau=allow_signed_hinge_radau)
    return [{"distance": float(x), "weight": float(w)} for x, w in zip(positions, weights)]


def _split_points(raw, element, length, ri, rj, scope):
    """Member breakpoints for the requested case and its prerequisites."""
    points = set()
    for load in raw.get("loads", []):
        if load.get("pattern") not in scope or load.get("element_id") != element["id"]:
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
    if kind == "tee":
        from core.properties import tee_geometry_from_dict
        return tee_geometry_from_dict(section)["outline"]
    if kind == "octagonal":
        from core.octagonal_geometry import octagon_vertices
        return [list(point) for point in octagon_vertices(section["d"])]
    if kind == "circular":
        radius = section["d"] / 2
        return [[radius * math.cos(a), radius * math.sin(a)]
                for a in np.linspace(0., 2 * math.pi, 65)[:-1]]
    return []


def _plan_frame_stations(raw, element, nodes, elements, plan, frame, settings, options):
    """Plan a complete member rule, independently of the cross-section drawing."""
    stations, regions = [], []
    member_nodes = (element["n1_id"], element["n2_id"])
    issue = {"member": element["id"], "rule": frame["integration"]}
    try:
        rule = canonical(frame["integration"])
        frame["integration"] = rule
        span = frame["length"]
        side, support_node = None, None
        if rule == "CantileverRadau":
            selection = options.get("hinge_end", settings.get("hinge_end", "Supported"))
            side, support_node, span = cantilever_end(element, selection, nodes, elements,
                                                       raw.get("info", {}).get("active_dofs", [True]*6), span)
            frame["physical_support_node"] = support_node
        requested_lp = float(options.get("hinge_length", settings.get("hinge_length", 0.)) or 0.) if rule != "Lobatto" else 0.
        if side is not None:
            span = float(options.get("shear_span_m", span))
        if not math.isfinite(requested_lp) or requested_lp < 0 or not math.isfinite(span) or span <= 0:
            raise ValueError("invalid hinge length or shear span")
        segments = frame["segments"]
        for index, segment in enumerate(segments):
            length = segment["length"]
            issue.update(segment=index+1, segment_length_m=length)
            if length <= 1e-9:
                raise ValueError("zero-length load-induced segment")
            a, b = np.asarray(segment["origin"]), np.asarray(segment["end"])
            direction = (b-a)/length
            at_end = (index == 0, index == len(segments)-1)
            segment_rule = rule
            if side is not None:
                k = ("I", "J").index(side)
                if not at_end[k] or member_nodes[k] != support_node:
                    segment_rule = "Lobatto"
            lengths = [0., 0.]
            if segment_rule != "Lobatto":
                for k, key in enumerate(("I", "J")):
                    if side is not None and side != key:
                        continue
                    if requested_lp:
                        lengths[k] = requested_lp
                    elif plan.slip:
                        bar = plan.slip
                        lengths[k] = hinge_length(span if side else length, bar["fy"], bar["fu"])
                        if not (at_end[k] and key in assigned_ends(options)):
                            lengths[k] += .022 * bar["fy"] * 1e-6 * bar["db"]
                    elif side is not None:
                        raise ValueError("empirical single hinge needs bar diameter and fy/fu or an explicit length")
                    else:
                        lengths[k] = .08*length
            try:
                samples = integration_stations(length, segment_rule, settings.get("n_int_pts", 5),
                                               *lengths, options.get("hinge_interior_points", settings.get("hinge_interior_points", 2)),
                                               allow_signed_hinge_radau=signed_hinge_option(options))
            except ValueError:
                footprint = 4*sum(lengths)
                if footprint >= length and segment_rule != "Lobatto":
                    issue.update(hinge_region_total_m=footprint, hinge_lengths_m=list(lengths))
                raise
            for i, sample in enumerate(samples, 1):
                p = a + sample["distance"]*direction
                end = ("I" if lengths[0] and i <= 2 else "J" if lengths[1] and i > len(samples)-2 else None)
                family = "Radau" if end else "Lobatto" if segment_rule == "Lobatto" else "Gauss"
                stations.append({**sample, "origin": p.tolist(), "index": i, "segment_index": index,
                                 "family": family, "member_end": end,
                                 "distance": float(np.dot(p-frame["origin"], frame["axes"][0]))})
            for k, lp in enumerate(lengths):
                if not lp:
                    continue
                # Keep the effective length distinct from the 4*Lp interval
                # integrated by the two modified Radau stations.
                root, inward = (a, direction) if k == 0 else (b, -direction)
                ends = (a, a+lp*direction) if k == 0 else (b-lp*direction, b)
                regions.append({"origin": ends[0].tolist(), "end": ends[1].tolist(), "length": lp,
                                "root": root.tolist(), "quadrature_boundary": (root+4*lp*inward).tolist(),
                                "quadrature_length": 4*lp, "length_source": "explicit" if requested_lp else "estimated",
                                "member_end": ("I", "J")[k], "segment_index": index,
                                "interior_length": length-4*sum(lengths)})
    except (ValueError, TypeError, KeyError) as exc:
        # A rejected rule has no usable station set. The section itself can
        # still be inspected; never substitute another rule or partial stations.
        issue["reason"] = str(exc)
        frame["integration_error"] = issue
        return
    frame.update(stations=stations, hinge_regions=regions)


def build_section_overlay(model, case_name=None, selected_frame_ids=None):
    """Plan overview stations and one detailed frame using the shared fiber preview.

    Each modified Radau pair integrates a span of four effective hinge lengths
    (4 Lp), marked by a bracket. Gauss stations integrate the remaining span.
    A rejected rule has no stations; its section can still be inspected.
    """
    result = {"case_name": None, "frames": [], "legend": [], "messages": []}
    if model is None:
        result["messages"].append("No model is available.")
        return result
    raw = section_model_snapshot(model)
    cases = raw.get("load_cases", [])
    if not isinstance(cases, dict):
        cases = {case["name"]: case for case in cases}
    if case_name is None:
        case_name = next((name for name, case in cases.items() if section_mesh_case_type(case)), None)
    case = cases.get(case_name)
    case_type = section_mesh_case_type(case)
    if case_type is None:
        result["messages"].append("Choose an existing nonlinear OpenSees case in Display Options.")
        return result
    result["case_name"] = case_name
    scope = case_patterns(cases, case_name)
    settings = connection_settings(case.get("opensees") or {})
    integration = str(settings.get("integration", "Lobatto"))
    case_rule = integration
    try:
        builder = NonlinearSectionBuilder(raw, ops=None,
            fiber_size_ratio=settings.get("fiber_size_ratio", 16),
            fiber_mesh_mode=settings.get("fiber_mesh_mode", "grid"),
            strip_bending_depth=settings.get("strip_bending_depth", "local3"))
    except Exception as exc:
        result["messages"].append(f"Fiber preview unavailable: {exc}")
        return result
    nodes = {node["id"]: node for node in raw.get("nodes", [])}
    elements = {element["id"]: element for element in raw.get("elements", [])}
    sections = {section["name"]: section for section in raw.get("sections", [])}
    nl = case.get("nl_params") or {}
    control = None
    control_origin = None
    if case_type == "Nonlinear Static" and str(nl.get("load_application", "")).lower() == "displacement control":
        dof = str(nl.get("disp_control_dof", "U1")).upper()
        if dof in ("U1", "U2", "U3"):
            control = np.eye(3)[int(dof[-1]) - 1].tolist()
            control_node = nodes.get(nl.get("disp_control_node_id"))
            if control_node is not None:
                control_origin = [float(control_node[a]) for a in ("x", "y", "z")]
    for element in raw.get("elements", []):
        eid, name = element["id"], element.get("sec_name")
        assignments = settings.get("member_options") or {}
        opts = assignments.get(str(eid), assignments.get(eid, {}))
        integration=opts.get("integration",case_rule)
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
            split = _split_points(raw, element, total, ri, rj, scope)
            boundaries = [origin, *[p1a + t * (p2a - p1a) for t in split], end]
            segments = [{"origin": a.tolist(), "end": b.tolist(), "length": float(np.linalg.norm(b-a))}
                        for a, b in zip(boundaries, boundaries[1:])]
            frame = {"element_id": eid, "section_name": name, "origin": origin.tolist(), "end": end.tolist(),
                     "axes": [list(a) for a in axes], "length": length, "stations": [], "segments": segments,
                     "hinge_regions": [], "integration": integration}
            _plan_frame_stations(raw, element, nodes, elements, plan, frame, settings, opts)
            if issue := frame.get("integration_error"):
                segment = f", segment {issue['segment']}" if "segment" in issue else ""
                result["messages"].append(f"{case_name}, frame {eid}{segment}: {issue['reason']}")
            for segment in sorted({s["segment_index"] for s in frame["stations"] if s["weight"] < 0}):
                result["messages"].append(f"{case_name}, frame {eid}, segment {segment+1}: HingeRadau end regions overlap. "
                                          "The two negative interior weights subtract section flexibility.")
            mesh = builder.mesh_summary(plan, local_axes=axes)
            policy = mesh["policy"]
            depth = strip = None
            labels = [f"Frame {eid} / {name}",
                      f"{frame['integration']}: {len(boundaries)-1} element segment(s)",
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
            frame.update({"fiber_count": mesh["fiber_count"],
                "concrete_count": mesh["concrete_count"],
                "preview": None, "detailed": False, "outline": _outline(section),
                "control_vector": control, "control_origin": control_origin,
                "depth_vector": depth, "strip_vector": strip, "labels": labels})
            result["frames"].append(frame)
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
    result["legend"] = ["Teal: Lobatto or interior Gauss stations", "Purple: end-region Radau stations",
                        "Orange dashed: 4 Lp end quadrature region",
                        "Concrete cells and rebar: detailed frame section", "Longitudinal fibers run along the member",
                        "Fiber section applies throughout each displayed member",
                        "Integration regions do not indicate yielded length",
                        "Select a frame for its detailed mesh"]
    return result
