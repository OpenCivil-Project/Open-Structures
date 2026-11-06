"""Desktop result bridge for the native three-translation solid domain."""

import numpy as np

from core.solver.solid_elements.solid_result_io import load_result


def is_solid_result(data):
    return data.get("schema", {}).get("name") == "opencivil.solid_result"


def display_solid_result(window, path):
    """Validate solid output, map nodal display values, and open its viewer.

    The authoritative JSON retains integration points and three-DOF arrays.
    Six-value display vectors contain zero rotations for the shared canvas.
    """
    from core.solver.solid_elements.solid_results_viewer import SolidResultsViewer, _DmProxy

    data = load_result(path)
    if data.get("status") == "FAILED" or not data.get("analysis", {}).get("converged", True):
        raise ValueError("The solid analysis did not converge; incomplete results cannot be displayed as successful.")
    nodes = data["nodes"]
    node_ids = [int(node["id"]) for node in nodes]
    if set(node_ids) != set(window.model.nodes):
        raise ValueError("Solid result nodes do not match the active model.")
    u = np.asarray(data.get("U_full"), dtype=float)
    r = np.asarray(data.get("reactions"), dtype=float)
    if u.shape != (3 * len(nodes),) or r.shape != u.shape:
        raise ValueError("Solid results must contain three displacement and reaction values per node.")
    if not np.all(np.isfinite(u)) or not np.all(np.isfinite(r)):
        raise ValueError("Solid results contain non-finite displacements or reactions.")
    dm = _DmProxy(nodes, data["elements"], data["total_dofs"])
    viewer = SolidResultsViewer(dm, data["stress_results"], U_full=u,
                                reinforcement_results=data.get("reinforcement_results", []),
                                parent=window)
    window.model.solid_result = data
    displayed = dict(data)
    displayed["displacements"] = {
        str(nid): [*u[3*i:3*i+3].tolist(), 0., 0., 0.]
        for i, nid in enumerate(node_ids)
    }
    displayed["reactions"] = {
        str(nid): [*r[3*i:3*i+3].tolist(), 0., 0., 0.]
        for i, nid in enumerate(node_ids)
    }
    displayed["_base_displacements"] = displayed["displacements"].copy()
    window.model.results = displayed
    window.model.has_results = True
    window.solver_output_path = str(path)
    old = getattr(window, "_solid_results_viewer", None)
    if old is not None:
        old.close()
        old.deleteLater()
    window._solid_results_viewer = viewer
    window.canvas.invalidate_deflection_cache()
    window.canvas.view_deflected = True
    window.canvas.anim_factor = 1.0
    window.btn_deform.setEnabled(True)
    window.btn_deform.setChecked(True)
    window.action_display_reactions.setEnabled(True)
    window.lock_model()
    window.action_display_forces.setEnabled(False)
    window.draw_both_canvases()
    window._populate_statusbar_result_cases()
    viewer.show()
    case = data.get("info", {}).get("case_name", "solid")
    window.status.showMessage(
        f"{case}: {len(data['elements'])} Tet10 elements; "
        f"max displacement {np.max(np.abs(u)):.6g} m. Solid results viewer opened."
    )
    return viewer
