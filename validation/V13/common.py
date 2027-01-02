"""Paths, receipts and strict acceptance shared by V13 preparation and workers."""

from datetime import UTC, datetime
from functools import lru_cache
import csv
import gzip
import hashlib
import json
from math import isfinite
import os
from pathlib import Path
import uuid

from validation.peerV3.atomic_io import atomic_replace
from validation.peerV3.pipeline_common import PinViolation, checked, read, signature, write
from validation.peerV3.runtime import LOCK, ROOT as REPO, require_runtime

ROOT = Path(__file__).resolve().parent
V4 = REPO / "validation/V4/v4_20261129"
V6 = REPO / "validation/V6/v6_review"
V8 = REPO / "validation/V8/v8_open_cases"
V11 = REPO / "validation/V11"
V12 = REPO / "validation/V12"
PLAN = ROOT / "trial_plan.json"
RECONCILED_PLAN = ROOT / "trial_plan.reconciled.json"
LIVE_PLAN = ROOT / "trial_plan.live.json"
SEAL = ROOT / "pins.json"
STATE = ROOT / "campaign_state.json"
RESULTS = ROOT / "results"
STOP = ROOT / "stop.json"
SCRATCH = REPO.parent / "scratch/peer-v13"
LIMIT, CAP, WORKERS = .15, 60, 2
DEFAULT_TIMEOUT, LONG_TIMEOUT, LONG_SAMPLES = 90, 120, 2500
KANDA = {51, 52, 53}
RUNG_SETTING = "recovery_rung_timeout_seconds"


def need(condition, message):
    if not condition:
        raise PinViolation(message)


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def rel(path):
    return Path(path).relative_to(REPO).as_posix()


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read_result(path):
    with (gzip.open(path, "rb") if str(path).endswith(".gz") else Path(path).open("rb")) as f:
        return json.load(f)


def csv_rows(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def table(path, fields, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with tmp.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, sort_keys=True, ensure_ascii=False) if isinstance(v, (list, dict)) else v
                             for k, v in row.items() if k in fields})
        f.flush()
        os.fsync(f.fileno())
    atomic_replace(tmp, path)


def publish_text(path, text):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with tmp.open("x", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    atomic_replace(tmp, path)


def raw_score(row):
    return all(type(row.get(k)) in (int, float) and isfinite(row[k]) and row[k] >= 0
               for k in ("force_error", "energy_error"))


def rank(row):
    f, e = row["force_error"], row["energy_error"]
    return max(f, e), f + e


def scored(row):
    return (row.get("qualification") == "full balanced history" and row.get("coverage") == 1.0
            and row.get("matched_samples") == row.get("reference_samples", -1)
            and row.get("equilibrium") == "balanced" and row.get("checked_increments", 0) > 0
            and row.get("preload_checked") is True and row.get("positive_weights") is True
            and row.get("relaxed_steps") == 0 and raw_score(row))


def passed(row):
    return scored(row) and max(row["force_error"], row["energy_error"]) < LIMIT


def initial_timeout(samples):
    if samples >= LONG_SAMPLES:
        return LONG_TIMEOUT, f"long reference history ({samples} targets >= {LONG_SAMPLES})"
    return DEFAULT_TIMEOUT, "strict default"


def progressing_timeout(row, samples):
    if row.get("status") != "timeout" or row.get("rung_timeout_seconds") != DEFAULT_TIMEOUT or row.get("rung") not in (0, 1):
        return False
    point = (row.get("last_reported_target_by_rung") or {}).get(str(row["rung"]), {})
    target = point.get("target")
    return (point.get("of") == samples and type(target) is int and 0 <= target <= samples
            and target * 5 >= samples * 3)


def deadline(samples, previous=()):
    """Return (seconds, justification, retry_of), or None to reuse a known signature."""
    if not previous:
        return (*initial_timeout(samples), None)
    if any(r.get("status") != "timeout" or (r.get("rung_timeout_seconds") or 0) >= LONG_TIMEOUT
           for r in previous):
        return None
    if samples >= LONG_SAMPLES:
        return (*initial_timeout(samples), previous[0]["receipt"])
    for row in previous:
        if progressing_timeout(row, samples):
            rung = row["rung"]
            target = row["last_reported_target_by_rung"][str(rung)]["target"]
            return LONG_TIMEOUT, f"90 s rung {rung} timeout after {target}/{samples} targets (>= 60%)", row["receipt"]
    return None


def native_policy(model):
    return all(c["opensees"].get("relax_on_fail") is False and c["opensees"].get("safety_check") is True
               and c["opensees"].get("equilibrium_recovery") is True for c in model["load_cases"])


def assign_timeout(model, seconds):
    for case in model["load_cases"]:
        case["opensees"][RUNG_SETTING] = seconds


def open_plan(*, verify_files=False):
    seal = read(SEAL)
    path = ROOT / seal.get("plan_file", PLAN.name)
    need(path in (PLAN, RECONCILED_PLAN, LIVE_PLAN), "Unknown sealed plan path")
    plan_sha = seal["trial_plan.json"]
    checked(path, plan_sha)
    plan = read(path)
    need(plan["schema"] == 1 and plan["runtime_sha256"] == digest(LOCK), "Wrong V13 plan or PEER runtime lock")
    if verify_files:
        require_runtime()
        for file, expected in plan["hashes"].items():
            checked(REPO / file, expected)
    return plan, plan_sha


@lru_cache(maxsize=1)
def execution_plan():
    return open_plan(verify_files=True)
