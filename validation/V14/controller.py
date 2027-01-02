"""Run four priority waves with two detached workers and durable search cursors."""

import os
import subprocess
import sys
from math import isclose
from time import monotonic, sleep

import psutil

from validation.peerV3.pipeline_runner import alive, exclusive
from validation.V14 import common as c, models, receipts, reporting, schedule

LENS = ("qualification", "analysis_outcome", "force_error", "energy_error", "coverage", "equilibrium", "checked_increments",
        "preload_checked", "positive_weights", "relaxed_steps", "reference_samples", "matched_samples", "receipt",
        "model", "result", "model_sha256", "result_sha256", "rung", "assumed_bond", "total_energy_ratio", "campaign",
        "native_domain_sha256", "concrete_law", "steel_law", "confinement_law", "integration", "modulus_pkg", "ram_mode",
        "mixed_longitudinal_bars", "open_tie_volumetric", "replay", "attempt")


def lens(r):
    return {k: r[k] for k in LENS if k in r} if r else None


def replay_check(floor, row):
    if not c.passed(row):
        return "did not reproduce a qualifying pass; carried receipt retained"
    if all(floor[k] == row[k] for k in ("force_error", "energy_error")):
        return "exact strict pass"
    if all(isclose(floor[k], row[k], rel_tol=5e-11, abs_tol=1e-13) for k in ("force_error", "energy_error")):
        return "strict pass; agrees within scoring precision"
    return "strict pass with different scores; carried receipt retained as floor"


def select_winner(spec, attempts, known=()):
    floor = spec.get("carried")
    passes = [r for r in attempts if c.passed(r) and (not floor or not r.get("replay"))]
    passing = schedule.best(passes)
    if floor:
        if passing and c.rank(passing) < c.rank(floor):
            return passing, "improved carried pass"
        return floor, "carried pass"
    if passing:
        return passing, "new pass"
    winner = schedule.best([r for r in (*attempts, *known) if r and not c.passed(r)])
    return winner, "scored miss" if winner else "no score"


