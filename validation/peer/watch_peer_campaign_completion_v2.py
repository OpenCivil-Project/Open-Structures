"""Reviewed add-only completion supervisor with exact live creation pins.

V1 is preserved. This wrapper corrects the observed queueV4 identity, pins
all initial owners, and preserves one durable catchup launch per phase.
"""
from pathlib import Path
import hashlib
import sys

sys.dont_write_bytecode = True
_path = Path(__file__).with_name("watch_peer_campaign_completion_v1.py")
_source = _path.read_text(encoding="utf-8")
if hashlib.sha256(_path.read_bytes()).hexdigest() != "5cfb4c98064c5d074c148c6d0e5c759eac90013eb5a2e2b73fbd1cc79af15112":
    raise RuntimeError("Protected completion V1 source changed; inspect before launching")
_changes = [
    ('12236: ("run_peer_unattended_controller_v5.py", (31, 253)),',
     '12236: ("run_peer_unattended_controller_v4.py", (31, 253)),'),
    ('            attempted = False\n            driver_report = {}',
     '''            previous_launches = sorted(directory.glob("catchup_*_"+str(bounds[0])+"_launch.json"))
            attempted = bool(previous_launches)
            driver_report = {}
            if previous_launches:
                saved_launch = read_json(previous_launches[-1])
                saved_report = PEER / saved_launch["report"]
                if saved_report.exists():
                    driver_report = read_json(saved_report)'''),
    ('                    identity = Identity(process.pid)\n                    try:',
     '''                    try:
                        identity = Identity(process.pid)
                    except OSError:
                        process.wait(timeout=10)
                        if not driver_path.exists():
                            new_json(driver_path, {"created_utc": utc(), "exit_code": process.returncode,
                                                   "exception": "Catchup driver exited before its process identity could be captured; actual exit code "+str(process.returncode)})
                        driver_report = read_json(driver_path)
                        new_json(directory / ("catchup_"+run+"_"+str(bounds[0])+"_launch.json"),
                                 {"created_utc": utc(), "owner": {"pid": process.pid, "script": HERE.name, "range": list(bounds),
                                  "validation": "exited_before_identity_capture_no_PID_cleanup_assumed"},
                                  "controller": controller_name, "builder": builder, "source_sha256": hashes,
                                  "nonterminal_before": remaining, "log": str(log_path.relative_to(PEER)),
                                  "report": str(driver_path.relative_to(PEER))})
                        attempted = True
                        continue
                    try:'''),
    ('                if active or uncertain or queued or unknown:',
     '''                if bounds[0] >= 254 and unfinished(state, (1, 253)):
                    time.sleep(args.poll_seconds)
                    continue
                if active or uncertain or queued or unknown:'''),
]
for _before, _after in _changes:
    if _source.count(_before) != 1:
        raise RuntimeError("Protected completion V1 code differs at a reviewed transport guard")
    _source = _source.replace(_before, _after)
_original_name = __name__
__name__ = "_peer_completion_supervisor_v2"
exec(compile(_source, str(Path(__file__)), "exec"), globals())
__name__ = _original_name

PINNED_CREATIONS = {
    15572: 134385675014961629,
    13244: 134385670622346441,
    12236: 134385666490352602,
    5252: 134385675530081504,
    19900: 134385683114963398,
}
_initial_previous = Owners.initial


def pinned_initial(self):
    pins, live = _initial_previous(self)
    for pin in pins:
        if pin.get("created") and pin["created"] != PINNED_CREATIONS[pin["pid"]]:
            # The scanner can still recognize a new independently owned task,
            # but it must never call a reused PID the original pinned owner.
            pin["validation"] = "PID_reused_not_original_owner"
            pin["expected_original_creation"] = PINNED_CREATIONS[pin["pid"]]
    return pins, live


Owners.initial = pinned_initial

if __name__ == "__main__":
    raise SystemExit(main())
