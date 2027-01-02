"""Run the priority waves with durable search cursors and two solver slots."""

import os
import subprocess
import sys
from time import monotonic, sleep

import psutil

from validation.peerV3.pipeline_runner import alive, exclusive
from validation.V13 import common as c, models, reporting, schedule
from validation.V13.receipts import attempt_dir, known_runs, outcome, specimen_dir


class Specimen:
    def __init__(self, spec, sha, retained=None, predecessor=None):
        self.spec, self.sha = spec, sha
        self.id = spec["id"]
        self.root = specimen_dir(self.id)
        self.path = self.root / "search.json"
        self.base = c.read(c.REPO / spec["pinned_baseline"])
        self.done = None
        self.models = {spec["pinned_baseline"]: self.base}
        if self.path.exists():
            self.s = c.read(self.path)
            c.need(self.s["id"] == self.id, f"#{self.id}: search is from another specimen")
            if self.s["plan_sha256"] != sha:
                c.need(self.s["plan_sha256"] == predecessor and self.s["stage"] == 0,
                       f"#{self.id}: search is from another plan")
                self.s.update(plan_sha256=sha, cursor=0, queue=schedule.anchors(spec, self.base), events=[])
                self.save()
        else:
            self.s = dict(plan_sha256=sha, id=self.id, stage=0, cursor=0, queue=schedule.anchors(spec, self.base),
                          attempts=[], events=[], anchor=None, center=None, starts={})
            self.save()
        self.attempts = []
        for receipt in self.s["attempts"]:
            path = (c.REPO / receipt).parent / "request.json"
            result = outcome(path, sha, verify=False, retained=retained)
            if result and result["plan_sha256"] != sha:
                from validation.V13.worker import progress_evidence
                result = progress_evidence(result, path.parent)
            self.attempts.append(result)
        c.need(all(r is not None for r in self.attempts), f"#{self.id}: search refers to a missing outcome")
        self.log_attempts()

    def save(self):
        c.write(self.path, self.s)

    def log_attempts(self):
        c.table(self.root / "attempts.csv", reporting.ATTEMPT_FIELDS, self.attempts)

    def pending(self):
        path = attempt_dir(self.id, len(self.attempts) + 1) / "request.json"
        if path.is_file():
            q = c.read(path)
            c.need(q["stage_index"] == self.s["stage"] and q["cursor"] == self.s["cursor"] and q["plan_sha256"] == self.sha
                   and q["attempt"] == len(self.attempts) + 1 and q["id"] == self.id and q["attempt"] <= c.CAP,
                   f"#{self.id}: outstanding slot disagrees with the search cursor")
            return path

    def model(self, parent):
        path = parent["model"]
        if path not in self.models:
            c.checked(c.REPO / path, parent["model_sha256"])
            m = c.read(c.REPO / path)
            models.guard_model(m, self.spec)
            if len(self.models) > 12:
                self.models = {self.spec["pinned_baseline"]: self.base}
            self.models[path] = m
        return self.models[path]

    def events(self, stage=None):
        return [e for e in self.s["events"] if stage is None or e["stage_index"] == stage]

    def live_best(self):
        return schedule.best([*(e["score"] for e in self.events() if e.get("score")), *self.attempts])

    def skip(self, recipe, status, reason=None, score=None, command_sha=None):
        self.s["events"].append(dict(stage_index=self.s["stage"], cursor=self.s["cursor"], **recipe,
                                     status=status, reason=reason, command_sha256=command_sha, score=lens(score)))
        self.s["cursor"] += 1
        self.save()

    def collect(self, path):
        r = outcome(path, self.sha)
        if r is None:
            return False
        self.attempts.append(r)
        self.s["attempts"].append(r["receipt"])
        stage, cursor = self.s["stage"], self.s["cursor"]
        self.s["events"].append(dict(stage_index=stage, cursor=cursor, label=r["proposal"], settings=r["settings"],
                                     parent=r["parent"], status=r["status"], reason=r.get("reason"),
                                     command_sha256=r["command_sha256"], score=lens(r)))
        next_deadline = c.deadline(self.spec["reference_samples"], known_runs(self.spec, r["command_sha256"], self.attempts))
        if not (next_deadline and next_deadline[0] == c.LONG_TIMEOUT and r["rung_timeout_seconds"] == c.DEFAULT_TIMEOUT):
            self.s["cursor"] += 1
        if stage == 4 and c.scored(r) and not c.passed(r) and c.rank(r) < c.rank(self.s["center"]):
            self.s["center"] = lens(r)
            self.s["cursor"] = 0
            self.s["queue"] = schedule.refinements(self.spec, self.model(r), r, self.events(2))
        self.save()
        self.log_attempts()
        print(f"{c.now()} Wave {self.spec['wave']} #{self.id} attempt {r['attempt']} {r['phase']}: "
              f"{r['status']}; F/E {r['force_error']} / {r['energy_error']}; rung limit {r['rung_timeout_seconds']} s", flush=True)
        if c.passed(r):
            self.finish("first strict pass")
        return True

    def finish(self, reason):
        first = next((a for a in self.attempts if c.passed(a)), None)
        prior = self.spec["best_prior"]
        winner = first or schedule.best([row for row in (self.live_best(), prior) if row is not None])
        anchor = self.s["anchor"] or {}
        status = "passed" if first else "scored miss" if winner else "no score"
        self.done = dict(lens(winner) or {}, id=self.id, status=status, attempts=len(self.attempts), plan_sha256=self.sha,
                         finished_at=c.now(), finish_reason=reason, anchor_model=anchor.get("model"),
                         anchor_receipt=anchor.get("receipt"), v13_scored_attempts=sum(c.scored(a) for a in self.attempts),
                         best_origin=("V13" if winner["receipt"].startswith("validation/V13/") else winner.get("campaign", "prior"))
                         if winner else None)
        c.write(self.root / "outcome.json", self.done, create=True)
        print(f"{c.now()} #{self.id} finished: {status} after {len(self.attempts)} V13 attempts ({reason}).", flush=True)

    def advance(self):
        stage = self.s["stage"]
        best = self.live_best()
        if stage == 0 and not best:
            new, q = 1, schedule.fallback(self.spec, self.base)
        elif stage <= 1:
            if not best:
                self.finish("no compatible, completing stage 0 anchor")
                return
            self.s["anchor"] = lens(best)
            new, q = 2, schedule.singles(self.spec, self.model(best), best)
        elif stage == 2:
            new, q = 3, schedule.synergies(self.s["anchor"], self.events(2))
        elif stage == 3:
            self.s["center"] = lens(best)
            new, q = 4, schedule.refinements(self.spec, self.model(best), best, self.events(2))
        else:
            self.finish("eligible search exhausted")
            return
        self.s.update(stage=new, queue=q, cursor=0)
        self.s["starts"][str(new)] = len(self.attempts)
        self.save()
        print(f"{c.now()} #{self.id}: {schedule.STAGES[new]}; {len(q)} proposals", flush=True)

    def stage_limit(self):
        stage = self.s["stage"]
        n = len(self.attempts)
        if stage == 1 and self.live_best():
            return True
        if stage == 2:
            return n >= c.CAP - 14
        if stage == 3:
            return n >= c.CAP - 6 or n - self.s["starts"][str(stage)] >= 9
        return False

    def next_request(self, should_stop):
        if self.done is not None:
            return None
        if request := self.pending():
            return request
        # A pass saved before an interrupted controller's last write is
        # always terminal, including when resuming with a fresh process.
        if any(c.passed(r) for r in self.attempts):
            self.finish("first strict pass")
            return None
        while not should_stop():
            stage, cursor, n = self.s["stage"], self.s["cursor"], len(self.attempts) + 1
            if n > c.CAP:
                self.finish("60 attempt cap")
                return None
            if self.stage_limit() or cursor >= len(self.s["queue"]):
                # A qualified 90 s run gets its single replay even if it
                # landed on a reserved stage boundary.
                last = self.s["events"][-1] if self.s["events"] else {}
                pending_retry = (last.get("status") == "timeout" and last.get("stage_index") == stage
                                 and last.get("cursor") == cursor)
                if not pending_retry:
                    self.advance()
                    if self.done:
                        return None
                    continue
            recipe = self.s["queue"][cursor]
            try:
                model, fp, changes = models.preflight_proposal(self.model(recipe["parent"]), self.spec, recipe["settings"], stage)
            except models.Incompatible as exc:
                self.skip(recipe, "preflight rejected", str(exc))
                continue
            sig = fp["command_sha256"]
            previous = known_runs(self.spec, sig, self.attempts)
            gate = c.deadline(self.spec["reference_samples"], previous)
            if gate is None:
                self.skip(recipe, "signature already ran", previous[0]["receipt"], schedule.best(previous), sig)
                continue
            seconds, reason, retry_of = gate
            if should_stop():
                return None
            root = attempt_dir(self.id, n)
            mpath, pfpath = root / "CALIBRATED.mf", root / "preflight.json"
            phase = schedule.STAGES[stage]
            models.tag_model(model, fp, phase, changes, seconds)
            c.write(mpath, model)
            c.write(pfpath, fp)
            q = dict(id=self.id, attempt=n, stage_index=stage, phase=phase, cursor=cursor, parent=recipe["parent"],
                     settings=changes, proposal=recipe["label"], plan_sha256=self.sha,
                     model=c.rel(mpath), model_sha256=c.digest(mpath), preflight=c.rel(pfpath), preflight_sha256=c.digest(pfpath),
                     command_sha256=sig, native_domain_sha256=fp["native_domain_sha256"], assumed_bond=fp["assumed_bond"],
                     reference_samples=self.spec["reference_samples"], rung_timeout_seconds=seconds,
                     rung_timeout_reason=reason, retry_of=retry_of, reserved_at=c.now())
            req = root / "request.json"
            c.write(req, q, create=True)
            return req
        return None