class Specimen:
    def __init__(self, spec, sha):
        self.spec, self.sha, self.id = spec, sha, spec["id"]
        self.root = receipts.specimen_dir(self.id)
        self.path = self.root / "search.json"
        self.base = c.read(c.REPO / spec["pinned_baseline"])
        self.models = {spec["pinned_baseline"]: self.base}
        self.historical = None
        self.done = None
        if self.path.is_file():
            self.s = c.read(self.path)
            c.need(self.s["id"] == self.id and self.s["plan_sha256"] == sha, f"#{self.id}: invalid search cursor")
        else:
            self.s = dict(id=self.id, plan_sha256=sha, stage=0, cursor=0, queue=schedule.anchors(spec, self.base),
                          attempts=[], events=[], overflow=[], anchor=None, center=None, starts={}, replay_verification=None)
            self.save()
        self.attempts = [receipts.outcome((c.REPO / r).with_name("request.json"), sha, verify=False) for r in self.s["attempts"]]
        c.need(all(r is not None for r in self.attempts), f"#{self.id}: saved cursor refers to a missing outcome")

    def save(self):
        c.write(self.path, self.s)

    def pending(self):
        n = len(self.attempts) + 1
        path = receipts.attempt_dir(self.id, n) / "request.json"
        if path.is_file():
            q = c.read(path)
            c.need(q["plan_sha256"] == self.sha and q["id"] == self.id and q["attempt"] == n <= c.CAP
                   and q["stage_index"] == self.s["stage"] and q["cursor"] == self.s["cursor"], f"#{self.id}: mismatched request")
            return path

    def model(self, parent):
        path = parent["model"]
        if path not in self.models:
            c.checked(c.REPO / path, parent["model_sha256"])
            m = c.read(c.REPO / path)
            models.guard_model(m, self.spec)
            if len(self.models) >= 12:
                self.models = {self.spec["pinned_baseline"]: self.base}
            self.models[path] = m
        return self.models[path]

    def known_scores(self):
        return [e["score"] for e in self.s["events"] if e.get("score")]

    def live_best(self):
        return schedule.best([*self.attempts, *self.known_scores()])

    def singles_done(self):
        return [e for e in self.s["events"] if e["stage_index"] == 2]

    def event(self, recipe, status, reason=None, score=None, domain=None):
        self.s["events"].append(dict(stage_index=self.s["stage"], cursor=self.s["cursor"], **recipe, status=status,
                                     reason=reason, native_domain_sha256=domain, score=lens(score) if score and schedule.complete(score) else None))
        self.s["cursor"] += 1

    def collect(self, path):
        row = receipts.outcome(path, self.sha)
        if row is None:
            return
        self.attempts.append(row)
        self.s["attempts"].append(row["receipt"])
        recipe = dict(label=row["proposal"], settings=row["settings"], parent=row["parent"])
        self.event(recipe, row["status"], row.get("reason"), row, row["native_domain_sha256"])
        if row["replay"]:
            self.s["replay_verification"] = replay_check(self.spec["carried"], row)
        center = self.s["center"]
        if self.s["stage"] >= 4 and c.scored(row) and (not c.scored(center or {}) or c.rank(row) < c.rank(center)):
            self.s["center"] = lens(row)
            self.s["queue"].extend(schedule.refinements(self.spec, self.model(row), row, self.singles_done()))
        self.save()
        c.table(self.root / "attempts.csv", reporting.ATTEMPT_FIELDS, self.attempts)
        print(f"{c.now()} Wave {self.spec['wave']} #{self.id} attempt {row['attempt']}: {row['status']}; "
              f"F/E {row['force_error']} / {row['energy_error']}", flush=True)

    def finish(self, reason):
        winner, status = select_winner(self.spec, self.attempts, [*self.known_scores(), self.spec["best_prior"]])
        anchor = self.s["anchor"] or {}
        self.done = dict(lens(winner) or {}, id=self.id, status=status, attempts=len(self.attempts), plan_sha256=self.sha,
                         finished_at=c.now(), finish_reason=reason, anchor_model=anchor.get("model"), anchor_receipt=anchor.get("receipt"),
                         replay_verification=self.s["replay_verification"], passing_attempts=sum(c.passed(r) for r in self.attempts),
                         floor_force_error=(self.spec["carried"] or {}).get("force_error"),
                         floor_energy_error=(self.spec["carried"] or {}).get("energy_error"),
                         floor_receipt=(self.spec["carried"] or {}).get("receipt"),
                         best_origin=(winner.get("campaign", "V14") if winner else None))
        c.write(self.root / "outcome.json", self.done, create=True)
        print(f"{c.now()} #{self.id} finished: {status} after {len(self.attempts)} V14 attempts ({reason}).", flush=True)

    def advance(self):
        stage = self.s["stage"]
        anchor = schedule.seed([*self.attempts, *self.known_scores()])
        if stage == 0 and not anchor:
            new, queue = 1, schedule.fallback(self.spec, self.base)
        elif stage <= 1:
            if not anchor:
                self.finish("no Stage 0 or fallback anchor completed under strict equilibrium")
                return
            self.s["anchor"] = lens(anchor)
            new, queue = 2, schedule.singles(self.spec, self.model(anchor), anchor)
        elif stage == 2:
            new, queue = 3, schedule.synergies(self.s["anchor"], self.singles_done())
        elif stage == 3:
            self.s["center"] = lens(anchor)
            new, queue = 4, schedule.refinements(self.spec, self.model(anchor), anchor, self.singles_done())
        elif stage == 4:
            new, queue = 5, self.s["overflow"]
            self.s["overflow"] = []
        else:
            self.finish("eligible unique native domains exhausted")
            return
        self.s.update(stage=new, queue=queue, cursor=0)
        self.s["starts"][str(new)] = len(self.attempts)
        self.save()
        print(f"{c.now()} #{self.id}: {schedule.STAGES[new]}; {len(queue)} proposals", flush=True)

    def stage_limit(self):
        n, stage = len(self.attempts), self.s["stage"]
        if stage == 2:
            return n >= c.CAP - 26
        if stage == 3:
            return n >= c.CAP - 12 or n - self.s["starts"][str(stage)] >= 11
        if stage == 4:
            return n >= c.CAP - 4
        return False

    def next_request(self, should_stop):
        if self.done:
            return None
        if p := self.pending():
            return p
        while not should_stop():
            stage, cursor, n = self.s["stage"], self.s["cursor"], len(self.attempts) + 1
            if n > c.CAP:
                self.finish(f"{c.CAP} attempt cap")
                return None
            queue = self.s["queue"]
            if cursor >= len(queue) or self.stage_limit():
                if cursor < len(queue):
                    self.s["overflow"].extend(queue[cursor:])
                self.advance()
                if self.done:
                    return None
                continue
            recipe = queue[cursor]
            replay = bool(self.spec["carried"] and n == 1)
            c.need(not replay or (stage == cursor == 0 and recipe["parent"] == schedule.ref(self.spec["carried"])
                                  and not recipe["settings"]), f"#{self.id}: missing attempt 1 carried replay")
            try:
                model, fp, changes = models.preflight_proposal(self.model(recipe["parent"]), self.spec, recipe["settings"], stage)
            except models.Incompatible as exc:
                if replay:
                    raise c.PinViolation(f"#{self.id}: original carried model no longer passes native preflight: {exc}") from exc
                self.event(recipe, "preflight rejected", str(exc))
                self.save()
                continue
            domain = fp["native_domain_sha256"]
            if not replay and self.historical is None:
                self.historical = receipts.archive_index(self.spec, self.sha, should_stop)
                if self.historical is None:
                    return None
            v14 = [r for r in self.attempts if r["native_domain_sha256"] == domain]
            older = [] if replay else self.historical.get(domain, [])
            prior_done = [r for r in older if not receipts.fixed_clock_timeout(r)]
            prior_timeout = next((r for r in older if receipts.fixed_clock_timeout(r)), None)
            if not replay and (v14 or (prior_done and not prior_timeout)):
                known = schedule.seed(v14)
                if not known and prior_done:
                    known = receipts.historical_score(self.spec, prior_done)
                self.event(recipe, "native domain already ran", (v14 or prior_done)[0]["receipt"], known, domain)
                self.save()
                continue
            if should_stop():
                return None
            root = receipts.attempt_dir(self.id, n)
            mpath, pfpath = root / "CALIBRATED.mf", root / "preflight.json"
            phase = schedule.STAGES[stage]
            if not replay:
                models.tag_model(model, fp, self.spec, phase, changes)
            c.write(mpath, model)
            c.write(pfpath, fp)
            q = dict(id=self.id, attempt=n, stage_index=stage, phase=phase, cursor=cursor, parent=recipe["parent"],
                     proposal=recipe["label"], settings=changes, plan_sha256=self.sha, model=c.rel(mpath), model_sha256=c.digest(mpath),
                     preflight=c.rel(pfpath), preflight_sha256=c.digest(pfpath), native_domain_sha256=domain, replay=replay,
                     retry_of=prior_timeout["receipt"] if prior_timeout else None, reserved_at=c.now(),
                     reference_samples=self.spec["reference_samples"], stall_seconds=c.DEFAULT_STALL_SECONDS,
                     max_wall_seconds=c.DEFAULT_WALL_SECONDS, **models.law_fields(model, fp, self.spec))
            req = root / "request.json"
            c.write(req, q, create=True)
            return req
        return None


