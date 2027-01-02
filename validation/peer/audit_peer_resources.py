"""Inspect all PEER raw resources and refetch short sources once, without overwrites."""
import sys
sys.dont_write_bytecode = True
import argparse
import collections
import csv
import hashlib
import json
import math
import re

import scrape_peer as base

NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def cells(line):
    return [part.strip() for part in line.split("\t")] if "\t" in line else line.split()


def inspect(data):
    text = data.decode("utf-8")
    lines = text.splitlines()
    if len(lines) < 2:
        raise ValueError("Source has fewer than two header lines")
    header_fields = cells(lines[1])
    declared = None
    header_kind = "non_count_header"
    if header_fields and NUMBER.fullmatch(header_fields[0]):
        number = float(header_fields[0])
        if math.isfinite(number) and number >= 0 and number.is_integer():
            declared = int(number)
            header_kind = "count_header" if not any(header_fields[1:]) else "count_header_with_extra_fields"
    columns = collections.Counter()
    numeric_columns = collections.Counter()
    count = 0
    leading_blank = 0
    other_nonempty = 0
    first = last = None
    for line in lines[2:]:
        fields = cells(line)
        columns[len(fields)] += 1
        numeric_columns[sum(bool(NUMBER.fullmatch(field)) for field in fields)] += 1
        if len(fields) >= 2 and all(NUMBER.fullmatch(field) for field in fields[:2]):
            pair = [float(field) for field in fields[:2]]
            if not all(math.isfinite(value) for value in pair):
                raise ValueError("Nonfinite source pair")
            count += 1
            first = first or pair
            last = pair
        elif len(fields) >= 2 and not fields[0] and not fields[1]:
            leading_blank += 1
        elif line.strip():
            other_nonempty += 1
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "title_header": lines[0], "second_header": lines[1], "header_kind": header_kind, "declared_rows": declared, "numeric_rows": count, "source_data_lines": len(lines) - 2, "source_column_counts": dict(columns), "source_numeric_column_counts": dict(numeric_columns), "leading_blank_first_two_rows": leading_blank, "other_nonempty_rows": other_nonempty, "first_pair": first, "last_pair": last, "header_matches": count == declared if declared is not None else None, "source_short": declared is not None and count < declared}


def get_resource_urls():
    result = {}
    for log in base.ROOT.glob("scrape*.jsonl"):
        for line in log.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("resource_url"):
                result[int(row["id"])] = row["resource_url"]
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", default="source_header_audit_all_416.json")
    parser.add_argument("--refetch-short", action="store_true")
    parser.add_argument("--refetch-log", default="refetch_log.csv")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    report_path = base.ROOT / args.report
    refetch_log = base.ROOT / args.refetch_log
    if report_path.parent != base.ROOT or refetch_log.parent != base.ROOT:
        raise ValueError("Report and log must be filenames under validation/peer")
    if report_path.exists() or (args.refetch_short and refetch_log.exists()):
        raise FileExistsError("Choose new report/log names; existing files preserved")
    with (base.ROOT / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
        entries = list(csv.DictReader(stream))
    resource_urls = get_resource_urls()
    rows = []
    for entry in entries:
        folder = base.ROOT / entry["folder"]
        raw = (folder / "force_displacement.txt").read_bytes()
        row = {"id": int(entry["id"]), "folder": entry["folder"], "metadata_present": (folder / "metadata.txt").is_file(), "resource_url": resource_urls.get(int(entry["id"]))}
        if raw.startswith(b"UNAVAILABLE:"):
            row.update(status="unavailable", reason=raw.decode("utf-8"), sha256=hashlib.sha256(raw).hexdigest(), numeric_rows=0)
        else:
            row.update(inspect(raw))
            row["status"] = "source_incomplete" if row["source_short"] else "numeric_source"
        rows.append(row)
    report = {"specimens": len(entries), "status_counts": dict(collections.Counter(row["status"] for row in rows)), "short_ids": [row["id"] for row in rows if row.get("source_short")], "resources": rows}
    with report_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print("AUDIT", {key: value for key, value in report.items() if key != "resources"}, flush=True)
    print("ID376", next(row for row in rows if row["id"] == 376), flush=True)
    if not args.refetch_short:
        return
    fieldnames = ["id", "folder", "resource_url", "status", "original_rows", "original_declared_rows", "refetch_rows", "refetch_declared_rows", "original_sha256", "refetch_sha256", "same_bytes", "reason"]
    with refetch_log.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        stream.flush()
        for row in rows:
            if not row.get("source_short"):
                continue
            path = base.ROOT / row["folder"] / "force_displacement_refetch.txt"
            if path.exists():
                raise FileExistsError(f"Refetch already exists; preserved: {path}")
            if not row["resource_url"]:
                raise ValueError(f"Resource URL absent for id={row['id']}")
            record = {"id": row["id"], "folder": row["folder"], "resource_url": row["resource_url"], "original_rows": row["numeric_rows"], "original_declared_rows": row["declared_rows"], "original_sha256": row["sha256"]}
            try:
                data, final_url, encoding = base.fetch(row["resource_url"])
                with path.open("xb") as target:
                    target.write(data)
                refetch = inspect(data)
                record.update(status="source_incomplete" if refetch["source_short"] else "refetched", refetch_rows=refetch["numeric_rows"], refetch_declared_rows=refetch["declared_rows"], refetch_sha256=refetch["sha256"], same_bytes=refetch["sha256"] == row["sha256"], reason="Server still supplies fewer numeric pairs than its source header" if refetch["source_short"] else "")
            except Exception as exc:
                record.update(status="failed", reason=str(exc))
                writer.writerow(record)
                stream.flush()
                print("REFETCH STOP", record, flush=True)
                raise SystemExit(2)
            writer.writerow(record)
            stream.flush()
            print("REFETCH", record, flush=True)


if __name__ == "__main__":
    main()
