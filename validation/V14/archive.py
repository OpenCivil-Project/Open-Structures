"""Prepare and hash pin the V14 population without writing into prior campaigns."""

from collections import Counter, defaultdict
from math import dist, isclose
from pathlib import Path

import psutil

from core.reference_curve import make_reference_curve, read_peer_reference_metadata
from validation.V13 import common as v13
from validation.V13.archive import file_path as archived_file
from validation.V13.receipts import outcome as v13_outcome
from validation.peerV3.metrics import reference_si
from validation.peerV3.pipeline_runner import exclusive, alive
from validation.peerV3.prepare_specimen import prepare as prepare_source
from validation.peerV3.source_model import parse_force_displacement
from validation.V14 import common as c, models, source_policy as policy
from validation.V14.results_io import evaluate

WAVE1_RESCUE = (347, 298, 350, 368, 66, 155, 112, 355, 15, 208, 204, 154, 68, 113, 177, 72, 356, 377,
                366, 367, 120, 51, 52, 53)
WAVE1_UNLOCK = (20, 21, 23, 25, 201, 202, 107, 108, *range(215, 227), 30, 31, 32, 166, 167, 168, 172, 173, 174,
                *range(187, 196), 369, 370, 371, 374, 392, 393)
WAVE2_UNLOCK = (26, 43, *range(133, 137), *range(145, 149), *range(243, 248), 102, 103, 156, *range(157, 165),
                372, *range(380, 387), 389, 390, 391)
INVENTORY_FIELDS = ("id", "specimen", "failure_type", "status", "reason", "v4_reason", "unlock_tier", "ram_mode",
                    "open_tie_volumetric", "mixed_longitudinal_bars", "assumed_spiral_ltop_zero", "metadata",
                    "metadata_sha256", "history_sha256", "baseline", "baseline_sha256", "audit", "audit_sha256")
CARRY_FIELDS = ("id", "specimen", "campaign", "attempt", "force_error", "energy_error", "coverage",
                "reference_samples", "matched_samples", "checked_increments", "preload_checked", "positive_weights",
                "relaxed_steps", "model", "model_sha256", "result", "result_sha256", "receipt", "receipt_sha256",
                "request", "request_sha256", "history_sha256", "shares_measured_history_with")
OPEN_FIELDS = ("order", "wave", "id", "specimen", "family", "cohort", "failure_type", "unlock_tier", "rig", "ram_mode",
               "open_tie_volumetric", "mixed_longitudinal_bars", "assumed_spiral_ltop_zero", "reference_samples", "flag",
               "pinned_baseline", "baseline_sha256", "prior_force_error", "prior_energy_error", "prior_receipt", "historical_attempts")


class Pins(dict):
    def add(self, path, expected=None):
        path = Path(path)
        key = c.rel(path)
        if key not in self:
            self[key] = c.digest(path)
        c.need(expected is None or self[key] == expected, f"SHA-256 mismatch: {path}")
        return self[key]


def confirm_v13():
    path = c.V13 / "campaign_state.json"
    state = c.read(path)
    c.need(state["status"] in ("complete", "completed") and state["finished"] == state["open_total"] == 117
           and not state["active"] and not state.get("reserved"), "V13 must have finished all 117 specimens")
    p = state["controller"]
    c.need(not alive(p["pid"], p["created"]), "The V13 controller is still running")
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        name = (p.info["name"] or "").lower()
        argv = [s.lower().replace("\\", "/") for s in (p.info["cmdline"] or [])]
        if name.startswith("python"):
            c.need(not any(a.startswith("validation.v13.") or "/validation/v13/" in a or "/peer-v13/" in a for a in argv),
                   f"V13 process still active: PID {p.pid}")
    return state


