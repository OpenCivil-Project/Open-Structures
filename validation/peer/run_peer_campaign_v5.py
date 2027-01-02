"""Sequential unattended campaign with specimen/trial limits and durable progress."""
import argparse
import importlib
import json
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
from peer_campaign_status_v2 import load, manifest, update, update_handoff


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int, default=416)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    feature_path = PEER / "SOFTWARE_FEATURES.md"
    supplement = PEER / "MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md"
    if not feature_path.is_file() or not supplement.is_file():
        raise RuntimeError("Feature-survey prerequisite is not complete")
    tuner = importlib.import_module("tune_peer_models_v3")
    tuner.WORKER = PEER / "run_peer_trial_compact_v3.py"
    ordered = [entry for entry in manifest() if args.start <= entry["id"] <= args.end]
    # Search order is Gill1-4, other rectangular1-253, then spiral254-416.
    ordered.sort(key=lambda row: row["id"])
    for position, entry in enumerate(ordered):
        state = load()
        current = state["specimens"][str(entry["id"])]
        next_id = ordered[position + 1]["id"] if position + 1 < len(ordered) else (entry["id"] + 1 if entry["id"] < 416 else None)
        if current["status"] in ("kept", "discarded"):
            print("SKIP", entry["id"], current["status"], current.get("reason", ""), flush=True)
            continue
        print("START", entry["id"], entry["name"], flush=True)
        started = time.monotonic()
        try:
            result = tuner.tune(PEER / entry["folder"], max_trials=25, specimen_timeout=1800, trial_timeout=600)
        except Exception as exc:
            result = {"status": "needs_native_route", "reason": "Campaign exception, logged and skipped: " + type(exc).__name__ + ": " + str(exc), "elapsed_seconds": time.monotonic() - started}
        if result.get("status") == "needs_native_route":
            print("NATIVE_FALLBACK", entry["id"], result.get("reason", ""), flush=True)
            try:
                native_tuner = importlib.import_module("tune_peer_native")
                result = native_tuner.tune(PEER / entry["folder"], max_trials=25, specimen_timeout=1800,
                                          trial_timeout=600, prior_status=result)
            except Exception as exc:
                result = {"status": "discarded", "curve_error": None, "energy_error": None,
                          "reason": "Existing native route could not be executed: " + type(exc).__name__ + ": " + str(exc),
                          "elapsed_seconds": time.monotonic() - started}
        update(entry["id"], result, next_id)
        print("DONE", entry["id"], json.dumps(result, ensure_ascii=False), flush=True)
    state = load()
    update_handoff(state, "Current campaign command range completed; read campaign_status.json for remaining pending/native-route specimens.")


if __name__ == "__main__":
    main()
