"""Add the user's shorter material trial cap; preserve every earlier wrapper."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
source = (root / "run_peer_campaign_v5.py").read_text(encoding="utf-8")
source = source.replace("trial_timeout=600", "trial_timeout=90")
with (root / "run_peer_campaign_v6.py").open("x", encoding="utf-8", newline="\n") as stream:
    stream.write(source)
print("Added run_peer_campaign_v6.py (90-second trials)")