def source_history(model, path):
    table = parse_force_displacement(path)
    pairs = table["data"]
    raw_x, raw_y = [r[0] for r in pairs], [r[1] for r in pairs]
    curve, = model["reference_curves"]
    p = model["peer_v3"]["reference"]
    x, y = reference_si(model)
    c.need(not table["count_mismatch"] and len(x) == len(pairs) == p["point_count"]
           and raw_x == curve["raw_x"] and raw_y == curve["raw_y"], f"Raw PEER pairs differ: {path}")
    from core.reference_curve import RAM_FIELDS
    fields = {key: curve.get(key) for key in RAM_FIELDS}
    converted = make_reference_curve("audit", raw_x, raw_y, "mm", "kN", **fields,
                                    feff_to_fh=curve.get("feff_to_fh", False), ram_to_fh=curve.get("ram_to_fh", False))
    c.need(all(isclose(a, b, rel_tol=1e-11, abs_tol=1e-7) for a, b in zip(y, converted["y"], strict=True))
           and x == models.cyclic(model)["opensees"]["disp_history"]
           and all(isclose(a, b, rel_tol=1e-12, abs_tol=1e-14) for a, b in zip(x, converted["x"], strict=True)),
           f"Force conversion or commanded displacement path differs: {path}")
    losses = [0.]
    for sign in (-1, 1):
        i = max(range(len(x)), key=lambda j: sign * y[j])
        j = max(range(len(x)), key=lambda j: sign * (x[j] - x[0]))
        if j > i and sign * y[i] > 0 and sign * (x[i] - x[0]) >= 0 and sign * (x[j] - x[i]) >= max(.00005, .05 * abs(x[j] - x[0])):
            losses.append(1 - y[j] / y[i])
    return len(x), max(losses)


def check_source_label(path, sid):
    text = path.read_text(encoding="utf-8-sig")
    labels = [line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("Failure Type:")]
    c.need(labels == ["Flexure"], f"#{sid}: current PEER source is not exactly Failure Type: Flexure")


def flags(m):
    options = m["peer_v3"].get("v14_source_options", {})
    return dict(unlock_tier=options.get("unlock_tier", "legacy"), ram_mode=options.get("ram_fields", {}).get("ram_moment_mode", ""),
                **{k: bool(options.get(k)) for k in ("open_tie_volumetric", "mixed_longitudinal_bars", "assumed_spiral_ltop_zero")})


def spec_record(row, baseline, sources, pins, cohort, *, flag="", family=""):
    sid = int(row["id"])
    c.need(sid not in policy.HARD_EXCLUDED and row["failure_type"] == "Flexure", f"#{sid}: excluded source")
    meta, = (c.REPO / p for p in sources if p.endswith("/metadata.txt"))
    history, = (c.REPO / p for p in sources if p.endswith("/force_displacement.txt"))
    for p, sha in sources.items():
        pins.add(c.REPO / p, sha)
    check_source_label(meta, sid)
    base = c.read(baseline)
    samples, loss = source_history(base, history)
    xyz = {n["id"]: tuple(n[k] for k in ("x", "y", "z")) for n in base["nodes"]}
    if not family:
        from validation.peerV3.source_common import metadata_sections
        desc = next((line.split(":", 1)[1].strip() for line in metadata_sections(meta.read_text(encoding="utf-8-sig"))["Specimen Information"].splitlines()
                     if line.startswith("Name:")), row["specimen"])
        family = desc.split(",", 1)[0]
    spec = dict(id=sid, specimen=row["specimen"], family=family, failure_type="Flexure", cohort=cohort, flag=flag,
                sources=sources, pinned_baseline=c.rel(baseline), baseline_sha256=pins.add(baseline),
                rig=base["peer_v3"]["mechanisms"]["source"]["configuration"], member_length_m=dist(xyz[1], xyz[2]),
                reference_samples=samples, large_drift_loss=loss, physical=models.physical(base, sid),
                immutable_sha256=c.signature(models.immutable_record(base)),
                steel_E_Pa={s["name"]: s["E"] for s in models.steel_groups(base)}, **flags(base))
    models.guard_model(base, spec, watchdog=cohort == "unlock")
    return spec


