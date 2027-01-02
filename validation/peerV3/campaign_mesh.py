"""Select strips only for the audited vertical, aligned, uniaxial PEER scaffold."""
import math
import re

from core.opensees_port.os_fiber_mesh import element_local_axes, resolve_mesh_policy
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder


XZ = [True, False, True, False, True, False]


def configure(model, source):
    sections = {s["name"]: s for s in model["sections"]}
    nodes = {n["id"]: n for n in model["nodes"]}
    cyclic = next(c for c in model["load_cases"] if c["name"] == "Cyclic")
    reason, axes = "", {}
    grid_section = source["shape"] in ("circular", "octagonal")
    if source["shape"] not in ("rectangular","circular","octagonal"):
        reason = f"Unreviewed section shape {source['shape']}."
    elif re.search(r"biaxial|bi.directional|diagonal load|oblique|torsion|eccentric|verify|check if symmetric", source["comments"] or "", re.I):
        reason = "Source flags the direction, geometry or force convention for review."
    elif (cyclic["nl_params"].get("disp_control_dof") != "U1" or cyclic["nl_params"].get("continue_from_case") != "AXIAL"
          or cyclic.get("loads") or any(load.get(k, 0) for load in model["loads"]
                                       for k in ("fx", "fy", "mx", "my", "mz"))):
        reason = "Loading is not the axial preload and global X displacement protocol."
    for e in model["elements"]:
        sec = sections[e["sec_name"]]
        def end(key, offset):
            return [nodes[e[key]][k] + d for k, d in zip(("x", "y", "z"), e[offset])]
        p, q = end("n1_id", "off_i"), end("n2_id", "off_j")
        angle = e["beta"] - math.degrees(sec["properties"].get("theta_p", 0))
        axes[e["id"]] = a = element_local_axes(p, q, angle)
        policy = resolve_mesh_policy(XZ, a)
        if not reason and (abs(a[0][2]) < 1 - 1e-10 or
                           policy["transverse_count"] != 1 or policy["bending_depth"] != "local3"):
            reason = "Member or local bending axis is not aligned with the declared XZ depth."
    mode = "grid" if reason or grid_section else "uniaxial"
    if not reason:
        model["info"]["active_dofs"] = XZ.copy()
    for case in model["load_cases"]:
        case["opensees"].update(fiber_mesh_mode=mode, strip_bending_depth="local3")
    block = cyclic["opensees"]
    builder = NonlinearSectionBuilder(model, None, fiber_size_ratio=block["fiber_size_ratio"],
                                      n_int_pts=block["n_int_pts"], fiber_mesh_mode=mode)
    frames = []
    for e in model["elements"]:
        plan = builder.plan_section(e["sec_name"])
        mesh = builder.mesh_summary(plan, axes[e["id"]])
        if mesh["policy"]["mode"] != mode:
            raise RuntimeError("Exporter did not honor the declared mesh policy")
        frames.append(dict(frame=e["id"], section=e["sec_name"], bar_count=len(plan.bars), **mesh))
    return {"mode": mode, "fallback": reason or ("Planar DOFs; ring retains its grid section." if grid_section else None), "active_dofs": model["info"]["active_dofs"],
            "case_modes": {c["name"]: c["opensees"]["fiber_mesh_mode"] for c in model["load_cases"]},
            "frames": frames}