def lens(r):
    if not r or not c.scored(r):
        return None
    return {k: r[k] for k in ("qualification", "force_error", "energy_error", "coverage", "equilibrium", "checked_increments",
                              "preload_checked", "positive_weights", "relaxed_steps", "reference_samples", "matched_samples",
                              "receipt", "model", "result", "model_sha256", "result_sha256", "rung", "rung_timeout_seconds",
                              "rung_timeout_reason", "assumed_bond", "total_energy_ratio", "command_sha256", "campaign") if k in r}


def owner(path):
    f = path.parent / "worker.json"
    if f.is_file():
        p = c.read(f)
        if p["request_sha256"] == c.digest(path) and alive(p["pid"], p["created"]):
            return p


def launch(path):
    log = path.parent / "worker.log"
    with log.open("ab") as f:
        f.write(f"\n{c.now()} controller PID {os.getpid()} launching reserved attempt\n".encode())
        f.flush()
        cmd = [sys.executable, "-I", "-B", "-u", "-X", f"pycache_prefix={sys.pycache_prefix}",
               "-m", "validation.V13.run", "worker", str(path)]
        return subprocess.Popen(cmd, cwd=c.REPO, stdout=f, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)


def display(path):
    q = c.read(path)
    return {**{k: q[k] for k in ("id", "attempt", "phase", "settings", "proposal", "rung_timeout_seconds", "retry_of")},
            "folder": c.rel(path.parent), "worker_state": "reserved"}


