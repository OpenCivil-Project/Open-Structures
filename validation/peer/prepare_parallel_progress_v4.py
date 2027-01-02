"""Persist the latest early-success and mesh-resolution instructions."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
peer = Path(__file__).resolve().parent
source = (peer / "peer_parallel_progress_v3.py").read_text(encoding="utf-8")
anchor = '    path.write_text(content, encoding="utf-8")'
replacement = '''    content = content.replace("- Give all 7 concrete and 8 steel catalog laws a short initial trial before refinement.", "- Latest user rule: stop further tests when a COMPLETE full-curve error is <5%;\\n  log remaining materials as skipped under the early-success rule. Otherwise\\n  give all 7 concrete and 8 steel laws a short trial before refinement.")
    content = content.replace("- Order: Gill1-4, about10 rectangular, remaining rectangular, then spiral/nonrectangular.", "- Rectangular batches run alongside Gill; spiral/nonrectangular analyses follow rectangles.\\n  See [latest runtime policy](../validation/peer/RUNTIME_POLICY_v2.txt). Coarsen high\\n  fiber counts with existing controls, preserve geometry, and check the full curve.")
    path.write_text(content, encoding="utf-8")'''
source = source.replace(anchor, replacement)
source = source.replace('"best_curve", "energy_reason"}', '"best_curve", "energy_reason", "early_success", "early_stop_reason", "unattempted_materials"}')
source = source.replace("parallel progress monitor v3", "parallel progress monitor v4")
source = source.replace("Parallel progress monitor v3", "Parallel progress monitor v4")
with (peer / "peer_parallel_progress_v4.py").open("x", encoding="utf-8") as stream:
    stream.write(source)
print("Added early-success progress monitor")
