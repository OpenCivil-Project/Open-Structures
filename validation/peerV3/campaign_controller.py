"""PEER inventory and command line for frozen, unfitted validation generations."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
CAMPAIGN = Path(__file__).resolve().parent
REPOSITORY = CAMPAIGN.parents[1]
SOURCE = REPOSITORY / "validation" / "peer"
STATE_PATH = CAMPAIGN / "campaign_state.json"
SUMMARY_PATH = CAMPAIGN / "campaign_summary.csv"
BRANCH_SUMMARY_PATH = CAMPAIGN / "campaign_confinement_summary.csv"
sys.path.insert(0, str(REPOSITORY))
from validation.peerV3.atomic_io import atomic_replace
from validation.peerV3.runtime import require_runtime


def now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    atomic_replace(temporary, path)


def inventory():
    """Read failure labels and hash both original source files directly."""
    manifest_path = SOURCE / "specimens_manifest.csv"
    with manifest_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows)!=416 or len({int(r["id"]) for r in rows}) != len(rows):
        raise ValueError("Specimen manifest contains duplicate IDs")
    selected = []
    for row in rows:
        sid = int(row["id"])
        folder = (SOURCE / row["folder"]).resolve()
        if not folder.is_relative_to(SOURCE.resolve()):
            raise ValueError("Specimen manifest path escapes source workspace")
        metadata = folder / "metadata.txt"
        text = metadata.read_text(encoding="utf-8-sig")
        failure = re.search(r"(?im)^Failure Type:\s*([^\r\n]*)", text)
        if failure is None:
            raise ValueError(f"Source specimen {sid} has no failure label")
        label = failure.group(1).strip()
        if label == "Flexure":
            selected.append({"specimen_id": sid, "name": row["name"], "source_folder": str(folder),
                             "metadata_sha256": sha256(metadata), "history_sha256": sha256(folder / "force_displacement.txt"), "failure_type": label})
    selected.sort(key=lambda r: r["specimen_id"])
    if len(selected) != 298:
        raise ValueError(f"Expected the reconciled 298 source-labelled Flexure specimens; found {len(selected)}")
    return selected, {"manifest_sha256": sha256(manifest_path)}



if __name__=="__main__":
    from validation.peerV3.validation_generation import main
    main()
