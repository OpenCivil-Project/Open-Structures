"""Read and seal the historical cohort, results, and current command exclusions."""

from collections import Counter, defaultdict
from math import dist, isclose
from pathlib import Path

from validation.peerV3 import source_model
from validation.peerV3.metrics import reference_si
from validation.peerV3.pipeline_common import v4_rung_seconds
from validation.peerV3.pipeline_runner import exclusive
from validation.V13 import common as c, models
from validation.V13.results_io import evaluate

CARRIED = c.ROOT / "carried_passes.csv"
PRIOR = c.ROOT / "prior_attempts.csv"
OPEN = c.ROOT / "open_specimens.csv"
CARRY_FIELDS = ("id", "specimen", "label", "selected_attempt", "force_error", "energy_error",
                "model", "model_sha256", "result", "result_sha256", "receipt", "receipt_sha256",
                "reference_samples", "history_sha256", "shares_measured_history_with")
PRIOR_FIELDS = ("id", "campaign", "attempt", "mode", "diagnostic", "status", "force_error", "energy_error",
                "equilibrium", "coverage", "rung", "reference_samples", "matched_samples", "rung_timeout_seconds",
                "last_reported_target_by_rung", "model", "model_sha256", "result", "result_sha256", "receipt",
                "receipt_sha256", "original_receipt", "current_semantics", "command_sha256", "native_domain_sha256", "index_note")
OPEN_FIELDS = ("order", "wave", "id", "specimen", "family", "rig", "reference_samples", "pinned_baseline",
               "best_prior_force_error", "best_prior_energy_error", "best_prior_model", "best_prior_receipt",
               "best_prior_campaign", "eligible_anchor_force_error", "eligible_anchor_energy_error", "eligible_anchor_model",
               "eligible_anchor_receipt", "prior_attempts", "current_signatures", "Ec_Pa", "Ec_source",
               "eps_c0_compat", "large_drift_loss", "flag", "data_issue")


class Pins(dict):
    def add(self, path, expected=None):
        path = Path(path)
        key = c.rel(path)
        sha = self.get(key)
        if sha is None:
            sha = self[key] = c.digest(path)
        c.need(expected is None or sha == expected, f"Archived SHA-256 mismatch: {path}")
        return sha


def checked_archive(folder, pins):
    path = folder / "manifest.json"
    pin = folder / "pins.json"
    pins.add(path, c.read(pin)["manifest.json"])
    pins.add(pin)
    return c.read(path)


def file_path(receipt, value):
    if not value:
        return None
    p = Path(value)
    if p.is_absolute():
        return p
    if (c.REPO / p).is_file():
        return c.REPO / p
    return receipt.parent / p


def score_archive(row, model, result):
    try:
        score, _ = evaluate(model, c.read_result(result))
    except (ValueError, KeyError, c.PinViolation):
        return None
    if not c.scored(score):
        return None
    for k in ("force_error", "energy_error"):
        if row.get(k) is not None:
            c.need(isclose(float(row[k]), score[k], rel_tol=5e-11, abs_tol=1e-13),
                   f"Stored {k} differs from native history: {result}")
    return score


def carry(pins):
    source = c.V8 / "carried_passes.csv"
    newer = c.V11 / "results/new_passes.csv"
    pins.add(source)
    pins.add(newer)
    first, last = c.csv_rows(source), c.csv_rows(newer)
    c.need(len(first) == 43 and len(last) == 1 and int(last[0]["id"]) == 262,
           "Expected 43 V8 carried passes plus V11 #262")
    ledger, histories = [], defaultdict(list)
    for row in (*first, *last):
        sid = int(row["id"])
        receipt, model, result = [c.REPO / row[k] for k in ("receipt", "model", "result")]
        r = c.read(receipt)
        c.need(int(r["id"]) == sid and r["status"] == "passed", f"#{sid}: carried receipt is not an accepted pass")
        for key, p in (("model", model), ("result", result), ("request", receipt.parent / "request.json")):
            pins.add(p, r[key + "_sha256"])
        pins.add(receipt)
        m = c.read(model)
        c.need(m["peer_v3"]["specimen_id"] == sid, f"Wrong carried model: {model}")
        s = score_archive(r, m, result)
        c.need(s is not None and c.passed(s), f"#{sid}: carried result no longer verifies as a strict pass")
        history_sha = c.signature(reference_si(m))
        histories[history_sha].append(sid)
        ledger.append(dict(row, id=sid, label=row.get("label", "carried over from V11"),
                           specimen=m["peer_v3"]["specimen_name"], selected_attempt=row.get("selected_attempt", row.get("variant")),
                           force_error=r["force_error"], energy_error=r["energy_error"],
                           model_sha256=r["model_sha256"], result_sha256=r["result_sha256"],
                           receipt_sha256=pins[c.rel(receipt)], reference_samples=s["reference_samples"],
                           history_sha256=history_sha, shares_measured_history_with=row.get("shares_measured_history_with", "")))
    c.need(len({r["id"] for r in ledger}) == 44 and [sorted(ids) for ids in histories.values() if len(ids) > 1] == [[48, 50]],
           "Unexpected duplicated carried history or specimen ID")
    c.table(CARRIED, CARRY_FIELDS, sorted(ledger, key=lambda r: r["id"]))
    pins.add(CARRIED)
    return ledger


