"""Own the newly-created campaign summary; update only explicitly named tracking files."""
import csv
import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
STATE = PEER / "campaign_status.json"
SUMMARY = PEER / "PEER_SUMMARY.txt"


def manifest():
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
        entries = list(csv.DictReader(stream))
    for entry in entries:
        entry["id"] = int(entry["id"])
    return entries


def initialize():
    if STATE.exists() or SUMMARY.exists():
        raise FileExistsError("Campaign tracking files already exist; resume with load()")
    audit = json.loads((PEER / "source_header_audit_all_416.json").read_text(encoding="utf-8"))
    sources = {row["id"]: row for row in audit["resources"]}
    entries = manifest()
    state = {"owner": "OpenCivil_PEER_campaign_2026_11_08", "completed_tuning": 0, "next_id": 1, "specimens": {}}
    for entry in entries:
        source = sources[entry["id"]]
        folder = PEER / entry["folder"]
        for filename in ("metadata.txt", "force_displacement.txt"):
            if not (folder / filename).is_file():
                raise ValueError("Missing source file: " + str(folder / filename))
        if source.get("sha256") and hashlib.sha256((folder / "force_displacement.txt").read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError("Raw source integrity mismatch: " + entry["folder"])
        row = {"id": entry["id"], "name": entry["name"], "folder": entry["folder"], "status": "pending", "curve_error": None, "energy_error": None, "reason": "", "source_status": source["status"]}
        if source["status"] == "source_incomplete":
            row.update(status="discarded", reason="source data incomplete after one byte-identical refetch: " + str(source["numeric_rows"]) + "/" + str(source["declared_rows"]) + " pairs")
        elif source["status"] == "unavailable":
            row.update(status="discarded", reason="source data unavailable: specimen page has no Resources force-displacement link")
        state["specimens"][str(entry["id"])] = row
    with STATE.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(state, stream, indent=2)
        stream.write("\n")
    write_summary(state, create=True)
    return state


def load():
    state = json.loads(STATE.read_text(encoding="utf-8"))
    if state.get("owner") != "OpenCivil_PEER_campaign_2026_11_08":
        raise ValueError("Tracking file belongs to another campaign")
    return state


def percentage(value):
    return "N/A" if value is None else f"{100 * value:.3f}%"


def write_summary(state, create=False):
    lines = ["PEER OpenCivil validation", "Keep rule: complete chronological force-curve NRMSE / peak absolute experimental force <=20%; energy reported separately.",
             "Limits: 25 trials or 30 minutes per specimen; 10 minutes per individual analysis.",
             "Energy: sum absolute closed-loop work between same-direction initial-displacement crossings; open terminal work excluded.",
             "Pending entries have not been tuned; N/A is not an estimated error.", ""]
    for row in sorted(state["specimens"].values(), key=lambda row: row["id"]):
        line = f"{row['id']:03d} | {row['name']} | curve {percentage(row.get('curve_error'))} | energy {percentage(row.get('energy_error'))} | {row['status']}"
        if row.get("reason"):
            line += " | " + str(row["reason"]).replace("\n", " ")
        lines.append(line)
    with SUMMARY.open("x" if create else "w", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines) + "\n")


def update(specimen_id, result, next_id):
    state = load()
    row = state["specimens"][str(specimen_id)]
    prior_status = row["status"]
    allowed = {"status", "curve_error", "energy_error", "reason", "trial_count", "elapsed_seconds", "best_model", "route", "best_trial"}
    row.update({key: value for key, value in result.items() if key in allowed})
    if row["status"] in ("kept", "discarded") and prior_status not in ("kept", "discarded"):
        state["completed_tuning"] += 1
    state["next_id"] = next_id
    # These tracking files were created by initialize(), and the user explicitly
    # requests that the summary be refreshed after every specimen.
    with STATE.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(state, stream, indent=2, allow_nan=False)
        stream.write("\n")
    write_summary(state)
    if state["completed_tuning"] and state["completed_tuning"] % 5 == 0:
        update_handoff(state)
    return state


def update_handoff(state, extra=""):
    path = REPOSITORY / ".agent" / "HANDOFF.md"
    prior = path.read_text(encoding="utf-8")
    prefix = prior.split("## Progress", 1)[0]
    next_id = state.get("next_id")
    next_row = state["specimens"].get(str(next_id)) if next_id is not None else None
    counts = {status: sum(row["status"] == status for row in state["specimens"].values()) for status in ("kept", "discarded", "pending", "needs_native_route")}
    next_text = f"ID{next_id}: {next_row['name']}" if next_row else "none; campaign processed"
    progress = f"""## Progress
- PEER task active; solid/Hex8 remains paused. Python is .agent/runtime312/python.exe -B.
- Completed source scrape/audit for all416 specimen folders; raw resources preserved.
  Five sources still short after exactly one identical refetch (165,169,170,171,410).
  Two pages lack Resources data (235,236). They are explicitly discarded as source gaps.
- Read [SOFTWARE_FEATURES.md](../validation/peer/SOFTWARE_FEATURES.md) and
  [guide supplement](../validation/peer/MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md)
  before further models. MODEL_BUILD_GUIDE.md links both. Native custom fibers,
  circular/spiral confinement, slip, buckling/fatigue/rupture and shear damage exist;
  preliminary automatic-converter build_status.txt files are not final discards.
- Runtime limits:25 trials OR30minutes/specimen; kill individual analysis>10minutes.
  Keep only new curve/metrics/model outputs; preserve all earlier source/Gill files.
  Keep rule is full CURVE error<=20%; energy error reported alongside.
- Summary refreshed after every specimen: validation/peer/PEER_SUMMARY.txt.
  Resume state: validation/peer/campaign_status.json. Counts: {counts}.
  Completed tuning/terminal decisions: {state['completed_tuning']}.
- Exact next specimen: {next_text}.
- Order: Gill1/2/3/4; about10rectangular; remaining rectangular; spiral/nonrectangular last.
- Existing solver/engine/UI/material/Gill files remain protected; no git mutations.
  Only new validation/peer artifacts and explicitly requested guide/summary/handoff
  tracking updates are authorized.
"""
    if extra:
        progress += "- " + extra.replace("\n", " ") + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(prefix + progress)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    state = initialize() if not STATE.exists() else load()
    print(json.dumps({"specimens": len(state["specimens"]), "source_discards": sum(row["status"] == "discarded" for row in state["specimens"].values()), "next_id": state["next_id"]}))