def owner(path):
    f = path.parent / "worker.json"
    if f.is_file():
        p = c.read(f)
        if p["request_sha256"] == c.digest(path) and alive(p["pid"], p["created"]):
            return p


def launch(path):
    with (path.parent / "worker.log").open("ab") as f:
        f.write(f"\n{c.now()} controller PID {os.getpid()} launching V14 attempt\n".encode())
        f.flush()
        cmd = [sys.executable, "-I", "-B", "-u"]
        if sys.pycache_prefix:
            cmd += ["-X", f"pycache_prefix={sys.pycache_prefix}"]
        cmd += ["-m", "validation.V14.run", "worker", str(path)]
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
        return subprocess.Popen(cmd, cwd=c.REPO, stdout=f, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW, env=env)


def display(path):
    q = c.read(path)
    fields = ("id", "attempt", "phase", "proposal", "retry_of", "stall_seconds", "max_wall_seconds", "reserved_at")
    return {**{k: q[k] for k in fields}, "folder": c.rel(path.parent), "worker_state": "reserved"}


def run():
    from validation.V14.archive import confirm_v13

    confirm_v13()
    with exclusive(c.ROOT / "controller.lock"):
        plan, sha = c.execution_plan()
        done = reporting.read_completed(plan, sha)
        passes = list(reporting.passing_attempts(plan, sha))
        seen = {r["receipt"] for r in passes}
        p = dict(pid=os.getpid(), created=psutil.Process().create_time(), started_at=c.now())
        wave = next((s["wave"] for s in plan["specimens"] if s["id"] not in done), None)
        actors, active = {}, {}
        terminal, error, last = "running", None, 0.

        def stopped():
            return c.STOP.is_file() and c.read(c.STOP)["controller"] == p

        def state(force=False):
            nonlocal last
            t = monotonic()
            if not force and t - last < 2.:
                return
            current = []
            for sid, (path, proc) in active.items():
                r = display(path)
                if proc:
                    r["launcher_pid"] = proc.pid
                if best := actors[sid].live_best():
                    r["best"] = reporting.brief({**best, **{k: actors[sid].spec[k] for k in ("id", "specimen")}})
                current.append(r)
            c.write(c.STATE, dict(status=terminal, controller=p, plan_sha256=sha, current_wave=wave, finished=len(done),
                                  open_total=len(plan["specimens"]), active=current, error=error, updated_at=c.now(),
                                  next_specimens=[s["id"] for s in plan["specimens"] if s["id"] not in done and s["id"] not in actors][:8]))
            last = t

        def collect(sid, path):
            actor = actors[sid]
            actor.collect(path)
            r = actor.attempts[-1]
            if c.passed(r) and r["receipt"] not in seen:
                passes.append(r)
                seen.add(r["receipt"])
                reporting.publish(plan, done, passes)

        try:
            reporting.publish(plan, done, passes)
            state(True)
            while wave is not None:
                for sid, (path, proc) in list(active.items()):
                    if proc and proc.poll() is None:
                        continue
                    if owner(path):
                        active[sid] = (path, None)
                        continue
                    if (path.parent / "outcome.json").is_file():
                        collect(sid, path)
                        del active[sid]
                        state(True)
                    elif proc:
                        raise RuntimeError(f"#{sid} worker exited {proc.returncode} without a receipt: {path.parent / 'worker.log'}")
                    elif not stopped():
                        active[sid] = (path, launch(path))
                    else:
                        del active[sid]
                if stopped():
                    terminal = "draining" if active else "stopped"
                    state()
                    if not active:
                        break
                    sleep(.25)
                    continue
                unfinished = [s for s in plan["specimens"] if s["wave"] == wave and s["id"] not in done]
                if not unfinished:
                    wave = next((s["wave"] for s in plan["specimens"] if s["id"] not in done), None)
                    state(True)
                    continue
                for spec in unfinished[:c.WORKERS]:
                    sid = spec["id"]
                    if sid in active or stopped():
                        continue
                    if sid not in actors:
                        actors[sid] = Specimen(spec, sha)
                    actor = actors[sid]
                    if req := actor.next_request(stopped):
                        if (req.parent / "outcome.json").is_file() and not owner(req):
                            collect(sid, req)
                        elif not stopped():
                            active[sid] = (req, None if owner(req) else launch(req))
                            print(f"{c.now()} Wave {wave} #{sid} attempt {c.read(req)['attempt']} reserved", flush=True)
                        state(True)
                    if actor.done:
                        done[sid] = actor.done
                        del actors[sid]
                        reporting.publish(plan, done, passes)
                        state(True)
                state()
                sleep(.25)
            if terminal != "stopped":
                terminal = "completed"
        except BaseException as exc:
            terminal, error = "interrupted; resume with run", f"{type(exc).__name__}: {exc}"
            raise
        finally:
            state(True)


def stop():
    snapshot = reporting.snapshot()
    if not snapshot.get("controller_alive") or snapshot["status"] not in ("running", "draining"):
        print("No running V14 controller was reported.")
        return
    c.write(c.STOP, dict(controller=snapshot["controller"], requested_at=c.now()))
    print(f"V14 controller PID {snapshot['controller']['pid']} will stop scheduling and let both active attempts finish.")