def source_history(base, history):
    rows = source_model.parse_force_displacement(history)["data"]
    x, f = reference_si(base)
    pv = base["peer_v3"]["reference"]
    rc = base["reference_curves"][0]
    c.need(len(rows) == len(x) == pv["point_count"] and rc["raw_x"] == [r[0] for r in rows]
           and rc["raw_y"] == [r[1] for r in rows], f"Source pairs are not the complete chronological history: {history}")
    c.need(x == models.cyclic(base)["opensees"]["disp_history"]
           and all(isclose(r[0] * .001, a, rel_tol=1e-12, abs_tol=1e-14) for r, a in zip(rows, x, strict=True)),
           f"Displacement commands differ from source targets: {history}")
    ratio = pv["axial_load_N"] / pv["Lmeas_m"] if pv["source_force_quantity"] == "Feff" else 0.
    c.need(all(isclose(b, r[1] * 1000 - ratio * a, rel_tol=1e-11, abs_tol=1e-7)
               for r, a, b in zip(rows, x, f, strict=True)), f"The audited FH conversion differs: {history}")
    loss = []
    for sign in (-1, 1):
        i = max(range(len(x)), key=lambda j: sign * f[j])
        j = max(range(len(x)), key=lambda j: sign * (x[j] - x[0]))
        if j > i and sign * f[i] > 0 and sign * (x[i] - x[0]) >= 0 and sign * (x[j] - x[i]) >= max(.00005, .05 * abs(x[j] - x[0])):
            loss.append(1 - f[j] / f[i])
    return len(x), max([0., *loss])


def build_specs(open_rows, pins, manifest, m6, m8):
    specs = {}
    for row in open_rows:
        sid, key = int(row["id"]), row["id"]
        v4 = manifest["specimens"][key]
        baseline = c.V4 / v4["baseline"]
        pins.add(baseline, v4["baseline_sha256"])
        pins.add(c.V4 / v4["audit"], v4["audit_sha256"])
        for p, sha in v4["sources"].items():
            pins.add(c.REPO / p, sha)
        base = c.read(baseline)
        core = models.immutable_record(base)
        for folder, other in ((c.V6, m6), (c.V8, m8)):
            if sibling := other["specimens"].get(key):
                p = folder / sibling["baseline"]
                pins.add(p, sibling["baseline_sha256"])
                c.need(models.immutable_record(c.read(p)) == core, f"#{sid}: pinned {folder.name} measured inputs disagree with V4")
        history, = (c.REPO / p for p in v4["sources"] if p.endswith("/force_displacement.txt"))
        samples, loss = source_history(base, history)
        coords = [[node[k] for k in ("x", "y", "z")] for node in base["nodes"]]
        cfg = base["peer_v3"]["mechanisms"]["source"]
        c.need(len(coords) == 2 and len(base["elements"]) == 1, f"#{sid}: unexpected pinned member domain")
        specs[key] = dict(id=sid, specimen=row["specimen"], family=row["family"], flag="unresolved Kanda inputs" if sid in c.KANDA else "",
                          data_issue=row["data_issue"], v8_outcome=row["current_outcome"], reference_samples=samples,
                          sources=v4["sources"], pinned_baseline=c.rel(baseline), baseline_sha256=pins[c.rel(baseline)],
                          immutable_sha256=c.signature(core), steel_E_Pa=models.materials(base)[1]["E"],
                          rig=cfg["configuration"], member_length_m=dist(*coords),
                          physical=models.physical(base, sid), large_drift_loss=loss)
        models.guard_model(base, specs[key])
    return specs


