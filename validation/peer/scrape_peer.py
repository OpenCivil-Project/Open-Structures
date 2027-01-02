"""Add-only PEER metadata/resource scraper. Never requests XML endpoints."""
import argparse
import csv
import hashlib
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
SEARCH = "https://nisee.berkeley.edu/spd/servlet/search"


def fetch(url):
    if "format=xml" in url:
        raise ValueError("XML is forbidden")
    request = urllib.request.Request(url, headers={"User-Agent": "OpenCivil-PEER-validation/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            data = response.read()
            length = response.headers.get("Content-Length")
            if length is not None and int(length) != len(data):
                raise ValueError("Incomplete HTTP response")
            return data, response.url, response.headers.get_content_charset() or "utf-8"
    except Exception as exc:
        raise RuntimeError(f"WEBSITE UNREACHABLE: {url}: {type(exc).__name__}: {exc}") from exc


def unescape(value):
    entities = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": " ", "ndash": "–", "mdash": "—", "micro": "µ", "deg": "°"}
    def replace(match):
        key = match.group(1)
        if key.startswith("#x") or key.startswith("#X"):
            return chr(int(key[2:], 16))
        if key.startswith("#"):
            return chr(int(key[1:]))
        return entities.get(key, match.group(0))
    return re.sub(r"&(#x[0-9a-fA-F]+|#[0-9]+|[A-Za-z]+);", replace, value)


def clean_html(value):
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    value = re.sub(r"<[^>]*>", "", value)
    return "\n".join(re.sub(r"[ \t\r\f\v]+", " ", unescape(line)).strip() for line in value.split("\n")).strip()


def links(html, base):
    pattern = r'<a\b[^>]*\bhref\s*=\s*([\"\'])(.*?)\1[^>]*>(.*?)</a\s*>'
    return [(urljoin(base, unescape(match.group(2))), clean_html(match.group(3))) for match in re.finditer(pattern, html, re.I | re.S)]


def discover():
    data, url, encoding = fetch(SEARCH)
    entries = []
    for href, label in links(data.decode(encoding), url):
        query = parse_qs(urlparse(href).query)
        if query.get("format") == ["html"] and "id" in query:
            folder = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", label).rstrip(" .")
            entries.append({"id": int(query["id"][0]), "name": label, "folder": folder, "url": href})
    if not entries or len({entry["id"] for entry in entries}) != len(entries):
        raise ValueError("Missing/duplicate search entries")
    if len({entry["folder"].casefold() for entry in entries}) != len(entries):
        raise ValueError("Windows folder naming collision")
    manifest = ROOT / "specimens_manifest.csv"
    if manifest.exists():
        with manifest.open(encoding="utf-8", newline="") as stream:
            old = list(csv.DictReader(stream))
        if [(str(e["id"]), e["name"], e["folder"], e["url"]) for e in entries] != [(e["id"], e["name"], e["folder"], e["url"]) for e in old]:
            raise ValueError("Search results changed; existing manifest preserved")
    else:
        with manifest.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["id", "name", "folder", "url"])
            writer.writeheader()
            writer.writerows(entries)
    print(f"SEARCH {len(entries)} specimens; first={entries[0]['name']}; last={entries[-1]['name']}", flush=True)
    print("TYPES", {kind: sum(e["name"].endswith(f"({kind})") for e in entries) for kind in ("Rectangular", "Circular", "Spiral")}, flush=True)
    return entries


def metadata(html, base):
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
            rows.append("\t".join(clean_html(cell) for cell in cells))
    text = "\n".join(rows) + "\n"
    if not all(label in text for label in ("Name:", "Geometry", "Loading", "Resources:", "Version:")):
        raise ValueError("Metadata incomplete")
    resources = [(url, label) for url, label in links(table, base) if "force" in label.lower() and "displacement" in label.lower() and ("(data)" in label.lower() or urlparse(url).path.lower().endswith(".txt"))]
    if len(resources) != 1:
        print("SPECIMEN LINKS", links(table, base), flush=True)
        raise ValueError("Could not uniquely find Resources force-displacement link")
    return text + "Source specimen URL:\t" + base + "\nResources URL:\t" + resources[0][0] + "\n", resources[0][0]


def validate_force(data, encoding):
    text = data.decode(encoding)
    if "<html" in text.lower() or "<!doctype" in text.lower():
        raise ValueError("Resource returned HTML instead of force-displacement data")
    rows = []
    declared = None
    numeric = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
    for line in text.splitlines():
        fields = line.strip().split()
        if len(fields) == 1 and fields[0].isdigit() and not rows and declared is None:
            declared = int(fields[0])
        elif len(fields) == 2 and all(numeric.fullmatch(f) for f in fields):
            rows.append(tuple(map(float, fields)))
    if not rows:
        raise ValueError("Resource has no numeric force-displacement rows")
    # Never trim source data to match a potentially inaccurate source header.
    return len(rows), declared, hashlib.sha256(data).hexdigest(), rows[0], rows[-1]


def scrape(entry):
    data, page_url, encoding = fetch(entry["url"])
    readable, resource_url = metadata(data.decode(encoding), page_url)
    force, final_resource_url, force_encoding = fetch(resource_url)
    count, declared, sha, first, last = validate_force(force, force_encoding)
    folder = ROOT / entry["folder"]
    folder.mkdir(exist_ok=True)
    metadata_path = folder / "metadata.txt"
    if not metadata_path.exists():
        with metadata_path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(readable)
    force_path = folder / "force_displacement.txt"
    if force_path.exists():
        if hashlib.sha256(force_path.read_bytes()).hexdigest() != sha:
            raise ValueError(f"Existing resource differs; preserved: {force_path}")
    else:
        with force_path.open("xb") as stream:
            stream.write(force)
    result = {"id": entry["id"], "folder": entry["folder"], "status": "scraped", "metadata_bytes_http": len(data), "force_bytes_http": len(force), "numeric_rows": count, "declared_rows": declared, "header_matches": count == declared, "sha256": sha, "resource_url": resource_url, "final_resource_url": final_resource_url, "first": first, "last": last}
    print(f"SCRAPED id={entry['id']} rows={count} declared={declared} bytes={len(force)} folder={entry['folder']}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--ids", nargs="*", type=int)
    parser.add_argument("--start", type=int)
    parser.add_argument("--end", type=int)
    parser.add_argument("--log", default="scrape_sample_log.jsonl")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    entries = discover() if args.discover or not (ROOT / "specimens_manifest.csv").exists() else []
    if not entries:
        with (ROOT / "specimens_manifest.csv").open(encoding="utf-8", newline="") as stream:
            entries = list(csv.DictReader(stream))
        for entry in entries:
            entry["id"] = int(entry["id"])
    if args.discover and args.ids is None and args.start is None:
        print("FIRST SPIRAL", next(e for e in entries if e["name"].endswith("(Spiral)")))
        return
    selected = [entry for entry in entries if (args.ids is None or entry["id"] in args.ids) and (args.start is None or entry["id"] >= args.start) and (args.end is None or entry["id"] <= args.end)]
    log = ROOT / args.log
    if log.parent != ROOT:
        raise ValueError("Log must be a filename under validation/peer")
    with log.open("x", encoding="utf-8", newline="\n") as stream:
        for entry in selected:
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
