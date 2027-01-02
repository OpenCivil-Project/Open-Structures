"""Live campaign ledgers built from durable attempts and the pinned pass floor."""

from collections import Counter
from datetime import UTC, datetime
import json

from validation.peerV3.pipeline_runner import alive
from validation.V14 import common as c, receipts

LAWS = ("concrete_law", "steel_law", "confinement_law", "integration", "modulus_pkg", "assumed_bond", "ram_mode",
        "open_tie_volumetric", "mixed_longitudinal_bars")
PASS_FIELDS = ("id", "specimen", "attempt", *LAWS, "force_error_pct", "energy_error_pct", "max_error_pct", "model_path",
               "model_sha256", "receipt")
SPEC_FIELDS = ("order", "wave", "id", "specimen", "family", "cohort", "unlock_tier", "status", "attempts", "passing_attempts",
               *LAWS, "assumed_spiral_ltop_zero", "flag", "force_error", "energy_error", "force_error_pct", "energy_error_pct",
               "max_error_pct", "coverage", "checked_increments", "reference_samples", "best_origin", "model", "model_sha256",
               "result", "result_sha256", "receipt", "anchor_model", "anchor_receipt", "floor_force_error", "floor_energy_error",
               "floor_receipt", "replay_verification", "finish_reason")
ATTEMPT_FIELDS = ("id", "attempt", "phase", "proposal", "parent", "settings", "replay", "status", "reason", "rung", *LAWS,
                  "coverage", "force_error", "energy_error", "equilibrium", "checked_increments", "reference_samples", "matched_samples",
                  "wall_seconds", "stall_seconds", "max_wall_seconds", "watchdog_timeout_kind", "watchdog_progress", "retry_of",
                  "native_domain_sha256", "receipt", "model", "model_sha256", "result", "result_sha256")


def read_completed(plan, sha):
    done = {}
    for spec in plan["specimens"]:
        sid = spec["id"]
        path = receipts.specimen_dir(sid) / "outcome.json"
        if not path.is_file():
            continue
        r = c.read(path)
        c.need(r["id"] == sid and r["plan_sha256"] == sha, f"Specimen receipt does not match the V14 plan: {path}")
        floor = spec["carried"]
        if floor:
            c.need(c.passed(r) and (r["receipt"] == floor["receipt"] and c.rank(r) == c.rank(floor)
                                    or r["status"] == "improved carried pass" and c.rank(r) < c.rank(floor)),
                   f"#{sid}: carried floor violation")
        done[sid] = r
    return done


def passing_attempts(plan, sha, *, verify=False):
    for spec in plan["specimens"]:
        for path in sorted(receipts.specimen_dir(spec["id"]).glob("attempts/*/outcome.json")):
            # First read only the lightweight receipt; heavy model/results are
            # verified when requested and when a result is first collected.
            if not c.passed(c.read(path)):
                continue
            result = receipts.outcome(path.with_name("request.json"), sha, verify=verify)
            if verify:
                from validation.V14.results_io import evaluate
                m = c.read(c.REPO / result["model"])
                native = c.read(c.REPO / result["preflight"])
                scored, _ = evaluate(m, c.read_result(c.REPO / result["result"]), native=native)
                c.need(c.passed(scored) and c.rank(scored) == c.rank(result), f"Pass did not independently rescore: {path}")
            yield result


def percentages(r):
    if r.get("force_error") is not None and r.get("energy_error") is not None:
        r.update(force_error_pct=r["force_error"] * 100, energy_error_pct=r["energy_error"] * 100,
                 max_error_pct=c.rank(r)[0] * 100)
    return r


def specimen_rows(plan, done):
    rows = []
    for s in plan["specimens"]:
        floor = s["carried"] or {}
        r = {k: s[k] for k in ("order", "wave", "id", "specimen", "family", "cohort", "unlock_tier", "flag", "reference_samples",
                               "ram_mode", "open_tie_volumetric", "mixed_longitudinal_bars", "assumed_spiral_ltop_zero")}
        r.update((dict(floor, status="carried pass", floor_receipt=floor["receipt"], floor_force_error=floor["force_error"],
                       floor_energy_error=floor["energy_error"], best_origin=floor["campaign"]) if floor else {"status": "pending"}), attempts=0)
        r.update(done.get(s["id"], {}))
        r["specimen"] = s["specimen"]
        rows.append(percentages(r))
    return rows


