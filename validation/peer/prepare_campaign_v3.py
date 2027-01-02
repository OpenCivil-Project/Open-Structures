"""Add current campaign wrapper, preserving the earlier unused wrapper."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
source = (root / "run_peer_campaign.py").read_text(encoding="utf-8")
source = source.replace("from peer_campaign_status import load, manifest, update, update_handoff", "from peer_campaign_status_v2 import load, manifest, update, update_handoff")
source = source.replace('import_module("tune_peer_models_v2")', 'import_module("tune_peer_models_v3")')
with (root / "run_peer_campaign_v3.py").open("x", encoding="utf-8", newline="\n") as stream:
    stream.write(source)
print("Added run_peer_campaign_v3.py")
