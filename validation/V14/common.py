"""Campaign paths, immutable inputs, and the strict pass contract."""

from functools import lru_cache
from pathlib import Path

from core.opensees_port.os_rung_worker import (DEFAULT_STALL_SECONDS, DEFAULT_WALL_SECONDS,
                                             MARCHING_SETTING, SETTING, STALL_SETTING, WALL_SETTING)
from validation.V13.common import (KANDA, LOCK, REPO, V4, PinViolation, checked, csv_rows, digest, need, now,
                                  passed, publish_text, rank, read, read_result, rel, require_runtime,
                                  scored, signature, table, write)

ROOT = Path(__file__).resolve().parent
V13 = ROOT.parent / "V13"
PLAN = ROOT / "trial_plan.json"
SEAL = ROOT / "pins.json"
STATE = ROOT / "campaign_state.json"
RESULTS = ROOT / "results"
STOP = ROOT / "stop.json"
SCRATCH = REPO.parent / "scratch" / "peer-v14"
CARRIED = ROOT / "carried_passes.csv"
INVENTORY = ROOT / "unlock_inventory.csv"
OPEN = ROOT / "open_specimens.csv"
CAP, WORKERS, LIMIT = 75, 2, .15
WATCHDOG = {MARCHING_SETTING: True, STALL_SETTING: DEFAULT_STALL_SECONDS}


def watchdog_model(model):
    for case in model["load_cases"]:
        case["opensees"].update(WATCHDOG)


def open_plan(*, verify_files=False):
    seal = read(SEAL)
    sha = seal[PLAN.name]
    checked(PLAN, sha)
    plan = read(PLAN)
    need(plan["schema"] == 1 and plan["campaign"] == "V14"
         and plan["runtime_sha256"] == digest(LOCK) and plan["attempts_per_specimen"] == CAP
         and plan["concurrent_workers"] == WORKERS and plan["acceptance_strict_lt"] == LIMIT,
         "Wrong V14 plan or PEER runtime")
    if verify_files:
        require_runtime()
        for file, expected in plan["hashes"].items():
            checked(REPO / file, expected)
    return plan, sha


@lru_cache(maxsize=1)
def execution_plan():
    return open_plan(verify_files=True)
