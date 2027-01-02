"""Add-only PEER continuation: preserve pages whose source has no Resources link."""
import sys
sys.dont_write_bytecode = True
import argparse
import csv
import hashlib
import json
import re
import time
from urllib.parse import urlparse

import scrape_peer as base


def extract_metadata(html, page_url):
    start = re.search(r"<table\b[^>]*>\s*<tr>\s*<td[^>]*>\s*<strong>Specimen Information", html, re.I | re.S)
    if not start:
        raise ValueError("Specimen Information table missing")
    end = re.search(r"</table\s*>", html[start.start():], re.I)
    if not end:
        raise ValueError("Metadata table truncated")
    table = html[start.start():start.start() + end.end()]
    rows = []
    for row in re.split(r"<tr\b[^>]*>", table, flags=re.I)[1:]:
        cells = re.findall(r"<td\b[^>]*>(.*?)(?:</td\s*>|(?=<tr\b)|$)", row, re.I | re.S)
        if cells:
            rows.append("\t".join(base.clean_html(cell) for cell in cells))
    text = "\n".join(rows) + "\n"
    if not all(label in text for label in ("Name:", "Geometry", "Loading", "Version:")):
        raise ValueError("Metadata incomplete")
    page_links = base.links(table, page_url)
    resources = [(url, label) for url, label in page_links if "force" in label.lower() and "displacement" in label.lower() and ("(data)" in label.lower() or urlparse(url).path.lower().endswith(".txt"))]
    if len(resources) > 1 or (not resources and "Resources:" in text):
        print("SPECIMEN LINKS", page_links, flush=True)
        raise ValueError("Resources present but force-displacement link not uniquely identified")
    if resources:
        return text + "Source specimen URL:\t" + page_url + "\nResources URL:\t" + resources[0][0] + "\n", resources[0][0], None
    comment = next((row for row in rows if row.startswith("Comments:")), "Comments: (no comment text in source)")
    print("SOURCE MISSING RESOURCES LINKS", page_links, flush=True)
    return text + "Source specimen URL:\t" + page_url + "\n", None, comment


def scrape(entry):
    data, page_url, encoding = base.fetch(entry["url"])
    readable, resource_url, comment = extract_metadata(data.decode(encoding), page_url)
    folder = base.ROOT / entry["folder"]
    if resource_url is None:
        force = ("UNAVAILABLE: The PEER specimen page provides no Resources force-displacement link.\n"
                 "No numerical force-displacement data was supplied or manufactured.\n"
                 f"Source specimen URL:\t{page_url}\n{comment}\n").encode("utf-8")
        result = {"id": entry["id"], "folder": entry["folder"], "status": "unavailable", "reason": "Source page has no Resources row or force-displacement link", "source_comment": comment, "source_url": page_url, "metadata_bytes_http": len(data), "numeric_rows": 0, "sha256": hashlib.sha256(force).hexdigest()}
    else:
        force, final_url, force_encoding = base.fetch(resource_url)
        count, declared, sha, first, last = base.validate_force(force, force_encoding)
        result = {"id": entry["id"], "folder": entry["folder"], "status": "scraped", "metadata_bytes_http": len(data), "force_bytes_http": len(force), "numeric_rows": count, "declared_rows": declared, "header_matches": count == declared, "sha256": sha, "resource_url": resource_url, "final_resource_url": final_url, "first": first, "last": last}
    folder.mkdir(exist_ok=True)
    metadata_path = folder / "metadata.txt"
    if not metadata_path.exists():
        with metadata_path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(readable)
    force_path = folder / "force_displacement.txt"
    if force_path.exists():
        if hashlib.sha256(force_path.read_bytes()).hexdigest() != result["sha256"]:
            raise ValueError(f"Existing resource differs; preserved: {force_path}")
    else:
        with force_path.open("xb") as stream:
            stream.write(force)
    print(f"{result['status'].upper()} id={entry['id']} rows={result['numeric_rows']} folder={entry['folder']}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--end", type=int, required=True)
    parser.add_argument("--log", required=True)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    with (base.ROOT / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
        entries = list(csv.DictReader(stream))
    log = base.ROOT / args.log
    if log.parent != base.ROOT:
        raise ValueError("Log must be a filename under validation/peer")
    with log.open("x", encoding="utf-8", newline="\n") as stream:
        for entry in entries:
            entry["id"] = int(entry["id"])
            if not args.start <= entry["id"] <= args.end:
                continue
            try:
                result = scrape(entry)
            except Exception as exc:
                result = {"id": entry["id"], "folder": entry["folder"], "status": "failed", "reason": str(exc)}
                stream.write(json.dumps(result, ensure_ascii=False) + "\n")
                stream.flush()
                print("STOP", result, flush=True)
                raise SystemExit(2)
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
            stream.flush()
            time.sleep(0.1)


if __name__ == "__main__":
    main()
