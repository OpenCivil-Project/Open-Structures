"""Extend the revised two-minute live guard to parameter trials as well."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
peer = Path(__file__).resolve().parent
source = (peer / "material_pass_watchdog_v3.py").read_text(encoding="utf-8")
source = source.replace('if changed in ("baseline", "concrete_model", "steel_model"):', 'if data.get("peer_validation"):')
source = source.replace("material_first_pass_timeouts_v3.jsonl", "trial_timeouts_v4.jsonl")
source = source.replace("Material first pass exceeded", "Trial exceeded")
source = source.replace("terminated to give all catalog materials a chance", "terminated at the revised two-minute trial limit")
with (peer / "material_pass_watchdog_v4.py").open("x", encoding="utf-8") as stream:
    stream.write(source)
print("Added 120-second guard for every live initial-campaign trial")
