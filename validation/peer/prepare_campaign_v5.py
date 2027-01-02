"""Add existing-native-route fallback and preserve all earlier campaign wrappers."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
source = (root / "run_peer_campaign_v4.py").read_text(encoding="utf-8")
needle = '        update(entry["id"], result, next_id)\n'
replacement = '''        if result.get("status") == "needs_native_route":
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
'''
if source.count(needle) != 1:
    raise ValueError("Unexpected campaign status block")
source = source.replace(needle, replacement)
with (root / "run_peer_campaign_v5.py").open("x", encoding="utf-8", newline="\n") as stream:
    stream.write(source)
print("Added run_peer_campaign_v5.py")
