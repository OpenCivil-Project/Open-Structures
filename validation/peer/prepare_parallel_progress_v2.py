"""Preserve monitor v1; align event numbering and five-specimen checkpoints."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
peer = Path(__file__).resolve().parent
source = (peer / "peer_parallel_progress.py").read_text(encoding="utf-8")
source = source.replace("{counter:09d}", "{counter:06d}")
source = source.replace("(count % 5 == 0 or last_count < 0)", "(last_count < 0 or count // 5 > last_count // 5)")
with (peer / "peer_parallel_progress_v2.py").open("x", encoding="utf-8") as stream:
    stream.write(source)
print("Added gap-numbered progress monitor")
