"""Durable reservations and a native domain index for prior solves."""

from collections import defaultdict

from validation.V14 import common as c, models, schedule


def specimen_dir(sid):
    return c.RESULTS / "specimens" / f"{sid:03d}"


def attempt_dir(sid, attempt):
    return specimen_dir(sid) / "attempts" / f"{attempt:03d}"


def outcome(request, sha, *, verify=True):
    path = request.with_name("outcome.json")
    if not path.is_file():
        return None
    q, r = c.read(request), c.read(path)
    c.need(r["plan_sha256"] == q["plan_sha256"] == sha and r["request_sha256"] == c.digest(request)
           and all(r.get(k) == v for k, v in q.items()) and r["receipt"] == c.rel(path), f"Invalid V14 receipt: {path}")
    if verify:
        for k in ("model", "preflight", "result", "metrics", "native_log", "progress"):
            if r.get(k):
                c.checked(c.REPO / r[k], r[k + "_sha256"])
    return r


def fixed_clock_timeout(row):
    return row.get("status") == "timeout" and row.get("rung_timeout_seconds") in (None, "", 90, 120, "90", "120")


def archive_index(spec, sha, should_stop):
    path = spec.get("history_index")
    if not path:
        return {}
    cache = specimen_dir(spec["id"]) / "history_domains.json"
    if cache.is_file():
        saved = c.read(cache)
        if saved["plan_sha256"] == sha:
            return saved["domains"]
    c.checked(c.REPO / path, spec["history_index_sha256"])
    index = defaultdict(list)
    for row in c.read(c.REPO / path):
        if should_stop():
            return None
        if row["status"] in ("solver exception", "unsupported", "invalid integration"):
            continue
        native = row.get("native_domain_sha256")
        if not native:
            p = c.REPO / row["model"]
            if not p.is_file():
                continue  # historical inventory contains retired evidence
            c.checked(p, row["model_sha256"])
            m = c.read(p)
            try:
                models.guard_model(m, spec)
                native = models.preflight(m, enforce_strains=False)["native_domain_sha256"]
            except (c.PinViolation, models.Incompatible, KeyError):
                continue
        index[native].append(row)
    c.write(cache, dict(plan_sha256=sha, domains=dict(index)))
    return index


def historical_score(spec, rows):
    from validation.V14.results_io import evaluate

    for row in sorted((r for r in rows if r.get("result") and r.get("status") in ("scored miss", "passed")
                       and type(r.get("force_error")) in (int, float) and type(r.get("energy_error")) in (int, float)),
                      key=c.rank):
        paths = [c.REPO / row[k] for k in ("model", "result", "receipt")]
        if not all(p.is_file() for p in paths):
            continue
        for k, p in zip(("model", "result", "receipt"), paths, strict=True):
            c.checked(p, row[k + "_sha256"])
        m = c.read(paths[0])
        try:
            models.guard_model(m, spec)
        except c.PinViolation:
            continue
        try:
            score, _ = evaluate(m, c.read_result(paths[1]), watchdog=False)
        except (KeyError, ValueError, c.PinViolation):
            continue  # Evidence without the current qualification fields cannot seed the search.
        if schedule.complete(score):
            return {**row, **score, "assumed_bond": models.assumed_bond(m)}
    return None
