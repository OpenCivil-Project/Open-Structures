"""Release-note content and escaping checks without a Qt application."""

from html.parser import HTMLParser
import unittest

from app.release_notes import NOTICES, RELEASE_NOTES
from app.ui.release_notes_html import build_release_notes_html


COLORS = {
    "text_primary": "#1A1A1A",
    "text_secondary": "#555555",
    "bg_table_alt": "#F7F7F7",
    "border": "#D0D0D0",
}


class VisibleText(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.parts = []
        self.feed(document)

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")

    def content(self):
        return "".join(self.parts)


class ReleaseNotesHtmlTests(unittest.TestCase):
    def test_preserves_all_real_notices_and_release_items(self):
        content = VisibleText(build_release_notes_html(NOTICES, RELEASE_NOTES, COLORS)).content()
        for title, detail in NOTICES:
            with self.subTest(notice=title):
                self.assertIn("NOTICE: " + title, content)
                self.assertIn(detail, content)
        for release in RELEASE_NOTES:
            with self.subTest(version=release["version"]):
                self.assertIn(release["version"], content)
                self.assertIn(release["date"], content)
                for _, detail in release["items"]:
                    self.assertIn(detail, content)

    def test_preserves_tags_and_version_prefix_without_duplication(self):
        releases = [{
            "version": "v0.8.20", "date": "November 5, 2026",
            "items": [("new", "A"), ("fix", "B"), ("impr", "C"), ("validated", "D")],
        }]
        document = build_release_notes_html([], releases, COLORS)
        content = VisibleText(document).content()
        for label in ("[+] NEW", "[~] FIX", "[•] IMPR", "[•] VALIDATED"):
            self.assertIn(label, content)
        self.assertIn("v0.8.20", content)
        self.assertNotIn("vv0.8.20", content)

    def test_plain_content_cannot_inject_markup(self):
        notices = [('Title <b> & "quoted"', "First <script>line</script>\nSecond & line")]
        releases = [{
            "version": "0.8.20", "date": "<date>",
            "items": [("<tag>", '<img src="fake"> & detail')],
        }]
        document = build_release_notes_html(notices, releases, COLORS)
        self.assertNotIn("<script>", document)
        self.assertNotIn('<img src="fake">', document)
        self.assertIn("&lt;script&gt;", document)
        self.assertIn("&lt;TAG&gt;", document)
        content = VisibleText(document).content()
        self.assertIn(notices[0][0], content)
        self.assertIn(notices[0][1], content)
        self.assertIn(releases[0]["date"], content)
        self.assertIn(releases[0]["items"][0][1], content)
        self.assertIn("v0.8.20", content)

    def test_applies_notice_background_and_release_separators(self):
        releases = [
            {"version": "0.8.20", "date": "Today", "items": []},
            {"version": "0.8.10", "date": "Earlier", "items": []},
        ]
        document = build_release_notes_html([("Notice", "Detail")], releases, COLORS)
        self.assertIn('bgcolor="#F7F7F7"', document)
        self.assertIn('color="#D0D0D0"', document)
        self.assertEqual(document.count("<hr "), 1)

    def test_empty_inputs_render_without_placeholder_content(self):
        document = build_release_notes_html([], [], COLORS)
        self.assertEqual(VisibleText(document).content(), "")


if __name__ == "__main__":
    unittest.main()
