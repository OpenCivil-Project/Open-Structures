"""Add a validated current snapshot with configurable rectangular queue PID."""
from datetime import datetime, timezone
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
import capture_peer_active_runs as previous
from peer_owned_processes import Identity, snapshot

PEER, ROOT, RUNTIME = previous.PEER, previous.ROOT, previous.RUNTIME


def describe(pid, expected=None):
    try:
        identity = Identity(pid)
    except OSError as exc:
        return f"PID{pid}: not running/openable ({exc.errno})"
    try:
        if identity.image != RUNTIME.resolve():
            return f"PID{pid}: runtime image differs; identity details withheld"
        args = previous.command_arguments(identity)
        script = Path(args[2]) if len(args) > 2 else None
        if script and not script.is_absolute():
            script = ROOT / script
        if not script or not script.resolve().is_relative_to(PEER) or (expected and script.name not in expected):
            return f"PID{pid}: expected PEER script differs; identity details withheld"
        suffix = ""
        if "--id" in args:
            sid = args[args.index("--id")+1]
            if sid.isdecimal() and 1 <= int(sid) <= 416:
                suffix = ", specimen=" + sid
        return f"PID{pid}: alive={identity.alive()}, created_FILETIME={identity.created}, script={script.name}{suffix}"
    finally:
        identity.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rectangular-pid", type=int, default=12236)
    parser.add_argument("--progress-pid", type=int, default=19900)
    args = parser.parse_args()
    roles = [
        (15572, "Initial1-14 upgraded queue", {"run_peer_unattended_controller_v5.py", "run_peer_unattended_controller_v6.py"}),
        (args.rectangular_pid, "Rectangular31-253 queue excluding40", {"run_peer_unattended_controller_v4.py", "run_peer_unattended_controller_v6.py"}),
        (13244, "Rectangular17-30 upgraded batch", {"run_peer_unattended_controller_v5.py", "run_peer_unattended_controller_v6.py"}),
        (args.progress_pid, "Sole parallel-result/summary/progress writer", {"peer_parallel_progress_v5.py"}),
        (5252, "Spiral watcher; awaits every rectangular1-253 terminal", {"watch_peer_spiral_phase_v2.py"}),
    ]
    now, rows = datetime.now(timezone.utc), snapshot()
    lines = ["PEER active runs captured " + now.isoformat(),
             "Use .agent/runtime312/python.exe -B; add-only outputs and read-only git.",
             "Authoritative resume: peer_campaign_status_v2.load() overlays campaign_status.json and campaign_events.",
             "120s per analysis;25 total trial slots OR1800s/specimen; full complete force-curve<5% stops remaining trials.",
             "Curve<=20% determines kept; energy reported. Only compact model/curve/metrics/log/audit outputs.",
             "V6 future queue: source-reported shear/slip pilot before laws, standard/buildV6, nativeRoutesV4.",
             "Loading-detail guard blocks exact audited schedule/compliance gaps278/296/297 before both routes.", ""]
    for pid, label, allowed in roles:
        lines.extend([label, describe(pid, allowed)])
        for child, row in rows.items():
            if row["parent"] == pid and row["exe"].lower() == "python.exe":
                lines.append("  child: " + describe(child))
        lines.append("")
    lines.extend(["Current specimens finish at their existing limits before any queue-boundary replacement.",
                  "Specimen40 consumed its native-verification budget while an ordinary OS route remained untried; do not rerun/reset caps.",
                  "Spiral work starts only when allrectangular1-253 are kept/discarded; saved preflight models remain provisional.",
                  "This snapshot is historical. Verify retained process creation/image/script before controlling any PID."])
    target = PEER / ("ACTIVE_RUNS_"+now.strftime("%Y%m%dT%H%M%SZ")+".txt")
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines)+"\n")
    print(target)


if __name__ == "__main__":
    main()
