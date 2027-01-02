"""Add a small validated active-run snapshot; no state or handoff changes."""
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
ROOT = PEER.parents[1]
RUNTIME = ROOT / ".agent" / "runtime312" / "python.exe"
sys.path.insert(0, str(PEER))
from peer_owned_processes import Identity, snapshot
from upgrade_peer_queue_at_boundary import command_arguments

ROLES = {
    15572: "Initial rectangular1-14: controllerV5, tunerV5/buildV4/nativeRoutesV4, parallel1",
    12236: "Rectangular31-253 excluding40: controllerV4, tunerV4/buildV4/nativeRoutesV2, parallel2",
    13244: "Rectangular17-30: builder's upgraded queue",
    15664: "Sole progress/summary writerV4",
    5252: "Spiral watcherV2; waits every rectangular1-253 terminal",
}


def describe(pid):
    try:
        identity = Identity(pid)
    except OSError as exc:
        return f"PID{pid}: not running/openable ({exc.errno})"
    try:
        if identity.image != RUNTIME.resolve():
            return f"PID{pid}: image differs; identity details withheld"
        args = command_arguments(identity)
        script = Path(args[2]) if len(args) > 2 else None
        if script and not script.is_absolute():
            script = ROOT / script
        label = script.name if script and script.resolve().is_relative_to(PEER) else "internal runtime worker"
        extra = ""
        if "--id" in args:
            value = args[args.index("--id")+1]
            if value.isdecimal() and 1 <= int(value) <= 416:
                extra = ", specimen" + value
        return f"PID{pid}: running={identity.alive()}, created_FILETIME={identity.created}, script={label}{extra}"
    finally:
        identity.close()


def main():
    now = datetime.now(timezone.utc)
    rows = snapshot()
    lines = [f"PEER active runs captured {now.isoformat()}",
             "Use .agent/runtime312/python.exe -B. Existing source/model/software files protected.",
             "Resume authoritative campaign_status.json PLUS campaign_events using peer_campaign_status_v2.load().",
             "Limits:120s/analysis;25 total trial slots OR1800s/specimen; strict complete force-curve<5% skips remaining trials.",
             "Curve<=20% determines kept; energy reported. Compact model/curve/metrics/log/audit outputs only.",
             "No spiral work until allrectangular1-253 kept/discarded; PID5252 watches this gate.",
             ""]
    for pid, role in ROLES.items():
        lines.append(role)
        lines.append(describe(pid))
        for child, row in rows.items():
            if row["parent"] == pid and row["exe"].lower() == "python.exe":
                lines.append("  child: " + describe(child))
        lines.append("")
    lines += ["Old initialPID12204 and queuePID16112 were upgraded at verified worker/specimen boundaries.",
              "Current34/35 still use reviewed older nativeadaptiveV2; upgrade only at a future empty pair boundary.",
              "Specimen40 native verification consumed its budget; available ordinary OS route remained untried. Do not rerun/reset cap.",
              "80 saved both-route rectangular blockers queued with15-law audits; no actual analyses/source changes in bulk queue.",
              "Snapshot is historical. Verify live PID creation/image/script identities before restarting or controlling processes."]
    target = PEER / ("ACTIVE_RUNS_"+now.strftime("%Y%m%dT%H%M%SZ")+".txt")
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines)+"\n")
    print(target)


if __name__ == "__main__":
    main()
