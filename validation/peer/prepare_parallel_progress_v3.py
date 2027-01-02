"""Add per-five checkpoints and isolated malformed-result handling."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
peer = Path(__file__).resolve().parent
source = (peer / "peer_parallel_progress_v2.py").read_text(encoding="utf-8")
source = source.replace("    write_summary(state)\n    acknowledgments", "    write_summary(state)\n    if state['completed_tuning'] and state['completed_tuning'] % 5 == 0:\n        handoff(state, 'Read validation/peer/ACTIVE_RUNS_20261108_0154.txt and verify live process creation times before resuming; parallel progress monitor v3 owns queued-result updates.')\n    acknowledgments")
source = source.replace("    last_count = -1", "    print('Progress monitor PID', __import__('os').getpid(), flush=True)\n    rejected = set()\n    last_count = -1")
source = source.replace('if (acknowledgments / (path.stem + ".json")).exists():', 'if path.name in rejected or (acknowledgments / (path.stem + ".json")).exists():')
source = source.replace("                    continue\n        state = load()", "                    continue\n                except (ValueError, KeyError, TypeError) as exc:\n                    rejected.add(path.name)\n                    print('REJECTED_QUEUE', path.name, type(exc).__name__, str(exc), flush=True)\n        state = load()")
source = source.replace("Parallel progress writer peer_parallel_progress.py is active. Read queued results and acknowledgments; check live campaign sessions before resuming.", "Read validation/peer/ACTIVE_RUNS_20261108_0154.txt; verify process creation times before resuming. Parallel progress monitor v3 owns queued-result updates.")
with (peer / "peer_parallel_progress_v3.py").open("x", encoding="utf-8") as stream:
    stream.write(source)
print("Added checkpointed progress monitor")