def normalize(path, campaign, indexed=None, *, current=False):
    indexed = indexed or {}
    rec = c.read(path)
    model = indexed.get("model") or rec.get("model")
    result = indexed.get("result") or rec.get("result")
    model, result = [file_path(path, v) if v else None for v in (model, result)]
    return dict(id=int(rec["id"]), campaign=campaign, attempt=rec.get("variant", rec.get("attempt")),
                mode=rec.get("run_mode", rec.get("phase")), diagnostic=rec.get("diagnostic", str(indexed.get("diagnostic")).lower() == "true"),
                status=rec["status"], force_error=rec.get("force_error"), energy_error=rec.get("energy_error"),
                equilibrium=rec.get("equilibrium"), coverage=rec.get("coverage"),
                rung=rec.get("rung"), reference_samples=rec.get("reference_samples"), matched_samples=rec.get("matched_samples"),
                model=c.rel(model) if model else None, result=c.rel(result) if result else None, receipt=c.rel(path),
                model_sha256=rec.get("model_sha256"), result_sha256=rec.get("result_sha256"), receipt_sha256=c.digest(path),
                current_semantics=current, rung_timeout_seconds=None,
                last_reported_target_by_rung=rec.get("last_reported_target_by_rung"))


def add_bench(rows, solver, pins):
    for folder in (c.V12 / "regression/070/A1", c.V12 / "regression/262/C4", c.V12 / "profiling/after_wall",
                   c.V12 / "profiling/after_profile"):
        timing, result = folder / "timing.json", folder / "Cyclic_results.json"
        t = c.read(timing)
        if t["core_sha256"] != solver:
            continue
        m = c.read(c.REPO / t["model"])
        rp, _ = evaluate(m, c.read_result(result))
        pins.add(timing)
        pins.add(c.REPO / t["model"], t["model_sha256"])
        rows.append(dict(rp, id=m["peer_v3"]["specimen_id"], campaign="V12 verification", attempt=folder.name,
                         mode="serial", diagnostic=False, model=t["model"], model_sha256=t["model_sha256"],
                         result=c.rel(result), result_sha256=pins.add(result), receipt=c.rel(timing), receipt_sha256=pins[c.rel(timing)],
                         current_semantics=True, rung_timeout_seconds=t["timeout_per_rung_s"]))


