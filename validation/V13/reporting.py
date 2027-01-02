"""Publish the live specimen ledger and the pass register from durable receipts."""

from collections import Counter
import json

from validation.peerV3.pipeline_runner import alive
from validation.V13 import common as c
from validation.V13.receipts import specimen_dir

SPEC_FIELDS = ("order", "wave", "id", "specimen", "family", "flag", "status", "attempts", "rung_timeout_seconds",
               "rung_timeout_reason", "force_error", "energy_error", "force_rmse_pct", "energy_error_pct",
               "assumed_bond", "coverage", "checked_increments", "reference_samples", "best_origin",
               "model", "result", "receipt", "model_sha256", "result_sha256", "best_prior_force_error",
               "best_prior_energy_error", "best_prior_receipt", "anchor_model", "anchor_receipt", "finish_reason")
ATTEMPT_FIELDS = ("id", "attempt", "phase", "proposal", "parent", "settings", "status", "reason", "rung",
                  "rung_timeout_seconds", "rung_timeout_reason", "retry_of", "assumed_bond", "coverage",
                  "force_error", "energy_error", "equilibrium", "checked_increments", "reference_samples",
                  "matched_samples", "wall_seconds", "command_sha256", "native_domain_sha256", "receipt",
                  "model", "model_sha256", "result", "result_sha256", "last_reported_target_by_rung")


def read_completed(plan, sha):
    done = {}
    for spec in plan["specimens"]:
        p = specimen_dir(spec["id"]) / "outcome.json"
        if p.is_file():
            row = c.read(p)
            c.need(row["plan_sha256"] == sha and row["id"] == spec["id"], f"Specimen receipt is from another plan: {p}")
            done[spec["id"]] = row
    return done


def specimen_rows(plan, done):
    rows = []
    for spec in plan["specimens"]:
        prior = (spec.get("best_prior_completing") or spec["best_prior"]) or {}
        r = {k: spec[k] for k in ("order", "wave", "id", "specimen", "family", "flag", "reference_samples")}
        r.update(status="pending", attempts=0, best_prior_force_error=prior.get("force_error"),
                 best_prior_energy_error=prior.get("energy_error"), best_prior_receipt=prior.get("receipt"))
        r.update(done.get(spec["id"], {}))
        for key, label in (("force_error", "force_rmse_pct"), ("energy_error", "energy_error_pct")):
            if r.get(key) is not None:
                r[label] = r[key] * 100
        rows.append(r)
    return rows


def headline(plan, rows):
    counts = Counter(r["status"] for r in rows)
    passes = [brief(r) for r in rows if r["status"] == "passed"]
    near = []
    for r in rows:
        if r["status"] == "passed":
            continue
        best = brief(r)
        if not c.raw_score(best) or (r["best_prior_force_error"] is not None
                                     and c.rank(dict(force_error=r["best_prior_force_error"], energy_error=r["best_prior_energy_error"])) < c.rank(best)):
            best.update(force_error=r["best_prior_force_error"], energy_error=r["best_prior_energy_error"],
                        origin="prior", receipt=r["best_prior_receipt"])
        if c.raw_score(best):
            near.append(best)
    near.sort(key=lambda r: (*c.rank(r), r["id"]))
    return dict(carried_passes=plan["carried_count"], new_passes=len(passes), new_pass_details=passes,
                new_pure_member_passes=sum(not r["assumed_bond"] for r in passes),
                new_assumed_bond_passes=sum(bool(r["assumed_bond"]) for r in passes),
                total_passes=plan["carried_count"] + len(passes),
                scored_misses=counts["scored miss"], no_score=counts["no score"], pending=counts["pending"],
                finished=len(rows) - counts["pending"], open_total=len(rows), wave_counts=plan["wave_counts"],
                closest_near_misses=near[:12])


def brief(row):
    return dict(id=row["id"], specimen=row["specimen"], force_error=row.get("force_error"),
                energy_error=row.get("energy_error"), assumed_bond=row.get("assumed_bond", False),
                origin=row.get("best_origin"), receipt=row.get("receipt"))


