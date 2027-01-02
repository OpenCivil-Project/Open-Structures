"""Add-only factual final reason for a successful but incomplete queue pass."""
from pathlib import Path
import hashlib
import sys

sys.dont_write_bytecode = True
_wrapper_path = Path(__file__).with_name("watch_peer_campaign_completion_v2.py")
if hashlib.sha256(_wrapper_path.read_bytes()).hexdigest() != "243bf34371a6b07d98f0067c8ae8ab3523f836f56adfbe9d2fd85dc6593fb281":
    raise RuntimeError("Protected completion V2 source changed; inspect before launching")
_wrapper_source = _wrapper_path.read_text(encoding="utf-8")
_caller_name = __name__
__name__ = "_peer_completion_supervisor_v3"
exec(compile(_wrapper_source, str(Path(__file__)), "exec"), globals())
__name__ = _caller_name

_actual_reason_previous = actual_reason


def actual_reason(sid, prior, driver_report):
    try:
        return _actual_reason_previous(sid, prior, driver_report)
    except RuntimeError as exc:
        if not str(exc).startswith("No factual logged reason exists for nonterminal ID"):
            raise
    remaining = budget(PEER / manifest()[sid]["folder"], prior)
    if remaining["remaining_trial_budget"] == 0 or remaining["remaining_time_seconds"] == 0:
        reason = ("Actual recorded shared specimen budget exhausted: "
                  +str(remaining["trial_count"])+" trial slots, "
                  +format(remaining["specimen_elapsed_seconds"], ".6f")+" seconds; "
                  "one bounded catchup did not reset either25/1800 limit")
        return reason, "actual_recorded_shared_budget_evidence"
    if driver_report.get("exit_code") == 0:
        # This describes the observed transport/state outcome, not a fabricated
        # solver error or an unsupported-mechanics claim.
        reason = ("One reviewed bounded catchup completed with actual exit code0; "
                  "ID"+str(sid)+" remained "+str(prior["status"])
                  +" in the authoritative overlay after all phase owners exited "
                  "and every queued result was acknowledged")
        return reason, "actual_catchup_exit_and_authoritative_remaining_status"
    raise RuntimeError("No actual catchup outcome exists for nonterminal ID"+str(sid))


if __name__ == "__main__":
    raise SystemExit(main())
