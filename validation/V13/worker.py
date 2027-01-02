"""Run a sealed V13 attempt and retain its audited outcome across restarts."""

from contextlib import ExitStack, contextmanager
import json
import os
import re
from time import monotonic, sleep
import traceback

import psutil

from validation.peerV3.pipeline_runner import exclusive
from validation.V13 import common as c, models
from validation.V13.receipts import attempt_dir, outcome
from validation.V13.results_io import RESULT_NAME, archive_bytes, evaluate

RUNG = re.compile(r"^Equilibrium recovery rung (\d+):")
TARGET = re.compile(r"^(?:\[OpenSees\] )*Case 'Cyclic': target (\d+)/(\d+) reached$")


def trace(trace_path):
    summary = dict(rung=None, last_target=None, last_stage=None, last_reported_target_by_rung={})
    if not trace_path.is_file():
        return summary
    with trace_path.open("rb") as f:
        for line in f:
            if not line.endswith(b"\n"):
                break
            try:
                seconds, message, pct = json.loads(line)
            except ValueError:
                continue
            if hit := RUNG.match(message):
                summary.update(rung=int(hit[1]), last_target=None)
            if (hit := TARGET.match(message)) and summary["rung"] is not None:
                point = dict(target=int(hit[1]), of=int(hit[2]), seconds=seconds)
                summary["last_reported_target_by_rung"][str(summary["rung"])] = point
                summary["last_target"] = point
            if not message.startswith("  "):
                summary["last_stage"] = message
    return summary


@contextmanager
def slot_lock(seconds):
    """Enforce both the worker ceiling and 120 s isolation even across restarts."""
    while True:
        for group in ((1, 2),) if seconds == c.LONG_TIMEOUT else ((1,), (2,)):
            with ExitStack() as stack:
                try:
                    for slot in group:
                        stack.enter_context(exclusive(c.ROOT / f"solver_slot_{slot}.lock"))
                except RuntimeError:
                    continue
                yield
                return
        sleep(.2)


def validate_request(path, q, plan, sha):
    sid, n = q["id"], q["attempt"]
    c.need(q["plan_sha256"] == sha and 1 <= n <= c.CAP
           and path == attempt_dir(sid, n) / "request.json", "Worker request is outside its sealed specimen slot")
    spec, = (r for r in plan["specimens"] if r["id"] == sid)
    for p, expected in spec["sources"].items():
        c.checked(c.REPO / p, expected)
    model_path, pre = path.parent / "CALIBRATED.mf", path.parent / "preflight.json"
    for k, p in (("model", model_path), ("preflight", pre)):
        c.need(q[k] == c.rel(p), f"Wrong request {k} path")
        c.checked(p, q[k + "_sha256"])
    model, fp = c.read(model_path), c.read(pre)
    models.guard_model(model, spec)
    c.need(fp["command_sha256"] == q["command_sha256"] and fp["assumed_bond"] == q["assumed_bond"],
           "Request and preflight native signatures disagree")
    samples = spec["reference_samples"]
    c.need(q["reference_samples"] == samples, "Wrong reference size")
    retry = q["retry_of"]
    older = spec["current_signatures"].get(q["command_sha256"], [])
    if retry and not any(r["receipt"] == retry for r in older):
        prev = (c.REPO / retry).resolve()
        c.need(prev.is_relative_to(attempt_dir(sid, 1).parent) and prev.name == "outcome.json",
               "Retry does not refer to a verified V13 attempt")
        last = outcome(prev.parent / "request.json", sha, verify=False, retained=plan.get("retained_requests"))
        c.need(last and last["attempt"] < n and last["command_sha256"] == q["command_sha256"], "Retry command changed")
        older = [*older, progress_evidence(last, prev.parent)]
    expected = c.deadline(samples, older)
    c.need(expected == (q["rung_timeout_seconds"], q["rung_timeout_reason"], retry),
           "Rung timeout is outside the sealed 90/120 s policy")
    c.need(all(x["opensees"][c.RUNG_SETTING] == expected[0] for x in model["load_cases"]),
           "Wrong in-model rung timeout")
    return model, fp