def md(plan, rows, stats):
    def pct(v):
        return "-" if v is None else f"{v:.2%}"

    s = ["# PEER V13 calibration", "", f"Refreshed {c.now()}.",
         "", f"**{stats['finished']}/{stats['open_total']} open specimens finished.** "
         f"**{stats['carried_passes']} carried + {stats['new_passes']} new = {stats['total_passes']} passes.**",
         "", f"New passes: {stats['new_pure_member_passes']} pure member, "
         f"{stats['new_assumed_bond_passes']} with assumed bond. "
         f"Finished scored misses: {stats['scored_misses']}. Finished without a qualifying score: {stats['no_score']}.",
         "", "Acceptance requires a complete chronological FH history, independently balanced preload and cyclic increments, "
         "zero relaxed steps, positive native weights, and both unrounded errors strictly below 15%. "
         "Kanda #51–#53 remain flagged at the end of Wave 2; their PEER inputs are unchanged.",
         "", "## New V13 passes", "", "| ID | Specimen | Force | Energy | Assumed bond | Receipt |",
         "| --: | --- | --: | --: | :--: | --- |"]
    for r in stats["new_pass_details"]:
        receipt = r["receipt"].removeprefix("validation/V13/")
        s.append(f"| {r['id']} | {r['specimen']} | {pct(r['force_error'])} | {pct(r['energy_error'])} | "
                 f"{'yes' if r['assumed_bond'] else 'no'} | [outcome]({receipt}) |")
    if not stats["new_pass_details"]:
        s.append("| – | No new V13 passes yet | – | – | – | – |")
    s.extend(["", "## Closest unresolved scores", "", "| ID | Force | Energy | Source |", "| --: | --: | --: | --- |"])
    for r in stats["closest_near_misses"]:
        s.append(f"| {r['id']} | {pct(r['force_error'])} | {pct(r['energy_error'])} | {r['origin'] or 'prior'} |")
    s.extend(["", "## Ledgers", "", "- [Current open specimens](results/specimens.csv)", "- [New passes](results/new_passes.csv)",
              "- [Carried passes with SHA-256](carried_passes.csv)", f"- [Prior attempts ({plan['prior_attempts_indexed']:,})](prior_attempts.csv)",
              "- [Wave order and prior anchors](open_specimens.csv)", "- [Kanda discrepancy ledger](kanda_flagged.csv)", ""])
    return "\n".join(s)


def publish(plan, done):
    rows = specimen_rows(plan, done)
    stats = headline(plan, rows)
    c.table(c.RESULTS / "specimens.csv", SPEC_FIELDS, rows)
    c.table(c.RESULTS / "new_passes.csv", SPEC_FIELDS, [r for r in rows if r["status"] == "passed"])
    c.publish_text(c.ROOT / "SUMMARY.md", md(plan, rows, stats))
    return stats


def snapshot():
    if not c.SEAL.is_file():
        return dict(status="not prepared", controller_alive=False)
    plan, sha = c.open_plan()
    s = c.read(c.STATE) if c.STATE.is_file() else dict(status="prepared", active=[], current_wave=1, controller=None)
    p = s.get("controller")
    s["controller_alive"] = bool(p and alive(p["pid"], p["created"]))
    if s["status"] in ("running", "draining") and not s["controller_alive"]:
        s["status"] = "interrupted; resume with run"
    done = read_completed(plan, sha)
    s.update(headline(plan, specimen_rows(plan, done)))
    s.setdefault("updated_at", plan["prepared_at"])
    # Read only the progress files of attempts that remain in the snapshot.
    if s.get("active"):
        from validation.V13.worker import trace
        for r in s["active"]:
            folder = c.REPO / r["folder"]
            if (folder / "outcome.json").exists():
                r["worker_state"] = "outcome saved"
            if (folder / "worker.json").exists():
                w = c.read(folder / "worker.json")
                if alive(w["pid"], w["created"]):
                    r["worker_pid"] = w["pid"]
                    r["worker_state"] = "solving" if (folder / "progress.jsonl").exists() else "starting"
            r["progress"] = trace(folder / "progress.jsonl")
        entries = {r["id"]: r for r in s["closest_near_misses"]}
        for a in s["active"]:
            b = a.get("best")
            if b and (b["id"] not in entries or c.rank(b) < c.rank(entries[b["id"]])):
                entries[b["id"]] = b
        s["closest_near_misses"] = sorted(entries.values(), key=lambda r: (*c.rank(r), r["id"]))[:12]
    return s


def status():
    print(json.dumps(snapshot(), ensure_ascii=True, indent=2))
