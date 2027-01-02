"""Add-only continuation retaining extra resource columns and empty source rows."""
import sys
sys.dont_write_bytecode = True
import collections
import hashlib
import re

import scrape_peer as base
import scrape_peer_allow_missing as previous

_numeric = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def inspect_resource(data, encoding):
    text = data.decode(encoding)
    if "<html" in text.lower() or "<!doctype" in text.lower():
        raise ValueError("Resource returned HTML instead of plain-text data")
    lines = text.splitlines()
    if len(lines) < 2:
        raise ValueError("Force-displacement header incomplete")
    header = lines[1].strip().split()
    if len(header) != 1 or not header[0].isdigit():
        raise ValueError("Declared row count missing from second header line")
    declared = int(header[0])
    rows = []
    columns = collections.Counter()
    leading_blank = 0
    other_nonempty = 0
    for line in lines[2:]:
        fields = [field.strip() for field in line.split("\t")] if "\t" in line else line.split()
        columns[len(fields)] += 1
        if len(fields) >= 2 and all(_numeric.fullmatch(field) for field in fields[:2]):
            rows.append(tuple(map(float, fields[:2])))
        elif len(fields) >= 2 and not fields[0] and not fields[1]:
            leading_blank += 1
        elif line.strip():
            other_nonempty += 1
    facts = {"title_header": lines[0], "count_header": lines[1], "source_data_lines": len(lines) - 2, "source_column_counts": dict(columns), "leading_blank_first_two_rows": leading_blank, "other_nonempty_rows": other_nonempty}
    return len(rows), declared, hashlib.sha256(data).hexdigest(), rows[0] if rows else None, rows[-1] if rows else None, facts


def validate_force(data, encoding):
    return inspect_resource(data, encoding)[:5]


_previous_scrape = previous.scrape


def scrape(entry):
    result = _previous_scrape(entry)
    if result["status"] == "scraped":
        data = (base.ROOT / entry["folder"] / "force_displacement.txt").read_bytes()
        count, declared, sha, first, last, facts = inspect_resource(data, "utf-8")
        result.update(facts)
        if count == 0:
            result["status"] = "source_no_data"
            result["reason"] = "Source resource has no numeric values in first two data columns; complete raw response preserved"
    return result


if __name__ == "__main__":
    base.validate_force = validate_force
    previous.scrape = scrape
    previous.main()
