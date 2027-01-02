"""Append-only campaign events; only named summary/handoff tracking files refresh."""
import json
from pathlib import Path
from peer_campaign_status import PEER, load as base_load, manifest, write_summary, update_handoff

EVENTS = PEER / "campaign_events"


def load():
    state = base_load()
    if EVENTS.exists():
        for path in sorted(EVENTS.glob("event_*.json")):
            event = json.loads(path.read_text(encoding="utf-8"))
            row = state["specimens"][str(event["id"])]
            prior = row["status"]
            row.update(event["result"])
            if row["status"] in ("kept", "discarded") and prior not in ("kept", "discarded"):
                state["completed_tuning"] += 1
            state["next_id"] = event["next_id"]
    return state


def update(specimen_id, result, next_id):
    state = load()
    allowed = {"status", "curve_error", "energy_error", "reason", "trial_count", "elapsed_seconds", "specimen_elapsed_seconds",
               "best_model", "route", "engine", "best_trial", "remaining_trial_budget", "remaining_time_seconds", "best_curve", "energy_reason"}
    payload = {key: value for key, value in result.items() if key in allowed}
    prior = state["specimens"][str(specimen_id)]["status"]
    state["specimens"][str(specimen_id)].update(payload)
    if payload.get("status") in ("kept", "discarded") and prior not in ("kept", "discarded"):
        state["completed_tuning"] += 1
    state["next_id"] = next_id
    EVENTS.mkdir(exist_ok=True)
    counter = 1 + max((int(path.stem.split("_")[1]) for path in EVENTS.glob("event_*.json")), default=0)
    with (EVENTS / f"event_{counter:06d}.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump({"id": specimen_id, "next_id": next_id, "result": payload}, stream, indent=2, allow_nan=False)
        stream.write("\n")
    write_summary(state)
    if state["completed_tuning"] and state["completed_tuning"] % 5 == 0:
        update_handoff(state)
    return state
