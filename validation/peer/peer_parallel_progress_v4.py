"""Sole progress writer for queued parallel results beside the initial campaign."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_campaign_status_v2 import load
from peer_campaign_status import write_summary
from refresh_peer_handoff import update_handoff as previous_handoff

def unfinished(state):
    numbers = [int(key) for key, value in state["specimens"].items()
               if value["status"] not in ("kept", "discarded")]
    return min(numbers) if numbers else None

def handoff(state, extra=""):
    state["next_id"] = unfinished(state)
    previous_handoff(state, extra)
    path = PEER.parents[1] / ".agent" / "HANDOFF.md"
    content = path.read_text(encoding="utf-8").replace("New trial cap is 90 seconds", "New trial cap is 120 seconds")
    content = content.replace("- Give all 7 concrete and 8 steel catalog laws a short initial trial before refinement.", "- Latest user rule: stop further tests when a COMPLETE full-curve error is <5%;\n  log remaining materials as skipped under the early-success rule. Otherwise\n  give all 7 concrete and 8 steel laws a short trial before refinement.")
    content = content.replace("- Order: Gill1-4, about10 rectangular, remaining rectangular, then spiral/nonrectangular.", "- Rectangular batches run alongside Gill; spiral/nonrectangular analyses follow rectangles.\n  See [latest runtime policy](../validation/peer/RUNTIME_POLICY_v2.txt). Coarsen high\n  fiber counts with existing controls, preserve geometry, and check the full curve.")
    path.write_text(content, encoding="utf-8")

def apply(path):
    queue = json.loads(path.read_text(encoding="utf-8"))
    number, result = int(queue["id"]), queue["result"]
    if not 1 <= number <= 416 or not isinstance(result, dict):
        raise ValueError("Invalid queued specimen result")
    state = load()
    state["specimens"][str(number)].update(result)
    next_id = unfinished(state)
    allowed = {"status", "curve_error", "energy_error", "reason", "trial_count", "elapsed_seconds",
               "specimen_elapsed_seconds", "best_model", "route", "engine", "best_trial",
               "remaining_trial_budget", "remaining_time_seconds", "best_curve", "energy_reason", "early_success", "early_stop_reason", "unattempted_materials"}
    events = PEER / "campaign_events"
    events.mkdir(exist_ok=True)
    # Initial campaign uses max+1. A gap larger than its remaining decisions
    # prevents a same-number collision without modifying that live process.
    while True:
        counter = 1000 + max((int(p.stem.split("_")[1]) for p in events.glob("event_*.json")), default=0)
        target = events / f"event_{counter:06d}.json"
        try:
            with target.open("x", encoding="utf-8") as stream:
                json.dump({"id": number, "next_id": next_id,
                           "result": {key: value for key, value in result.items() if key in allowed},
                           "queue_source": path.name}, stream, indent=2, allow_nan=False)
                stream.write("\n")
            break
        except FileExistsError:
            continue
    state = load()
    write_summary(state)
    if state['completed_tuning'] and state['completed_tuning'] % 5 == 0:
        handoff(state, 'Read validation/peer/ACTIVE_RUNS_20261108_0154.txt and verify live process creation times before resuming; parallel progress monitor v4 owns queued-result updates.')
    acknowledgments = PEER / "parallel_acknowledgments"
    acknowledgments.mkdir(exist_ok=True)
    with (acknowledgments / (path.stem + ".json")).open("x", encoding="utf-8") as stream:
        json.dump({"source": path.name, "event": target.name, "id": number}, stream)
        stream.write("\n")
    print("APPLIED", number, result.get("status"), "curve", result.get("curve_error"),
          "energy", result.get("energy_error"), flush=True)
    return state

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    print('Progress monitor PID', __import__('os').getpid(), flush=True)
    rejected = set()
    last_count = -1
    last_refresh = 0
    while True:
        directory = PEER / "parallel_results"
        acknowledgments = PEER / "parallel_acknowledgments"
        if directory.exists():
            for path in sorted(directory.glob("id*.json")):
                if path.name in rejected or (acknowledgments / (path.stem + ".json")).exists():
                    continue
                try:
                    apply(path)
                except json.JSONDecodeError:
                    # Producer may still be completing its new file.
                    continue
                except (ValueError, KeyError, TypeError) as exc:
                    rejected.add(path.name)
                    print('REJECTED_QUEUE', path.name, type(exc).__name__, str(exc), flush=True)
        state = load()
        count = state["completed_tuning"]
        if count != last_count and (last_count < 0 or count // 5 > last_count // 5):
            handoff(state, "Read validation/peer/ACTIVE_RUNS_20261108_0154.txt; verify process creation times before resuming. Parallel progress monitor v4 owns queued-result updates.")
            last_count = count
        if time.monotonic() - last_refresh > 15:
            # Reconcile any older summary snapshot from the initial live writer.
            write_summary(state)
            last_refresh = time.monotonic()
        if not args.watch:
            break
        if unfinished(state) is None:
            handoff(state, "All specimen decisions recorded; verify material coverage and source integrity.")
            print("All specimen decisions recorded", flush=True)
            break
        time.sleep(2)

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