def index_prior(solver, spec_map, pins):
    found = {}
    saved = c.V8 / "saved_attempts.csv"
    pins.add(saved)
    for row in c.csv_rows(saved):
        if row["receipt"]:
            p = c.REPO / row["receipt"]
            found[c.rel(p)] = normalize(p, row["campaign"], row)
    for p in sorted(c.V8.rglob("outcome.json")):
        found[c.rel(p)] = normalize(p, "V8")
    for version in range(9, 13):
        root = c.ROOT.parent / f"V{version}"
        trial_file = root / "trial_plan.json"
        pins.add(trial_file)
        plan = c.read(trial_file)
        token = pins[c.rel(trial_file)]
        current = (plan.get("runtime_sha256") == c.digest(c.LOCK)
                   and all(plan.get("hashes", {}).get(path) == sha for path, sha in solver.items()))
        for p in sorted((root / "results").rglob("outcome.json")):
            rec = c.read(p)
            if current:
                c.need(rec["plan_sha256"] == token, f"Current-semantics receipt has wrong trial plan: {p}")
                pins.add(p.parent / "request.json", rec["request_sha256"])
            corrected = p.with_name("verified_outcome.json")
            if version == 9 and corrected.is_file():
                pins.add(p, c.read(corrected)["original_receipt_sha256"])
                pins.add(corrected)
                found[c.rel(p)] = dict(normalize(corrected, f"V{version}"), original_receipt=c.rel(p))
            else:
                found[c.rel(p)] = normalize(p, f"V{version}", current=current)
    rows = list(found.values())
    add_bench(rows, solver, pins)
    current_by_id, best_by_id, best_completing = defaultdict(lambda: defaultdict(list)), {}, {}
    for row in rows:
        if not row["current_semantics"] or not row["model"] or not row["result"] or str(row["id"]) not in spec_map:
            continue
        for k in ("model", "result", "receipt"):
            pins.add(c.REPO / row[k], row[k + "_sha256"])
        m = c.read(c.REPO / row["model"])
        out = c.read_result(c.REPO / row["result"])
        row["rung_timeout_seconds"] = out["info"][c.RUNG_SETTING]
        try:
            fp = models.preflight(m, enforce_strains=False)
        except models.Incompatible as exc:
            row["index_note"] = "Native domain could not be rebuilt: " + str(exc)
            continue
        # Independently confirm readback on runs with a completed domain. A timeout
        # can omit domain fields in the final native envelope.
        info = out["info"]
        for k in ("integration", "material_commands", "bond_interfaces"):
            if "opensees_" + k in info:
                c.need(c.signature(fp["native_" + k]) == c.signature(info["opensees_" + k]),
                       f"Archived native {k} changed: {row['receipt']}")
        if row["status"] in ("passed", "scored miss"):
            qualified, _ = evaluate(m, out)
            if c.scored(qualified):
                row.update(qualified)
        row["assumed_bond"] = fp["assumed_bond"]
        row.update({k: fp[k] for k in ("command_sha256", "native_domain_sha256")})
        current_by_id[str(row["id"])][row["command_sha256"]].append(row)

    grouped = defaultdict(list)
    for row in rows:
        if row["model"] and row["result"] and c.raw_score(row) and row["equilibrium"] == "balanced":
            grouped[str(row["id"])].append(row)
    for key, spec in spec_map.items():
        for row in sorted(grouped[key], key=lambda r: (*c.rank(r), not r["current_semantics"], bool(r["diagnostic"]))):
            mp, rp = c.REPO / row["model"], c.REPO / row["result"]
            m = c.read(mp)
            anchor_issue = None
            try:
                models.guard_model(m, spec)
            except (c.PinViolation, ValueError) as exc:
                anchor_issue = str(exc)
            if any(case["opensees"].get("shear_spring") for case in m["load_cases"]):
                anchor_issue = "prior diagnostic series shear"
            if models.integration(m) == models.RAD and spec["rig"] not in models.RIGS:
                anchor_issue = "rig does not establish a single root hinge"
            if anchor_issue:
                row["index_note"] = "Ineligible as V13 anchor: " + anchor_issue
            if anchor_issue and key in best_completing:
                continue
            pins.add(mp, row["model_sha256"])
            pins.add(rp, row["result_sha256"])
            pins.add(c.REPO / row["receipt"], row["receipt_sha256"])
            score = score_archive(row, m, rp)
            if score:
                row["coverage"] = score["coverage"]
                entry = {**row, **score, "assumed_bond": models.assumed_bond(m)}
                best_completing.setdefault(key, entry)
                if not anchor_issue:
                    best_by_id[key] = entry
                    break
            else:
                row["index_note"] = "Score did not independently qualify"
    rows.sort(key=lambda r: (r["id"], r["receipt"]))
    c.table(PRIOR, PRIOR_FIELDS, rows)
    pins.add(PRIOR)
    return rows, current_by_id, best_by_id, best_completing


def waves(specs):
    def sort(spec):
        if spec["best_prior_completing"]:
            return (*c.rank(spec["best_prior_completing"]), spec["id"])
        return float("inf"), float("inf"), spec["id"]
    for spec in specs:
        prior = spec["best_prior_completing"]
        if not prior:
            spec["wave"] = 3
        elif not spec["flag"] and (max(prior["force_error"], prior["energy_error"]) < .28
                                   or min(prior["force_error"], prior["energy_error"]) < c.LIMIT):
            spec["wave"] = 1
        else:
            spec["wave"] = 2
    return sorted(specs, key=lambda s: (s["wave"], bool(s["flag"]), *sort(s)))


def retain_initial(pins):
    from validation.V13.receipts import outcome, specimen_dir
    plan, sha = c.open_plan()
    c.need(not plan.get("predecessor_plan_sha256"), "Initial launch was already reconciled")
    pins.add(c.PLAN, sha)
    requests = {}
    for path in sorted((c.RESULTS / "specimens").glob("*/attempts/*/request.json")):
        r = outcome(path, sha)
        c.need(r and r["stage_index"] == 0 and r["attempt"] == 1, f"Expected a finished initial launch attempt: {path}")
        folder = specimen_dir(r["id"])
        current = c.read(folder / "search.json")
        c.need(current["stage"] == 0 and r["receipt"] in current["attempts"] and not (folder / "outcome.json").exists(),
               f"Initial launch attempt is not in its durably saved search: {path}")
        requests[c.rel(path)] = pins.add(path)
        pins.add(path.parent / "outcome.json")
        pins.add(path.parent / "progress.jsonl")
        for k in ("model", "result", "metrics", "history", "native_log"):
            if r.get(k):
                pins.add(c.REPO / r[k], r[k + "_sha256"])
    c.need(len(requests) == 2, "Expected exactly the two completed initial launch attempts")
    return sha, requests


