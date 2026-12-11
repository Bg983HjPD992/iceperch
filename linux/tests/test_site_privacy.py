"""The website's privacy page (docs/privacy/index.html) must say exactly what PRIVACY.md says.

PRIVACY.md is the one source. This compares the words only: Markdown markup, HTML tags, links and
whitespace are ignored, so either file can be reformatted freely.
"""
import html
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def words(text):
    return re.sub(r"\s+", " ", text).strip()


def markdown_text(md):
    md = re.sub(r"<!--.*?-->", "", md, flags=re.S)           # notes for maintainers
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)          # [text](url) -> text
    md = re.sub(r"^\s{0,3}(#+|[-*]|\d+\.)\s+", "", md, flags=re.M)
    md = md.replace("**", "").replace("`", "")
    return words(md)


class _MainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "main" or self.depth:
            self.depth += tag not in ("br", "img", "hr")
        if tag in ("p", "li", "h1", "h2", "h3", "ul", "br") and self.depth:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.depth:
            if tag in ("p", "li", "h1", "h2", "h3", "ul"):
                self.parts.append(" ")
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)


def html_text(doc):
    parser = _MainText()
    parser.feed(doc)
    return words(html.unescape("".join(parser.parts)))


class SitePrivacyMatches(unittest.TestCase):
    def test_site_privacy_page_matches_privacy_md(self):
        md = markdown_text((ROOT / "PRIVACY.md").read_text(encoding="utf-8"))
        page = html_text((ROOT / "docs/privacy/index.html").read_text(encoding="utf-8"))
        self.assertEqual(page, md, "docs/privacy/index.html differs from PRIVACY.md: copy the change across")


if __name__ == "__main__":
    unittest.main()
