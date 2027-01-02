"""Score the complete accepted path and retain compact native evidence."""

import gzip
import json
import os
import uuid

from validation.V13.results_io import RESULT_NAME, archive_bytes, evaluate as evaluate_history
from validation.peerV3.atomic_io import atomic_replace
from validation.V14 import common as c, models

NATIVE_FIELDS = ("analysis_outcome", "recovery_rung", "recovery_attempts", "failed_steps", "warnings", "relaxed_steps",
                 "recovery_timeout_kind", c.SETTING, c.MARCHING_SETTING, c.STALL_SETTING, c.WALL_SETTING,
                 "opensees_equilibrium", "opensees_history", "opensees_integration", "opensees_material_commands",
                 "opensees_bond_interfaces", "verified_cases", "steps_accepted", "time_elapsed")


def evaluate(model, output, *, native=None, watchdog=True):
    info = output["info"]
    if watchdog:
        expected = {**c.WATCHDOG, c.WALL_SETTING: c.DEFAULT_WALL_SECONDS}
        c.need(all(info.get(k) == v for k, v in expected.items()), "Native result used different marching watchdog settings")
    row, metrics = evaluate_history(model, output, native=native)
    if row["positive_weights"]:
        try:
            models.integration_label(info["opensees_integration"])
        except (ValueError, models.Incompatible) as exc:
            row.update(status="invalid integration", reason=str(exc), positive_weights=False,
                       qualification=None, force_error=None, energy_error=None)
            return row, None
        hist = info.get("opensees_history") or {}
        cy = models.cyclic(model)["nl_params"]
        c.need(hist.get("control_node") == cy["disp_control_node_id"] and hist.get("control_dof") == 1,
               "Native measurement node or control DOF differs from the pinned source")
    if metrics is not None:
        quantity = model["peer_v3"]["reference"]["force_quantity"]
        metrics.update(accepted=c.passed(row), force_quantity=quantity,
                       curve_definition=f"chronological sample RMSE / experimental peak absolute {quantity}")
    return row, metrics


def archive_result(output, dest):
    # Viewer displacement/stress snapshots are regenerable from CALIBRATED.mf.
    # Keep the complete native accepted force/displacement path for independent rescoring.
    info = {k: v for k, v in output["info"].items() if k in NATIVE_FIELDS}
    if info.get("opensees_history"):
        hist = info["opensees_history"]
        info["opensees_history"] = {k: hist[k] for k in ("control_node", "control_dof", "u_m", "V_N")}
    slim = dict(status=output["status"], info=info, format="V14 native score evidence")
    tmp = dest.with_name(dest.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=3, mtime=0) as out:
                out.write(json.dumps(slim, separators=(",", ":"), allow_nan=False).encode())
            raw.flush()
            os.fsync(raw.fileno())
        atomic_replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
