"""Record the actual ID40 route-selection limitation without another analysis."""
import copy
import json
from pathlib import Path
import sys
import uuid
from datetime import datetime, timezone

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_campaign_status_v2 import load, manifest
from audit_peer_material_coverage_v3 import write_specimen_audit

def main():
    state = load()
    row = state["specimens"]["40"]
    folder = PEER / row["folder"]
    preparation = json.loads((folder / "model" / "PEER_PREFLIGHT_v3.json").read_text(encoding="utf-8"))
    # Retain evidence verbatim; this is an accounting correction, not a fit.
    reason = ("Native verification was used as the tuning route even though an ordinary OpenSees model was available. "
              "Its 30-minute specimen budget expired with no complete curve. The available OpenSees catalog/shear-spring "
              "route was not tried; software-wide feature absence was not established. All native trials are preserved; no budget reset.")
    result = {key: copy.deepcopy(row[key]) for key in ("status", "curve_error", "energy_error", "trial_count", "elapsed_seconds",
              "specimen_elapsed_seconds", "best_model", "best_trial", "route", "engine", "remaining_trial_budget", "remaining_time_seconds") if key in row}
    if row["status"] != "discarded" or row.get("curve_error") is not None:
        raise ValueError("Current ID40 state differs from the reviewed failed native run")
    result.update(reason=reason, available_primary_route_untried=True)
    audit_path, audit = write_specimen_audit(folder, campaign_result=result)
    target = PEER / "parallel_results" / ("id040_" + uuid.uuid4().hex + ".json")
    with target.open("x", encoding="utf-8") as stream:
        json.dump({"id": 40, "result": result, "next_id": state.get("next_id"), "owner": "root_route_selection_correction",
                   "created_utc": datetime.now(timezone.utc).isoformat(), "prepared_route_evidence": preparation,
                   "catalog_audit": str(audit_path.relative_to(PEER))}, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print("Queued ID40 route accounting correction:", target.name)
    print("Catalog actually attempted:", audit.get("all_catalog_materials_attempted"))

if __name__ == "__main__":
    main()
