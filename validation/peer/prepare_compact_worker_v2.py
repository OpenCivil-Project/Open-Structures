"""Add the current-metric compact worker without changing its earlier version."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
original = (root / "run_peer_trial_compact.py").read_text(encoding="utf-8")
needle = "from peer_metrics import compare"
if original.count(needle) != 1:
    raise ValueError("Unexpected source wrapper")
with (root / "run_peer_trial_compact_v2.py").open("x", encoding="utf-8", newline="\n") as stream:
    stream.write(original.replace(needle, "from peer_metrics_v2 import compare"))
print("Added run_peer_trial_compact_v2.py")