def verify_floor(pins, old_plan, old_sha):
    carried_file, added_file = c.V13 / "carried_passes.csv", c.V13 / "results/new_passes.csv"
    pins.add(carried_file, old_plan["hashes"][c.rel(carried_file)])
    pins.add(added_file)
    old, added = c.csv_rows(carried_file), c.csv_rows(added_file)
    c.need(len(old) == 44 and len(added) == 18, "V13 did not publish the required 44 + 18 carried floor")
    floor = {}
    for row in (*old, *added):
        sid = int(row["id"])
        receipt, model_path, result = (c.REPO / row[k] for k in ("receipt", "model", "result"))
        expected = old_plan["hashes"].get(row["receipt"]) if row in old else None
        receipt_sha = pins.add(receipt, expected or row.get("receipt_sha256"))
        request = receipt.with_name("request.json")
        native = c.read(receipt)
        if row in added:
            native = v13_outcome(request, old_sha, retained=old_plan.get("retained_requests"))
        c.need(native and native["id"] == sid and native["status"] == "passed" and sid not in floor, f"#{sid}: invalid carried receipt")
        for key, path in (("model", model_path), ("result", result), ("request", request)):
            pins.add(path, native[key + "_sha256"])
            if key in ("model", "result"):
                c.need(row[key + "_sha256"] == native[key + "_sha256"], f"#{sid}: carried ledger and receipt differ for {key}")
        model = c.read(model_path)
        score, _ = evaluate(model, c.read_result(result), watchdog=False)
        c.need(model["peer_v3"]["specimen_id"] == sid and c.passed(score), f"#{sid}: carried result failed independent rescoring")
        for k in ("force_error", "energy_error"):
            c.need(isclose(float(row[k]), score[k], rel_tol=5e-11, abs_tol=1e-13)
                   and isclose(native[k], score[k], rel_tol=5e-11, abs_tol=1e-13), f"#{sid}: carried {k} differs")
            score[k] = native[k]  # exact historic unrounded floor used for promotion
        hist_hash = c.signature(reference_si(model))
        c.need(not row.get("history_sha256") or hist_hash == row["history_sha256"], f"#{sid}: carried reference history changed")
        floor[sid] = dict(score, id=sid, specimen=model["peer_v3"]["specimen_name"],
                          attempt=native.get("attempt", native.get("variant")), campaign=receipt.relative_to(c.REPO).parts[1],
                          model=row["model"], model_sha256=row["model_sha256"], result=row["result"], result_sha256=row["result_sha256"],
                          receipt=row["receipt"], receipt_sha256=receipt_sha, request=c.rel(request), request_sha256=pins[c.rel(request)],
                          history_sha256=hist_hash, shares_measured_history_with=row.get("shares_measured_history_with", ""),
                          assumed_bond=models.assumed_bond(model), **flags(model))
    c.need(len(floor) == 62, "The carried floor must contain 62 different IDs")
    return floor


def catalog(manifest, pins, historical_ids):
    path = c.V4 / "catalog_dispositions.csv"
    pins.add(path)
    rows = {int(r["id"]): r for r in c.csv_rows(path) if r["failure_type"] == "Flexure"}
    c.need(len(rows) == 298 and historical_ids <= rows.keys(), "Pure flexure catalog or historical cohort changed")
    blocked = rows.keys() - historical_ids
    c.need(len(blocked) == 137 and policy.UNLOCK <= blocked and not (policy.UNLOCK & policy.HARD_EXCLUDED.keys()),
           "Expected 137 original unsupported pure flexure IDs")
    prepared, inventory = {}, []
    output = c.ROOT / "prepared"
    for sid in sorted(blocked):
        row, entry = rows[sid], manifest["specimens"][str(sid)]
        meta = c.REPO / row["metadata"]
        check_source_label(meta, sid)
        for path, sha in entry["sources"].items():
            pins.add(c.REPO / path, sha)
        item = dict(row, status="excluded", v4_reason=row["reason"], reason=policy.HARD_EXCLUDED.get(sid, row["reason"]))
        if sid in policy.UNLOCK:
            try:
                opt = policy.options(sid, read_peer_reference_metadata(metadata_path=meta))
            except ValueError as exc:
                item["reason"] = str(exc)
            else:
                prep = prepare_source(sid, output, label="CALIBRATED", options=opt)
                audit = Path(prep["audit_path"])
                item.update(audit=c.rel(audit), audit_sha256=pins.add(audit), unlock_tier=opt["unlock_tier"],
                            ram_mode=opt.get("ram_fields", {}).get("ram_moment_mode", ""),
                            **{k: opt[k] for k in ("open_tie_volumetric", "mixed_longitudinal_bars", "assumed_spiral_ltop_zero")})
                if prep["status"] == "prepared":
                    baseline = Path(prep["baseline_model_path"])
                    spec = spec_record(row, baseline, entry["sources"], pins, "unlock")
                    prepared[sid] = spec
                    item.update(status="prepared", reason="Source and positive native section/integration preflight verified",
                                baseline=spec["pinned_baseline"], baseline_sha256=spec["baseline_sha256"])
                else:
                    item["reason"] = prep["reason"]
        inventory.append(item)
    return rows, prepared, inventory