def run():
    c.require_runtime()
    with exclusive(c.ROOT / "controller.lock"):
        plan, sha = c.execution_plan()
        found = reporting.read_completed(plan, sha)
        p = dict(pid=os.getpid(), created=psutil.Process().create_time(), started_at=c.now())
        current_wave = next((s["wave"] for s in plan["specimens"] if s["id"] not in found), None)
        active, actors, reserved = {}, {}, {}
        error, terminal = None, "running"
        last_update = 0.

        def stopped():
            if c.STOP.is_file():
                target = c.read(c.STOP)["controller"]
                return (target["pid"], target["created"]) == (p["pid"], p["created"])
            return False

        def state(force=False):
            nonlocal last_update
            t = monotonic()
            if not force and t - last_update < 3:
                return
            current = []
            for sid, (path, proc) in active.items():
                entry = display(path)
                if proc:
                    entry["launcher_pid"] = proc.pid
                best = actors[sid].live_best()
                entry["best"] = reporting.brief({**best, "id": sid, "specimen": actors[sid].spec["specimen"],
                                                "best_origin": "V13" if best["receipt"].startswith("validation/V13/") else "prior"}) if best else None
                current.append(entry)
            waiting = [display(path) for sid, path in reserved.items() if sid not in active]
            c.write(c.STATE, dict(status=terminal, controller=p, plan_sha256=sha, current_wave=current_wave,
                                  active=current, reserved=waiting, finished=len(found), open_total=len(plan["specimens"]),
                                  next_specimens=[s["id"] for s in plan["specimens"] if s["id"] not in found and s["id"] not in actors][:8],
                                  error=error, updated_at=c.now()))
            last_update = t

        def retire():
            for sid, actor in list(actors.items()):
                if actor.done:
                    found[sid] = actor.done
                    del actors[sid]
                    reporting.publish(plan, found)
                    state(True)

        def reap():
            for sid, (path, proc) in list(active.items()):
                if (path.parent / "outcome.json").is_file():
                    if proc is not None and proc.poll() is None:
                        continue
                    if proc is None and owner(path):
                        continue
                    actors[sid].collect(path)
                    del active[sid]
                    reserved.pop(sid, None)
                    state(True)
                elif proc is not None and proc.poll() is not None:
                    if owner(path):
                        active[sid] = (path, None)
                    else:
                        raise RuntimeError(f"Worker exited {proc.returncode} without an outcome for #{sid}; see {path.parent / 'worker.log'}")
                elif proc is None and not owner(path):
                    # The orphan lost its process before publishing; recover
                    # the same slot and any native result it already wrote.
                    if not stopped():
                        active[sid] = (path, launch(path))
                    else:
                        del active[sid]

        try:
            reporting.publish(plan, found)
            state(True)
            while current_wave is not None:
                reap()
                retire()
                if stopped():
                    terminal = "draining" if active else "stopped"
                    state()
                    if not active:
                        break
                    sleep(.25)
                    continue
                unfinished = [s for s in plan["specimens"] if s["wave"] == current_wave and s["id"] not in found]
                if not unfinished:
                    current_wave = next((s["wave"] for s in plan["specimens"] if s["id"] not in found), None)
                    state(True)
                    continue
                for s in unfinished[:c.WORKERS]:
                    if s["id"] not in actors:
                        actor = actors[s["id"]] = Specimen(s, sha, plan.get("retained_requests"), plan.get("predecessor_plan_sha256"))
                        if req := actor.pending():
                            if (req.parent / "outcome.json").is_file() and not owner(req):
                                actor.collect(req)
                                continue
                            if owner(req):
                                active[actor.id] = (req, None)
                            reserved[actor.id] = req
                for sid, actor in list(actors.items()):
                    if sid in active or sid in reserved:
                        continue
                    if stopped():
                        break
                    path = actor.next_request(stopped)
                    if path:
                        reserved[sid] = path
                retire()
                if stopped():
                    continue
                long_active = any(c.read(path)["rung_timeout_seconds"] == c.LONG_TIMEOUT for path, _ in active.values())
                isolated = [(sid, path) for sid, path in reserved.items()
                            if sid not in active and c.read(path)["rung_timeout_seconds"] == c.LONG_TIMEOUT]
                pending = [(sid, path) for sid, path in reserved.items() if sid not in active]
                if not long_active and (not isolated or not active):
                    batch = isolated[:1] if isolated else pending[:c.WORKERS - len(active)]
                    for sid, path in batch:
                        if stopped():
                            break
                        active[sid] = (path, None if owner(path) else launch(path))
                        print(f"{c.now()} reserved Wave {current_wave} #{sid} attempt {c.read(path)['attempt']}", flush=True)
                    if batch:
                        state(True)
                state()
                sleep(.25)
            if terminal != "stopped":
                terminal = "complete"
        except BaseException as exc:
            terminal, error = "interrupted; resume with run", f"{type(exc).__name__}: {exc}"
            raise
        finally:
            state(True)


def stop():
    snapshot = reporting.snapshot()
    if not snapshot.get("controller_alive") or snapshot["status"] not in ("running", "draining"):
        print("No running V13 controller was reported.")
        return
    p = snapshot["controller"]
    stop_file = dict(controller=p, requested_at=c.now())
    c.write(c.STOP, stop_file)
    print(f"Controller PID {p['pid']} will stop scheduling and let active attempts save. Resume with .\\tools\\peer_v13.ps1 run")


def report():
    try:
        with exclusive(c.ROOT / "controller.lock"):
            plan, sha = c.open_plan()
            reporting.publish(plan, reporting.read_completed(plan, sha))
    except RuntimeError as exc:
        if not str(exc).startswith("Another process owns "):
            raise
        if not reporting.snapshot().get("controller_alive"):
            raise
    print(c.ROOT / "SUMMARY.md")
