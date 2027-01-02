"""Progress monitor with transient-read recovery and the latest active snapshot."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER))
import peer_parallel_progress_v4 as previous

original_load = previous.load
original_handoff = previous.handoff

def safe_load():
    for attempt in range(50):
        try:
            return original_load()
        except (json.JSONDecodeError, FileNotFoundError):
            if attempt == 49:
                raise
            time.sleep(.1)

def current_handoff(state, extra=""):
    original_handoff(state, extra)
    snapshots = list(PEER.glob("ACTIVE_RUNS_*.txt"))
    if snapshots:
        latest = max(snapshots, key=lambda path: path.stat().st_mtime)
        path = PEER.parents[1] / ".agent" / "HANDOFF.md"
        text = path.read_text(encoding="utf-8").replace("ACTIVE_RUNS_20261108_0154.txt", latest.name)
        text = text.replace("progress monitor v4", "progress monitor v5")
        path.write_text(text, encoding="utf-8")

def stop_previous(pid):
    from peer_owned_processes import Identity, K
    from upgrade_peer_queue_at_boundary import command_arguments
    runtime = (PEER.parents[1] / ".agent" / "runtime312" / "python.exe").resolve()
    identity = Identity(pid, terminate=True)
    try:
        arguments = command_arguments(identity)
        if identity.image != runtime or len(arguments) < 3:
            raise ValueError("Previous monitor runtime identity differs")
        if Path(arguments[2]).resolve() != PEER / "peer_parallel_progress_v4.py" or "--watch" not in arguments:
            raise ValueError("Previous monitor script identity differs; replacement skipped")
        if not K.TerminateProcess(identity.handle, 0):
            raise OSError("Verified monitor termination failed")
        K.WaitForSingleObject(identity.handle, 5000)
        if identity.alive():
            raise RuntimeError("Previous monitor exit unconfirmed")
        print("Replaced verified progress monitor", pid, flush=True)
    finally:
        identity.close()

previous.load = safe_load
previous.handoff = current_handoff

if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--replace-monitor", type=int)
    options, remaining = parser.parse_known_args()
    if options.replace_monitor:
        stop_previous(options.replace_monitor)
    sys.argv = [sys.argv[0], *remaining]
    sys.stdout.reconfigure(encoding="utf-8")
    previous.main()