def historical_attempts(pins, specs, old_sha, old_plan):
    # Keep the reconciled receipts and recorded domains from V13, and fill in
    # attempts that its open-specimen ledger did not need to retain.
    earlier = c.V13 / "prior_attempts.csv"
    pins.add(earlier, old_plan["hashes"][c.rel(earlier)])
    runs = defaultdict(list)
    indexed = set()

    def add(row):
        if row["id"] not in specs or row["status"] in ("unsupported", "invalid integration", "solver exception"):
            return
        if not all(row.get(k) for k in ("model", "model_sha256", "receipt", "receipt_sha256")) or row["receipt"] in indexed:
            return
        indexed.add(row["receipt"])
        runs[row["id"]].append(row)

    for row in c.csv_rows(earlier):
        row["id"] = int(row["id"])
        for field in ("force_error", "energy_error"):
            row[field] = float(row[field]) if row[field] else None
        add(row)
    for version in range(4, 13):
        root = c.ROOT.parent / f"V{version}"
        for path in sorted(root.rglob("outcome.json")):
            corrected = path.with_name("verified_outcome.json")
            if version == 9 and corrected.is_file():
                path = corrected
            relative = c.rel(path)
            if relative in indexed:
                continue
            row = c.read(path)
            # Specimen summaries and reservations without a native run have no
            # model hash bound to an attempt request.
            if row.get("id") not in specs or not row.get("request_sha256") or not row.get("model_sha256"):
                continue
            for key in ("model", "result"):
                f = archived_file(path, row.get(key))
                row[key] = c.rel(f) if f else None
            add(dict(row, campaign=root.name, receipt=relative, receipt_sha256=c.digest(path)))
    for sid in sorted(specs):
        root = c.V13 / "results/specimens" / f"{sid:03}"
        for path in sorted(root.glob("attempts/*/outcome.json")):
            row = v13_outcome(path.with_name("request.json"), old_sha, verify=False, retained=old_plan.get("retained_requests"))
            add(dict(row, campaign="V13", receipt_sha256=c.digest(path)))
    return runs


def choose_prior(spec, rows, pins):
    eligible = []
    for row in rows:
        if row and c.scored(row) and row.get("model") and row.get("result"):
            eligible.append(row)
    for row in sorted(eligible, key=lambda r: (*c.rank(r), r["receipt"])):
        mpath, rpath, path = (c.REPO / row[k] for k in ("model", "result", "receipt"))
        pins.add(mpath, row["model_sha256"])
        m = c.read(mpath)
        try:
            models.guard_model(m, spec)
        except RuntimeError:
            continue  # A historical diagnostic cannot seed changes to measured inputs.
        pins.add(rpath, row["result_sha256"])
        pins.add(path, row.get("receipt_sha256"))
        score, _ = evaluate(m, c.read_result(rpath), watchdog=False)
        if c.scored(score):
            return {**row, **score, "assumed_bond": models.assumed_bond(m)}
    return None


