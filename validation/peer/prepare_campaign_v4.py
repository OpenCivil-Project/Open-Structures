"""Add campaign orchestration selecting the current worker without source edits."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
source = (root / "run_peer_campaign_v3.py").read_text(encoding="utf-8")
needle = '    tuner = importlib.import_module("tune_peer_models_v3")\n'
if source.count(needle) != 1:
    raise ValueError("Unexpected campaign tuner import")
source = source.replace(needle, needle + '    tuner.WORKER = PEER / "run_peer_trial_compact_v3.py"\n')
with (root / "run_peer_campaign_v4.py").open("x", encoding="utf-8", newline="\n") as stream:
    stream.write(source)
print("Added run_peer_campaign_v4.py")
