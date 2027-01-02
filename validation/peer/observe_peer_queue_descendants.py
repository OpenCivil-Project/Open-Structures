"""Read-only retained-identity diagnostic while the old queue keeps running."""
import argparse
import csv
from datetime import datetime, timezone
import json
import sys
import time
import uuid
sys.dont_write_bytecode = True
import upgrade_peer_parallel_queue_at_boundary_v3 as helper


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=600)
    args = parser.parse_args()
    owner, children = helper.Identity(12236), {}
    helper.validate_coordinator(owner)
    if owner.created != 134385666490352602:
        raise RuntimeError("Old queue identity changed; no observation")
    with (helper.PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
        folders = {int(row["id"]): helper.PEER / row["folder"] for row in csv.DictReader(stream)}
    path = helper.PEER / "queue_upgrade_runs" / ("descendant_observation_"+uuid.uuid4().hex+".jsonl")
    def emit(log, event, details):
        row = {"utc": datetime.now(timezone.utc).isoformat(), "event": event, "details": details}
        line = json.dumps(row, allow_nan=False)
        log.write(line+"\n")
        log.flush()
        print(line, flush=True)
    try:
        with path.open("x", encoding="utf-8", buffering=1) as log:
            emit(log, "readonly_observer", {"pid":owner.pid,"created":owner.created,"log":path.name})
            deadline = time.monotonic()+args.seconds
            while owner.alive() and time.monotonic() < deadline:
                for pid in helper.direct_python(owner):
                    if pid in children:
                        continue
                    identity = helper.Identity(pid)
                    try:
                        children[pid] = helper.TrackedChild(identity, owner, folders)
                    except Exception:
                        identity.close()
                        raise
                    emit(log, "captured_specimen", {"id":children[pid].sid,"pid":pid,"created":identity.created})
                for pid, child in list(children.items()):
                    try:
                        descendants = child.live_descendants()
                    except Exception as exc:
                        emit(log, "descendant_diagnostic", {"id":child.sid,"reason":str(exc)})
                        return
                    if not child.identity.alive() and not descendants:
                        emit(log, "specimen_exited", {"id":child.sid,"pid":pid})
                        child.close()
                        del children[pid]
                time.sleep(5)
            emit(log, "observation_finished", {"owner_alive":owner.alive()})
    finally:
        for child in children.values():
            child.close()
        owner.close()


if __name__ == "__main__":
    main()