def waves(specs):
    first = (*WAVE1_RESCUE, *WAVE1_UNLOCK)
    c.need(set(WAVE1_UNLOCK) | set(WAVE2_UNLOCK) == policy.UNLOCK, "The unlock priority list must name every requested ID")
    rank = {sid: i for i, sid in enumerate((*first, *WAVE2_UNLOCK))}
    for s in specs.values():
        sid = s["id"]
        s["wave"] = (3 if s["cohort"] == "carried" else 1 if sid in first else 2 if s["cohort"] == "unlock" else 4)

    def key(s):
        wave, sid = s["wave"], s["id"]
        if wave < 3:
            return wave, rank[sid], sid
        if wave == 3:
            return wave, -max(s["carried"][k] for k in ("force_error", "energy_error")), sid
        prior = s["best_prior"]
        return (wave, *(c.rank(prior) if prior else (float("inf"), float("inf"))), sid)

    return sorted(specs.values(), key=key)


def prepare():
    c.require_runtime()
    with exclusive(c.ROOT / "controller.lock"):
        if c.SEAL.exists():
            return verify()
        state = confirm_v13()
        old_plan, old_sha = v13.open_plan()
        c.need(state["plan_sha256"] == old_sha, "V13 state does not match the final plan")
        pins = Pins()
        for p in (c.V13 / "campaign_state.json", v13.SEAL, c.LOCK, c.V4 / "pins.json",
                  c.REPO / "docs/PEER_RAM_GEOMETRY_VERIFICATION.md", c.REPO / "docs/PEER_RAM_CORRECTION_57.csv"):
            pins.add(p)
        pins.add(c.V13 / c.read(v13.SEAL)["plan_file"], old_sha)
        pins.add(c.V4 / "manifest.json", c.read(c.V4 / "pins.json")["manifest.json"])
        manifest = c.read(c.V4 / "manifest.json")
        old_specs = {s["id"]: s for s in old_plan["specimens"]}
        floor = verify_floor(pins, old_plan, old_sha)
        c.table(c.CARRIED, CARRY_FIELDS, (floor[i] for i in sorted(floor)))
        pins.add(c.CARRIED)
        print("Independently rescored and SHA-256 verified 62 carried passes.", flush=True)
        rows, specs, inventory = catalog(manifest, pins, floor.keys() | old_specs.keys())
        c.table(c.INVENTORY, INVENTORY_FIELDS, inventory)
        pins.add(c.INVENTORY)
        results = c.V13 / "results/specimens.csv"
        pins.add(results)
        v13_rows = {int(r["id"]): r for r in c.csv_rows(results)}
        c.need(Counter(r["status"] for r in v13_rows.values()) == {"scored miss": 87, "no score": 12, "passed": 18},
               "Unexpected V13 disposition counts")
        for sid in sorted(floor.keys() | old_specs.keys()):
            entry = manifest["specimens"][str(sid)]
            pins.add(c.V4 / entry["audit"], entry["audit_sha256"])
            baseline = (c.V4 / entry["baseline"]) if entry.get("baseline") else (c.REPO / floor[sid]["model"])
            pins.add(baseline, entry.get("baseline_sha256") or floor[sid]["model_sha256"])
            specs[sid] = spec_record(rows[sid], baseline, entry["sources"], pins, "carried" if sid in floor else "unresolved",
                                     flag="unresolved Kanda inputs" if sid in c.KANDA else "", family=old_specs.get(sid, {}).get("family", ""))
            if sid in floor:
                m = c.read(c.REPO / floor[sid]["model"])
                if sid == 24:
                    specs[sid]["pinned_replay_shear"] = [r["opensees"].get("shear_spring") for r in m["load_cases"]]
                models.guard_model(m, specs[sid])
        runs = historical_attempts(pins, specs, old_sha, old_plan)
        for sid, spec in specs.items():
            archive = runs[sid]
            s13 = old_specs.get(sid, {})
            spec["carried"] = floor.get(sid)
            spec["best_prior"] = spec["carried"] or choose_prior(spec, [*archive, s13.get("best_prior"), s13.get("best_prior_completing")], pins)
            spec["historical_attempts"] = len(archive)
            if archive:
                p = c.ROOT / "historical" / f"{sid:03d}.json"
                keep = ("status", "receipt", "receipt_sha256", "model", "model_sha256", "result", "result_sha256", "campaign",
                        "native_domain_sha256", "rung_timeout_seconds", "qualification", "force_error", "energy_error")
                c.write(p, [{k: r[k] for k in keep if k in r} for r in archive])
                spec.update(history_index=c.rel(p), history_index_sha256=pins.add(p))
        ordered = waves(specs)
        for i, s in enumerate(ordered, 1):
            prior = s["best_prior"] or {}
            s.update(order=i, **{f"prior_{k}": prior.get(k) for k in ("force_error", "energy_error", "receipt")})
        c.table(c.OPEN, OPEN_FIELDS, ordered)
        pins.add(c.OPEN)
        runtime_files = set()
        for folder in (c.ROOT, c.REPO / "core/opensees_port"):
            runtime_files.update(c.rel(p) for p in folder.glob("*.py"))
        runtime_files.update(("core/model.py", "core/mander_model.py", "core/properties.py", "core/reinforcement_geometry.py", "core/reference_curve.py"))
        runtime_files.update(f"validation/V13/{name}.py" for name in ("archive", "common", "models", "schedule", "results_io", "receipts"))
        runtime_files.update(c.rel(p) for p in (c.REPO / "validation/peerV3").glob("*.py"))
        for file in sorted(runtime_files):
            pins.add(c.REPO / file)
        from validation.peerV3.prepare_specimen import preparation_policy
        for file, expected in preparation_policy()["code_sha256"].items():
            pins.add(c.REPO / file, expected)
        wave_counts = dict(Counter(str(s["wave"]) for s in ordered))
        plan = dict(campaign="V14", schema=1, prepared_at=c.now(), runtime_sha256=pins[c.rel(c.LOCK)], hashes=dict(pins),
                    runtime_files=sorted(runtime_files), specimens=ordered, wave_counts=wave_counts, carried_count=len(floor),
                    prior_attempts_indexed=sum(len(v) for v in runs.values()), acceptance_strict_lt=c.LIMIT,
                    attempts_per_specimen=c.CAP, concurrent_workers=c.WORKERS,
                    unlock_counts=dict(Counter(r["status"] for r in inventory)))
        c.write(c.PLAN, plan)
        c.write(c.SEAL, {c.PLAN.name: c.digest(c.PLAN)}, create=True)
        from validation.V14 import reporting
        reporting.publish(plan, {})
        print(f"Sealed {len(ordered)} Flexure specimens. Waves: {wave_counts}; unlock inventory: {plan['unlock_counts']}.", flush=True)


def verify():
    state = confirm_v13()
    plan, sha = c.open_plan(verify_files=True)
    inventory, floor, ordered = (c.csv_rows(p) for p in (c.INVENTORY, c.CARRIED, c.OPEN))
    c.need(len(inventory) == len({int(r["id"]) for r in inventory}) == 137 and len(floor) == plan["carried_count"] == 62
           and len(ordered) == len(plan["specimens"]) and [int(r["id"]) for r in ordered] == [s["id"] for s in plan["specimens"]]
           and plan["wave_counts"] == dict(Counter(r["wave"] for r in ordered)), "Published ledgers disagree with the V14 plan")
    from validation.V14 import reporting
    done = reporting.read_completed(plan, sha)
    for r in reporting.passing_attempts(plan, sha, verify=True):
        c.need(c.passed(r), "Passing ledger contains an unqualified receipt")
    print(f"V13 {state['finished']}/117 complete; V14 plan {sha}. Verified 62 pass hashes, "
          f"{len(inventory)} original exclusions, {len(ordered)} queued, {len(done)} finished, waves {plan['wave_counts']}.")
