"""Add the user's revised two-minute guard, preserving the earlier helpers."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
peer = Path(__file__).resolve().parent
source = (peer / "material_pass_watchdog_v2.py").read_text(encoding="utf-8")
source = source.replace("default=90", "default=120")
source = source.replace("material_first_pass_timeouts_v2.jsonl", "material_first_pass_timeouts_v3.jsonl")
with (peer / "material_pass_watchdog_v3.py").open("x", encoding="utf-8") as stream:
    stream.write(source)
print("Added 120-second Win32 material guard")
