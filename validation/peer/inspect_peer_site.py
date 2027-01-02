"""Read-only inspection of the public PEER database; uses no credentials."""
import sys
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.anchor = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a":
            self.anchor = [attributes.get("href", ""), []]
        if tag in ("br", "p", "tr", "div", "h1", "h2", "h3"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            self.links.append((self.anchor[0], " ".join(self.anchor[1]).strip()))
            self.anchor = None
        if tag in ("p", "tr", "div", "h1", "h2", "h3"):
            self.text.append("\n")

    def handle_data(self, data):
        if data.strip():
            self.text.append(data.strip() + " ")
            if self.anchor is not None:
                self.anchor[1].append(data.strip())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    url = sys.argv[1] if len(sys.argv) > 1 else "https://nisee.berkeley.edu/spd/servlet/search"
    request = urllib.request.Request(url, headers={"User-Agent": "OpenCivil-PEER-validation/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            raw = response.read()
            encoding = response.headers.get_content_charset() or "utf-8"
            html = raw.decode(encoding, errors="replace")
            print("URL:", response.url, "STATUS:", response.status, "BYTES:", len(raw))
    except Exception as exc:
        print("WEBSITE UNREACHABLE:", type(exc).__name__, str(exc))
        raise SystemExit(2)
    page = Page()
    page.feed(html)
    print("PAGE TEXT:")
    print("".join(page.text))
    print("LINKS:")
    for href, label in page.links:
        print(repr(label), "=>", urljoin(url, href))
    if "--html" in sys.argv:
        print("PAGE HTML:")
        print(html)