def prepare(reconcile_initial=False):
    c.require_runtime()
    with exclusive(c.ROOT / "controller.lock"):
        if c.SEAL.exists() and not reconcile_initial:
            return verify()
        pins = Pins()
        old_sha, retained = retain_initial(pins) if reconcile_initial else (None, {})
        manifest = checked_archive(c.V4, pins)
        v6, v8 = checked_archive(c.V6, pins), checked_archive(c.V8, pins)
        c.need(v4_rung_seconds(manifest) == c.DEFAULT_TIMEOUT, "Unexpected V4 rung policy")
        pins.add(c.LOCK, manifest["runtime_sha256"])
        for folder in (c.ROOT, c.REPO / "core/opensees_port"):
            for p in sorted(folder.glob("*.py")):
                pins.add(p)
        for path in ("validation/peerV3/source_model.py", "validation/peerV3/metrics.py",
                     "validation/peerV3/mechanism_policy.py", "core/reference_curve.py",
                     "validation/V8/v8_open_cases/evidence/Sakai_Hibi_Otani_Aoyama_JCI_1990_2074.pdf",
                     "validation/V6/v6_review/evidence/Sugano_1996_WCEE.pdf"):
            pins.add(c.REPO / path)
        solver = {p: sha for p, sha in pins.items() if p.startswith("core/opensees_port/")}
        expected = c.read(c.V12 / "trial_plan.json")["hashes"]
        c.need(all(expected.get(p) == sha for p, sha in solver.items()), "Solver no longer matches the sealed V12 implementation")
        carried = carry(pins)
        print(f"Verified {len(carried)} carried passes (43 unique histories) with original model and result hashes.", flush=True)
        open_path = c.V8 / "results/open_cases.csv"
        pins.add(open_path)
        opened = [r for r in c.csv_rows(open_path) if int(r["id"]) != 262]
        c.need(len(opened) == len({r["id"] for r in opened}) == 117
               and not ({int(r["id"]) for r in opened} & {r["id"] for r in carried}), "Open and carried cohorts overlap or changed")
        specs = build_specs(opened, pins, manifest, v6, v8)
        print("Verified all 117 complete source histories and pinned V4/V6/V8 measured inputs.", flush=True)
        history, current, best, complete = index_prior(solver, specs, pins)
        by_id = Counter(str(r["id"]) for r in history)
        for key, spec in specs.items():
            spec.update(prior_attempts=by_id[key], best_prior=best.get(key), best_prior_completing=complete.get(key),
                        current_signatures=current[key], current_signature_count=len(current[key]))
        order = waves(list(specs.values()))
        wave_counts = dict(Counter(str(s["wave"]) for s in order))
        c.need(wave_counts.get("3") == 51, "The archive no-score cohort no longer matches the 51 expected specimens")
        c.need([r["id"] for r in order[:3]] == [264, 70, 405], "Unexpected ordering of the first three Wave 1 specimens")
        csv_order = []
        for i, spec in enumerate(order, 1):
            spec["order"] = i
            p, a = spec["best_prior_completing"] or {}, spec["best_prior"] or {}
            csv_order.append(dict(spec, **spec["physical"], current_signatures=spec["current_signature_count"],
                                  **{"best_prior_" + k: p.get(k) for k in ("force_error", "energy_error", "model", "receipt", "campaign")},
                                  **{"eligible_anchor_" + k: a.get(k) for k in ("force_error", "energy_error", "model", "receipt")}))
        c.table(OPEN, OPEN_FIELDS, csv_order)
        c.table(c.ROOT / "kanda_flagged.csv", OPEN_FIELDS, [r for r in csv_order if r["id"] in c.KANDA])
        pins.add(OPEN)
        pins.add(c.ROOT / "kanda_flagged.csv")
        plan = dict(schema=1, prepared_at=c.now(), runtime_sha256=pins[c.rel(c.LOCK)], solver_sha256=solver,
                    hashes=dict(pins), specimens=order, wave_counts=wave_counts,
                    prior_attempts_indexed=len(history), carried_count=44, acceptance_strict_lt=c.LIMIT,
                    attempts_per_specimen=c.CAP, concurrent_workers=c.WORKERS)
        final_plan = c.RECONCILED_PLAN if old_sha else c.PLAN
        if old_sha:
            plan.update(predecessor_plan_sha256=old_sha, retained_requests=retained)
        c.write(final_plan, plan)
        sha = c.digest(final_plan)
        c.write(c.SEAL, {"trial_plan.json": sha, "plan_file": final_plan.name}, create=not old_sha)
        from validation.V13.reporting import read_completed, publish
        publish(plan, read_completed(plan, sha))
        print(f"Sealed {len(history)} historical attempts; Wave 1/2/3 counts: {wave_counts}.", flush=True)


