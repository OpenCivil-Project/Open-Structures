"""Run one sealed native solve in a detached V14 worker."""

from contextlib import contextmanager
import json
import os
import re
from time import monotonic, sleep
import traceback

import psutil

from validation.peerV3.pipeline_runner import exclusive
from validation.V14 import common as c, models, receipts
from validation.V14.results_io import RESULT_NAME, archive_bytes, archive_result, evaluate

RUNG = re.compile(r"^Equilibrium recovery rung (\d+):")


class Progress:
    """Expose the child's exact target index without writing every poll to disk."""

    def __init__(self, folder):
        self.folder = folder
        self.start = monotonic()
        self.saved = 0.
        self.data = dict(rung=None, watchdog_state="starting", target=None, of=None, last_advance=None,
                         rung_elapsed=0., last_stage=None)
        self.rung_start = self.start
        self.save(force=True)

    def save(self, *, force=False):
        t = monotonic()
        if force or t - self.saved >= 1:
            c.write(self.folder / "progress-live.json", dict(self.data, elapsed=t - self.start, rung_elapsed=t - self.rung_start,
                                                             observed_at=c.now()))
            self.saved = t

    def write(self, message, percent):
        if hit := RUNG.match(message):
            self.rung_start = monotonic()
            self.data.update(rung=int(hit[1]), target=None, of=None, last_advance=0., watchdog_state="preload")
        if "stalled for" in message or "safety ceiling" in message or "finalization exceeded" in message:
            self.data["watchdog_state"] = "timeout"
        if not message.startswith("  "):
            self.data["last_stage"] = message
        with (self.folder / "progress.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps([round(monotonic() - self.start, 3), message, percent]) + "\n")
        self.save(force=bool(RUNG.match(message)))

    def event(self, kind, stage, index, total, stamp):
        if kind == "targets" and stage > 0:
            self.data.update(watchdog_state="marching", target=0, of=total)
        elif kind == "target" and stage > 0:
            self.data.update(target=index, of=total, last_advance=max(0., stamp - self.rung_start))
        elif kind == "preload":
            self.data["last_advance"] = max(0., stamp - self.rung_start)
        elif kind == "finalizing":
            self.data["watchdog_state"] = "finalizing"
        self.save(force=kind == "finalizing")


@contextmanager
def slot_lock():
    while True:
        for i in range(c.WORKERS):
            lock = exclusive(c.ROOT / f"solver_slot_{i + 1}.lock")
            try:
                lock.__enter__()
            except RuntimeError:
                continue
            try:
                yield
            finally:
                lock.__exit__(None, None, None)
            return
        sleep(.2)


def validate_request(path, q, plan, sha):
    sid, number = q["id"], q["attempt"]
    c.need(q["plan_sha256"] == sha and 1 <= number <= c.CAP and path == receipts.attempt_dir(sid, number) / "request.json",
           "Worker request is outside its sealed V14 slot")
    spec, = (s for s in plan["specimens"] if s["id"] == sid)
    for file, expected in spec["sources"].items():
        c.checked(c.REPO / file, expected)
    for key, filename in (("model", "CALIBRATED.mf"), ("preflight", "preflight.json")):
        f = path.parent / filename
        c.need(q[key] == c.rel(f), f"Incorrect request {key} path")
        c.checked(f, q[key + "_sha256"])
    m, fp = (c.read(c.REPO / q[k]) for k in ("model", "preflight"))
    models.guard_model(m, spec, watchdog=True)
    c.need(q["reference_samples"] == spec["reference_samples"] and q["native_domain_sha256"] == fp["native_domain_sha256"]
           and all(q[k] == v for k, v in models.law_fields(m, fp, spec).items()), "Request and preflight do not agree")
    c.need(q["replay"] == (bool(spec["carried"]) and number == 1), "Carried replay must be attempt 1")
    if q["replay"]:
        src = c.REPO / spec["carried"]["model"]
        c.checked(src, spec["carried"]["model_sha256"])
        pin = c.read(src)
        c.watchdog_model(pin)
        c.need(m == pin, "Carried replay changed fields beyond the watchdog")
    return m, fp


def worker(path):
    c.require_runtime()
    plan, sha = c.open_plan()
    for f in plan["runtime_files"]:
        c.checked(c.REPO / f, plan["hashes"][f])
    root = path.parent
    lock = exclusive(root / "worker.lock")
    try:
        lock.__enter__()
    except RuntimeError:
        return  # A restart raced with a worker that already owns the request.
    try:
        if receipts.outcome(path, sha, verify=False):
            return
        q = c.read(path)
        model, fp = validate_request(path, q, plan, sha)
        c.write(root / "worker.json", dict(pid=os.getpid(), created=psutil.Process().create_time(), since=c.now(),
                                           request_sha256=c.digest(path)))
        native_dir = c.SCRATCH / "work" / sha[:16] / f"{q['id']:03d}" / f"{q['attempt']:03d}"
        native_dir.mkdir(parents=True, exist_ok=True)
        raw, zipped = native_dir / RESULT_NAME, root / "native_score.json.gz"
        trace = root / "progress.jsonl"
        start = monotonic()
        solve_error = None
        if not raw.is_file() and not zipped.is_file():
            with slot_lock():
                if trace.is_file():
                    trace.rename(root / f"interrupted-progress-{os.getpid()}.jsonl")
                progress = Progress(root)

                def callback(msg, pct):
                    progress.write(msg, pct)

                callback.watchdog_event = progress.event
                from core.opensees_port.OS_OP import run_opensees_nonlinear_static
                try:
                    run_opensees_nonlinear_static(model, str(raw), "Cyclic", callback)
                except Exception as exc:
                    solve_error = f"{type(exc).__name__}: {exc}"
                    traceback.print_exc()
                progress.data["watchdog_state"] = "saving evidence"
                progress.save(force=True)
        if raw.is_file() or zipped.is_file():
            out = c.read_result(raw if raw.is_file() else zipped)
            result, metrics = evaluate(model, out, native=fp)
            if not zipped.is_file():
                archive_result(out, zipped)
            result.update(result=c.rel(zipped), result_sha256=c.digest(zipped),
                          watchdog_timeout_kind=out["info"].get("recovery_timeout_kind"))
            if metrics is not None:
                mpath = root / "metrics.json"
                c.write(mpath, metrics)
                result.update(metrics=c.rel(mpath), metrics_sha256=c.digest(mpath))
            native_log = native_dir / "Cyclic_results.opensees.log"
            log_zip = root / "Cyclic_results.opensees.log.gz"
            if native_log.is_file() and not log_zip.is_file():
                archive_bytes(native_log, log_zip)
            if log_zip.is_file():
                result.update(native_log=c.rel(log_zip), native_log_sha256=c.digest(log_zip))
        else:
            result = dict(status="solver exception", reason=solve_error or "Native solver returned no result", qualification=None,
                          analysis_outcome="exception", force_error=None, energy_error=None, coverage=0., rung=None)
        if solve_error and result.get("result"):
            result["cleanup_or_wrapper_error"] = solve_error
        if trace.is_file():
            result.update(progress=c.rel(trace), progress_sha256=c.digest(trace))
        live = root / "progress-live.json"
        reply = root / "outcome.json"
        result.update(q, receipt=c.rel(reply), request_sha256=c.digest(path), finished_at=c.now(),
                      wall_seconds=round(monotonic() - start, 3), watchdog_progress=c.read(live) if live.is_file() else None)
        c.write(reply, result, create=True)
        # All rescore inputs have now been published. Remove only the known
        # regenerable native output files from this V14 scratch slot.
        for f in (raw, native_dir / "Cyclic_history.csv", native_dir / "Cyclic_results.opensees.log"):
            f.unlink(missing_ok=True)
        print(f"#{q['id']} attempt {q['attempt']}: {result['status']}; rung {result['rung']}; "
              f"F/E {result['force_error']} / {result['energy_error']}", flush=True)
    finally:
        lock.__exit__(None, None, None)