def brief(r):
    return {**{k: r.get(k) for k in ("id", "specimen", "force_error", "energy_error", "assumed_bond", "receipt")},
            "origin": r.get("best_origin") or r.get("campaign") or "V14"}


def headline(plan, rows, done):
    counts = Counter(r["status"] for r in rows)
    waves = {i: dict(total=plan["wave_counts"].get(str(i), 0), finished=0, new_passes=0, improved_carried=0) for i in range(1, 5)}
    tiers = {}
    near = []
    new, improved = [], []
    for s, r in zip(plan["specimens"], rows, strict=True):
        tier = tiers.setdefault(s["unlock_tier"], dict(total=0, finished=0, passes=0, new_passes=0, improved_carried=0))
        tier["total"] += 1
        w = waves[s["wave"]]
        if s["id"] in done:
            w["finished"] += 1
            tier["finished"] += 1
        status = r["status"]
        if status in ("new pass", "carried pass", "improved carried pass"):
            tier["passes"] += 1
            if status == "new pass":
                new.append(brief(r))
                w["new_passes"] += 1
                tier["new_passes"] += 1
            if status == "improved carried pass":
                improved.append(brief(r))
                w["improved_carried"] += 1
                tier["improved_carried"] += 1
        else:
            prior = s["best_prior"] if not c.scored(r) else r
            if prior and c.scored(prior) and not c.passed(prior) and c.rank(prior)[0] < .2:
                near.append(brief({**prior, "id": s["id"], "specimen": s["specimen"]}))
    near.sort(key=lambda r: (*c.rank(r), r["id"]))
    return dict(finished=len(done), open_total=len(rows), waves=waves, tiers=tiers, carried_passes=plan["carried_count"],
                new_passes=len(new), improved_carried_passes=len(improved), total_passes=plan["carried_count"] + len(new),
                new_pass_details=new, improved_carried_details=improved, scored_misses=counts["scored miss"], no_score=counts["no score"],
                closest_near_misses=near[:20])


def markdown(plan, s, all_passes):
    def score_table(title, entries):
        out = ["", f"## {title}", "", "| ID | Specimen | Force | Energy | Receipt |", "| --: | --- | --: | --: | --- |"]
        for r in entries:
            receipt = r["receipt"]
            target = receipt.removeprefix("validation/V14/") if receipt.startswith("validation/V14/") else "../" + receipt.removeprefix("validation/")
            out.append(f"| {r['id']} | {r['specimen']} | {r['force_error']:.2%} | {r['energy_error']:.2%} | [outcome]({target}) |")
        if not entries:
            out.append("| — | None yet | — | — | — |")
        return out

    m = ["# PEER V14 pure flexure calibration", "", f"Refreshed {c.now()}.", "",
         f"**{s['finished']}/{s['open_total']} specimens finished.** "
         f"**{s['carried_passes']} verified carried + {s['new_passes']} new = {s['total_passes']} strict passes.** "
         f"Carried passes improved: **{s['improved_carried_passes']}**.", "",
         f"{all_passes} strict V14 passing attempts logged. {s['scored_misses']} final scored misses; {s['no_score']} final no-score specimens.",
         "", "Strict acceptance requires full chronological coverage, independently checked preload and cyclic equilibrium, "
         "zero relaxed increments, and positive native quadrature. Both unrounded errors must be below 15%.",
         "", "## Wave progress", "", "| Wave | Finished | Total | New strict passes | Carried improved |", "| --: | --: | --: | --: | --: |"]
    for n, w in s["waves"].items():
        m.append(f"| {n} | {w['finished']} | {w['total']} | {w['new_passes']} | {w['improved_carried']} |")
    m.extend(["", "## Unlock tiers", "", f"Inventory: {plan['unlock_counts'].get('prepared', 0)} prepared and "
              f"{plan['unlock_counts'].get('excluded', 0)} excluded out of 137 previously unsupported Flexure IDs.", "",
              "| Tier | Total | Finished | Verified passes | New passes |", "| --- | --: | --: | --: | --: |"])
    for name, t in sorted(s["tiers"].items()):
        m.append(f"| {name} | {t['total']} | {t['finished']} | {t['passes']} | {t['new_passes']} |")
    m += score_table("New V14 winners", s["new_pass_details"])
    m += score_table("Improved carried winners", s["improved_carried_details"])
    m += score_table("Closest unresolved scores below 20%", s["closest_near_misses"])
    m += ["", "## Ledgers", "", "- [Specimens](results/specimens.csv)", "- [New passes](results/new_passes.csv)",
          "- [Improved carried passes](results/improved_carried_passes.csv)", "- [Every strict V14 pass](results/all_passing_attempts.csv)",
          "- [Verified carried floor](carried_passes.csv)", "- [Unlock inventory](unlock_inventory.csv)", "- [Priority order](open_specimens.csv)", ""]
    return "\n".join(m)