def verify():
    plan, plan_sha = c.open_plan(verify_files=True)
    c.need(plan_sha == c.read(c.SEAL)["trial_plan.json"], "Verification and worker must use the same plan SHA-256")
    rows = c.csv_rows(CARRIED)
    c.need(len(rows) == plan["carried_count"] == 44, "Carried pass ledger changed")
    for row in rows:
        for k in ("model", "result", "receipt"):
            c.need(plan["hashes"][row[k]] == row[k + "_sha256"], f"Unpinned carried {k}: #{row['id']}")
    c.need(len(plan["specimens"]) == 117, "Wrong sealed open cohort")
    print(f"Verified 44 carried pass hashes, 117 pinned open specimens, {plan['prior_attempts_indexed']} indexed attempts and V12 solver identity.")


def repair_unstarted():
    """Retain the first solves and archive reservations that failed before OpenSees."""
    from validation.peerV3.pipeline_runner import alive
    from validation.V13.receipts import attempt_dir, specimen_dir
    c.require_runtime()
    with exclusive(c.ROOT / "controller.lock"):
        plan, source_sha = c.open_plan()
        c.need(c.read(c.SEAL)["plan_file"] == c.RECONCILED_PLAN.name and len(plan.get("retained_requests", {})) == 2,
               "Unstarted reservation repair applies only to the initial reconciled run")
        state = c.read(c.STATE)
        bad_sha = state["plan_sha256"]
        c.need(bad_sha != source_sha and bad_sha in plan["hashes"].values(), "No previous plan SHA mismatch to repair")
        for sid in (70, 264):
            folder = specimen_dir(sid)
            slot = attempt_dir(sid, 2)
            saved = c.ROOT / "recovery" / "unstarted-reservations" / str(sid)
            request = c.read((slot if slot.exists() else saved) / "request.json")
            search = c.read(folder / "search.json")
            c.need(request["id"] == sid and request["attempt"] == 2 and request["plan_sha256"] == bad_sha
                   and search["stage"] == 0 and len(search["attempts"]) == 1 and search["plan_sha256"] == bad_sha
                   and not (folder / "outcome.json").exists(), "Unexpected stage 0 history in unstarted repair")
            if slot.is_dir():
                own = c.read(slot / "worker.json")
                c.need(not alive(own["pid"], own["created"]) and not (slot / "outcome.json").exists()
                       and not (slot / "progress.jsonl").exists()
                       and not (c.SCRATCH / "work" / bad_sha[:16] / f"{sid:03d}" / "002").exists(),
                       "Reservation has live or published solver evidence")
                c.need(slot.resolve().is_relative_to(c.RESULTS.resolve()) and
                       saved.resolve().is_relative_to(c.ROOT.resolve()), "Recovery folder escaped V13")
                saved.parent.mkdir(parents=True, exist_ok=True)
                slot.rename(saved)
        hashes = plan["hashes"]
        hashes[c.rel(c.RECONCILED_PLAN)] = source_sha
        for p in c.ROOT.glob("*.py"):
            hashes[c.rel(p)] = c.digest(p)
        for p in (c.ROOT / "recovery" / "unstarted-reservations").rglob("request.json"):
            hashes[c.rel(p)] = c.digest(p)
        plan["predecessor_plan_sha256"] = bad_sha
        c.write(c.LIVE_PLAN, plan)
        final_sha = c.digest(c.LIVE_PLAN)
        c.write(c.SEAL, {"plan_file": c.LIVE_PLAN.name, "trial_plan.json": final_sha})
        live_plan, started_sha = c.open_plan(verify_files=True)
        c.need(final_sha == started_sha and plan == live_plan, "Controller verification returned a different sealed plan")
        print("Reconciled two unstarted reservations; the two original solve receipts are retained.")
