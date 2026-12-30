"""Keep the checkout's setup instructions and cross-references usable offline."""

import re
from urllib.parse import unquote, urlsplit

from serve.game import ROOT


def test_local_documentation_links():
    documents = list(ROOT.glob("*.md"))
    for directory in ("docs", "sdk", "examples", "tools/windows"):
        documents.extend((ROOT / directory).rglob("*.md"))
    for document in documents:
        for link in re.findall(r"\]\(([^ )]+)\)", document.read_text()):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            target = (document.parent / unquote(url.path)).resolve() if url.path else document
            source = f"{document.relative_to(ROOT)} links to {link}"
            assert target.is_relative_to(ROOT) and target.is_file(), source
            if url.fragment and target.suffix == ".md":
                headings = re.findall(r"^#+ +(.+)$", target.read_text(), re.MULTILINE)
                anchors = {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in headings}
                assert unquote(url.fragment) in anchors, source
