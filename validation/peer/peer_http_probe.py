"""Fetch the public PEER site without a browser or optional dependencies."""
import re
import sys
import urllib.request
from urllib.parse import urljoin

sys.stdout.reconfigure(encoding="utf-8")
url = sys.argv[1] if len(sys.argv) > 1 else "https://nisee.berkeley.edu/spd/servlet/search"
try:
    request = urllib.request.Request(url, headers={"User-Agent": "OpenCivil-PEER-validation/1.0"})
    with urllib.request.urlopen(request, timeout=45) as response:
        raw = response.read()
        html = raw.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
        print("URL:", response.url, "STATUS:", response.status, "BYTES:", len(raw))
except Exception as exc:
    print("WEBSITE UNREACHABLE:", type(exc).__name__, str(exc))
    raise SystemExit(2)
print("PAGE HTML:")
print(html)
print("LINKS:")
for match in re.finditer(r'<a\b[^>]*\bhref\s*=\s*([\"\'])(.*?)\1[^>]*>(.*?)</a\s*>', html, re.I | re.S):
    label = re.sub(r"<[^>]*>", " ", match.group(3))
    print(re.sub(r"\s+", " ", label).strip(), "=>", urljoin(url, match.group(2)))