def publish(plan, done, passes=()):
    rows = specimen_rows(plan, done)
    stats = headline(plan, rows, done)
    c.table(c.RESULTS / "specimens.csv", SPEC_FIELDS, rows)
    c.table(c.RESULTS / "new_passes.csv", SPEC_FIELDS, (r for r in rows if r["status"] == "new pass"))
    c.table(c.RESULTS / "improved_carried_passes.csv", SPEC_FIELDS, (r for r in rows if r["status"] == "improved carried pass"))
    specs = {r["id"]: r for r in rows}
    c.table(c.RESULTS / "all_passing_attempts.csv", PASS_FIELDS,
            (percentages(dict(r, specimen=specs[r["id"]]["specimen"], model_path=r["model"]))
             for r in sorted(passes, key=lambda r: (specs[r["id"]]["order"], r["attempt"]))))
    c.publish_text(c.ROOT / "SUMMARY.md", markdown(plan, stats, len(passes)))
    return stats


def snapshot():
    if not c.SEAL.is_file():
        return dict(status="not prepared", controller_alive=False)
    plan, sha = c.open_plan()
    s = c.read(c.STATE) if c.STATE.is_file() else dict(status="prepared", current_wave=1, active=[], controller=None)
    p = s.get("controller")
    s["controller_alive"] = bool(p and alive(p["pid"], p["created"]))
    if s["status"] in ("running", "draining") and not s["controller_alive"]:
        s["status"] = "interrupted; resume with run"
    done = read_completed(plan, sha)
    s.update(headline(plan, specimen_rows(plan, done), done))
    s.setdefault("updated_at", plan["prepared_at"])
    s["all_passing_attempts"] = len(c.csv_rows(c.RESULTS / "all_passing_attempts.csv"))
    now = datetime.now(UTC)
    near = {r["id"]: r for r in s["closest_near_misses"]}
    for a in s["active"]:
        folder = c.REPO / a["folder"]
        a["elapsed"] = max(0., (now - datetime.fromisoformat(a["reserved_at"])).total_seconds())
        if (folder / "worker.json").exists():
            w = c.read(folder / "worker.json")
            if alive(w["pid"], w["created"]):
                a["worker_pid"] = w["pid"]
                a["worker_state"] = "waiting for solver slot"
        if (folder / "progress-live.json").exists():
            progress = a["progress"] = c.read(folder / "progress-live.json")
            a["worker_state"] = "solving" if progress["watchdog_state"] in ("preload", "marching", "finalizing") else progress["watchdog_state"]
            age = max(0., (now - datetime.fromisoformat(progress["observed_at"])).total_seconds())
            progress["seconds_without_advance"] = max(0., progress["rung_elapsed"] + age - (progress.get("last_advance") or 0.))
        if (folder / "outcome.json").is_file():
            a["worker_state"] = "outcome saved"
        b = a.get("best")
        if b and .15 <= c.rank(b)[0] < .2 and (b["id"] not in near or c.rank(b) < c.rank(near[b["id"]])):
            near[b["id"]] = b
    s["closest_near_misses"] = sorted(near.values(), key=lambda r: (*c.rank(r), r["id"]))[:20]
    return s


def status():
    print(json.dumps(snapshot(), ensure_ascii=True, indent=2))
