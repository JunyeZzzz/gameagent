"""Check links and command parity for the repository onboarding documents."""
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit


PROJECT = Path(__file__).resolve().parents[1]
READMES = ("README.md", "README.zh-CN.md")
ONBOARDING_DOCS = (*READMES, "CONTRIBUTING.md", "SECURITY.md", "docs/experiments.md")
SHELL_BLOCK = re.compile(r"^```sh\n(.*?)^```$", re.MULTILINE | re.DOTALL)
INLINE_LINK = re.compile(r"\[[^\]\n]+\]\(([^\s)]+)\)")
HEADING = re.compile(r"^#{1,6} (.+)$", re.MULTILINE)


class RepositoryDocsTest(unittest.TestCase):
    def test_readme_shell_examples_match(self):
        english, chinese = [
            SHELL_BLOCK.findall((PROJECT / name).read_text(encoding="utf-8"))
            for name in READMES
        ]
        self.assertTrue(english, "README.md has no shell examples")
        self.assertEqual(english, chinese)

    def test_onboarding_links_resolve(self):
        for name in ONBOARDING_DOCS:
            source = PROJECT / name
            for link in INLINE_LINK.findall(source.read_text(encoding="utf-8")):
                parts = urlsplit(link)
                if parts.scheme or parts.netloc:
                    continue
                target = (source.parent / unquote(parts.path)).resolve() if parts.path else source
                with self.subTest(document=name, link=link):
                    self.assertTrue(target.is_relative_to(PROJECT) and target.exists())
                    if parts.fragment and target.suffix == ".md":
                        headings = HEADING.findall(target.read_text(encoding="utf-8"))
                        anchors = {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
                                   for heading in headings}
                        self.assertIn(unquote(parts.fragment), anchors)
