"""Durable attempt reservations and checked result receipts."""

from validation.V13 import common as c


def specimen_dir(sid):
    return c.RESULTS / "specimens" / f"{sid:03d}"


def attempt_dir(sid, attempt):
    return specimen_dir(sid) / "attempts" / f"{attempt:03d}"


def outcome(request, plan_sha, *, verify=True, retained=None):
    path = request.parent / "outcome.json"
    if not path.is_file():
        return None
    q, r = c.read(request), c.read(path)
    request_sha = c.digest(request)
    c.need(q["plan_sha256"] == r["plan_sha256"]
           and (q["plan_sha256"] == plan_sha or (retained or {}).get(c.rel(request)) == request_sha)
           and r["request_sha256"] == request_sha
           and all(r[k] == v for k, v in q.items()), f"Outcome differs from reserved request: {path}")
    if verify:
        for key in ("model", "result", "metrics", "history", "native_log"):
            if r.get(key):
                c.checked(c.REPO / r[key], r[key + "_sha256"])
    return r


def known_runs(spec, command_sha, attempts):
    return [*spec["current_signatures"].get(command_sha, []),
            *(a for a in attempts if a["command_sha256"] == command_sha)]
