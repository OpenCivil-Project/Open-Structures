"""Small factual campaign/active-trial snapshot; no analyses or existing writes."""
import argparse
import csv
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_campaign_status_v2 import load, manifest

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ids", type=int, nargs="*", default=[3, 16, 33, 40])
    args = parser.parse_args()
    state = load()
    counts = {}
    for row in state["specimens"].values():
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    print(json.dumps({"counts": counts, "completed": state["completed_tuning"],
                      "next_unfinished": min((row["id"] for row in state["specimens"].values()
                                              if row["status"] not in ("kept", "discarded")), default=None)}))
    entries = {entry["id"]: entry for entry in manifest()}
    for number in args.ids:
        entry = entries[number]
        trials = PEER / entry["folder"] / "model" / "trials"
        models = sorted(trials.glob("*.mf"), key=lambda p: p.stat().st_mtime)
        metrics = []
        for path in trials.glob("*_metrics.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                metrics.append((path, value))
            except (json.JSONDecodeError, OSError):
                continue
        complete = [(path, value) for path, value in metrics
                    if value.get("complete") and value.get("curve_error") is not None]
        best = min(complete, key=lambda pair: pair[1]["curve_error"]) if complete else None
        last = {}
        if models:
            data = json.loads(models[-1].read_text(encoding="utf-8"))
            validation = data.get("peer_validation") or {}
            last = {"model": models[-1].name, "changed": validation.get("changed_parameter"),
                    "value": validation.get("changed_value")}
        rows = []
        if (trials / "trials_log.csv").exists():
            with (trials / "trials_log.csv").open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
        print(json.dumps({"id": number, "status": state["specimens"][str(number)]["status"],
                          "trial_models": len(models), "logged_trials": len(rows), "complete_trials": len(complete),
                          "best_curve_percent": 100 * best[1]["curve_error"] if best else None,
                          "energy_percent_at_best_curve": 100 * best[1].get("energy_error") if best and best[1].get("energy_error") is not None else None,
                          "early_success": bool(best and best[1]["curve_error"] < .05), "last": last}))

if __name__ == "__main__":
    main()
