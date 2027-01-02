"""Qualify native results using V4's chronological FH and energy comparison."""

import gzip
import os
from pathlib import Path
import shutil
import uuid

from core.opensees_port.os_equilibrium import POLICY
from validation.peerV3.atomic_io import atomic_replace
from validation.peerV3.mechanism_policy import require_positive_integration
from validation.peerV3.metrics import compare, MetricError, reference_si
from validation.V13 import common as c

RESULT_NAME = "Cyclic_results.json"


def evaluate(model, output, *, native=None, seconds=None):
    info = output["info"]
    eq, hist = (info.get(k) or {} for k in ("opensees_equilibrium", "opensees_history"))
    u, force = reference_si(model)
    failed = info.get("failed_steps") or []
    state = info.get("analysis_outcome")
    row = dict(status="incomplete", qualification=None, analysis_outcome=state,
               rung=info.get("recovery_rung"), equilibrium=eq.get("status"), coverage=0.,
               checked_increments=eq.get("checked_increments", 0), reference_samples=len(u),
               matched_samples=0, force_error=None, energy_error=None, reason=None, positive_weights=False,
               preload_checked=False, relaxed_steps=len(info.get("relaxed_steps") or []))
    if seconds is not None:
        c.need(info.get(c.RUNG_SETTING) == seconds, "Native result used a different rung timeout")
    if state != "complete" or output["status"] != "SUCCESS" or failed:
        row["status"] = {"timeout": "timeout", "invalid_equilibrium": "invalid equilibrium",
                         "unsupported_equilibrium": "invalid equilibrium", "invalid_integration": "invalid integration",
                         "unsupported_mechanism": "unsupported"}.get(state, "incomplete")
        row["reason"] = failed or info.get("warnings")
        return row, None

    from validation.V13.models import chain
    names = chain(model)
    cases = info.get("verified_cases") or []
    row["preload_checked"] = (len(names) > 1 and names == [r["case"] for r in cases]
                              and all(r.get("role") == ("target" if i == len(names) - 1 else "internal preload")
                                      and r.get("status") == "balanced" and r.get("checked_increments", 0) > 0
                                      for i, r in enumerate(cases))
                              and sum(r["checked_increments"] for r in cases) == row["checked_increments"]
                              and len(hist.get("u_m", [])) == cases[-1]["checked_increments"]
                              and cases[-1]["checked_increments"] == info.get("steps_accepted"))
    if (not c.native_policy(model) or eq.get("policy") != POLICY or row["equilibrium"] != "balanced"
            or eq.get("failure") or not row["preload_checked"] or row["relaxed_steps"]):
        row.update(status="invalid equilibrium", reason="Preload or accepted displacement increments were not all independently balanced")
        return row, None
    receipts = info.get("opensees_integration")
    try:
        require_positive_integration(receipts)
    except ValueError as exc:
        row.update(status="invalid integration", reason=str(exc))
        return row, None
    row["positive_weights"] = True
    if native:
        for field in ("integration", "material_commands", "bond_interfaces"):
            c.need(c.signature(info.get("opensees_" + field)) == c.signature(native["native_" + field]),
                   f"Native {field} differs from in-memory preflight")
    c.need(hist.get("control_dof") == 1 and row["rung"] in range(5), "Unexpected control DOF or recovery rung")
    try:
        metrics = compare(u, force, hist["u_m"], hist["V_N"], equilibrium=eq,
                          initial=model["peer_v3"].get("initial_lateral_state", [0., 0.]))
    except MetricError as exc:
        row["reason"] = str(exc)
        return row, None
    row.update(coverage=metrics["coverage"], matched_samples=metrics["matched_points"])
    if not metrics["complete"] or metrics["coverage"] != 1. or not metrics["energy_scorable"]:
        row["reason"] = metrics.get("energy_reason", "No complete chronological score pair")
        return row, metrics
    row.update(qualification="full balanced history", force_error=metrics["curve_error"],
               energy_error=metrics["energy_error"], cycles=metrics["closed_cycles"],
               total_energy_ratio=metrics["model_energy_J"] / metrics["experiment_energy_J"])
    row["status"] = "passed" if c.passed(row) else "scored miss"
    return row, metrics


def archive_bytes(path, dest=None):
    """Publish a compressed byte-for-byte copy before removing the original."""
    dest = dest or path.with_suffix(path.suffix + ".gz")
    tmp = dest.with_name(dest.name + "." + uuid.uuid4().hex + ".tmp")
    with path.open("rb") as source, tmp.open("xb") as target:
        with gzip.GzipFile(filename="", mode="wb", fileobj=target, compresslevel=3, mtime=0) as zipped:
            shutil.copyfileobj(source, zipped, length=1024 * 1024)
        target.flush()
        os.fsync(target.fileno())
    atomic_replace(tmp, dest)
    return dest
