"""Read-only guard for three audited PEER loading-detail conditions.

This is an exact specimen/comment guard for the presently audited dataset, not
a general assertion that OpenCivil lacks staged loads, springs or links.
Prepared models remain provisional; metadata/source files are never rewritten.
"""
from __future__ import annotations
import csv
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
KNOWN_COMMENTS = {
    278: "Flexible base, axial load lowered after m=1.5",
    296: "Axial load reduced after failure",
    297: "Axial load reduced after failure",
}


def loading_detail_reason(folder: str | Path) -> str | None:
    """Return a precise full-test mapping limit only for an exact known condition."""
    folder = Path(folder).resolve()
    if folder.parent != PEER:
        raise ValueError("Specimen folder must be directly under validation/peer")
    with (PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
        specimen_id = next(
            (int(row["id"]) for row in csv.DictReader(stream)
             if row["folder"] == folder.name), None
        )
    expected = KNOWN_COMMENTS.get(specimen_id)
    if expected is None:
        return None
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    match = re.search(r"^Comments:[ \t]*([^\r\n]*)", text, re.MULTILINE)
    comment = match.group(1).strip() if match else ""
    if comment.casefold() != expected.casefold():
        return None
    detail = (
        "the changed axial-load values, displacement/row stage boundary or yield "
        "displacement defining m=1.5, and flexible-base compliance"
        if specimen_id == 278 else
        "the changed axial-load values and displacement/row stage boundary"
    )
    return (
        f"Source loading detail unresolved (ID {specimen_id}): metadata says "
        f"'{comment}', but {detail} are not specified in the audited metadata "
        "or two-column Resources displacement/force data. The full test cannot "
        "be assigned constant P without the actual schedule/stage mapping. "
        "No claim is made that the changed-load stage is included in or excluded "
        "from that curve, or that the required mechanics are missing from OpenCivil."
    )