def progress_evidence(row, folder):
    if row["status"] == "timeout" and not row.get("last_reported_target_by_rung"):
        return dict(row, last_reported_target_by_rung=trace(folder / "progress.jsonl")["last_reported_target_by_rung"])
    return row


def worker(path):
    c.require_runtime()
    plan, sha = c.open_plan()
    for p in (*plan["solver_sha256"], *(k for k in plan["hashes"] if k.startswith("validation/V13/") and k.endswith(".py"))):
        c.checked(c.REPO / p, plan["hashes"][p])
    root = path.parent
    with ExitStack() as attempt_lock:
        try:
            attempt_lock.enter_context(exclusive(root / "worker.lock"))
        except RuntimeError:
            # A concurrently adopted launch still owns this same reservation.
            return
        if outcome(path, sha, verify=False):
            return
        q = c.read(path)
        c.write(root / "worker.json", dict(pid=os.getpid(), created=psutil.Process().create_time(),
                                           request_sha256=c.digest(path), since=c.now()))
        model, fp = validate_request(path, q, plan, sha)
        native_dir = c.SCRATCH / "work" / sha[:16] / f"{q['id']:03d}" / f"{q['attempt']:03d}"
        native_dir.mkdir(parents=True, exist_ok=True)
        raw = native_dir / RESULT_NAME
        zipped = root / (RESULT_NAME + ".gz")
        trace_file = root / "progress.jsonl"
        start = monotonic()
        solver_error = None
        # A dead controller can leave a worker here. A dead worker can leave
        # a native result here. Neither condition requires another solve.
        if not raw.is_file() and not zipped.is_file():
            with slot_lock(q["rung_timeout_seconds"]):
                if trace_file.is_file():
                    trace_file.rename(root / f"interrupted-progress-{os.getpid()}.jsonl")
                from core.opensees_port.OS_OP import run_opensees_nonlinear_static
                with trace_file.open("x", encoding="utf-8", newline="\n") as f:
                    def progress(message, pct):
                        print(json.dumps([round(monotonic() - start, 3), message, pct]), file=f, flush=True)
                    try:
                        run_opensees_nonlinear_static(model, str(raw), "Cyclic", progress)
                    except Exception as exc:
                        solver_error = f"{type(exc).__name__}: {exc}"
                        traceback.print_exc()
        p = trace(trace_file)
        if raw.is_file() or zipped.is_file():
            out = c.read_result(raw if raw.is_file() else zipped)
            r, metrics = evaluate(model, out, native=fp, seconds=q["rung_timeout_seconds"])
            if metrics is not None:
                metrics["accepted"] = c.passed(r)
                c.write(root / "metrics.json", metrics)
                r.update(metrics=c.rel(root / "metrics.json"), metrics_sha256=c.digest(root / "metrics.json"))
            deletes = []
            for key, file in (("result", raw), ("history", native_dir / "Cyclic_history.csv"),
                              ("native_log", native_dir / "Cyclic_results.opensees.log")):
                compressed = root / (file.name + ".gz")
                if file.is_file():
                    archive_bytes(file, compressed)
                    deletes.append(file)
                if compressed.is_file():
                    r.update({key: c.rel(compressed), key + "_sha256": c.digest(compressed)})
            if solver_error is not None:
                r["cleanup_or_wrapper_error"] = solver_error
        else:
            r = dict(status="solver exception", reason=solver_error, qualification=None,
                     analysis_outcome="exception", force_error=None, energy_error=None, coverage=0.,
                     matched_samples=0, checked_increments=0, rung=p["rung"])
            deletes = []
        r.update(q, receipt=c.rel(root / "outcome.json"), request_sha256=c.digest(path),
                 finished_at=c.now(), wall_seconds=round(monotonic() - start, 3),
                 last_reported_target_by_rung=p["last_reported_target_by_rung"], last_stage=p["last_stage"])
        c.write(root / "outcome.json", r, create=True)
        for file in deletes:
            try:
                file.unlink()
            except OSError:
                pass  # Evidence is already published and verified.
        print(f"#{q['id']} attempt {q['attempt']}: {r['status']}; rung {r['rung']}; "
              f"F/E {r['force_error']} / {r['energy_error']}", flush=True)
