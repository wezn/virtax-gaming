"""Keep the checkout's setup instructions and cross-references usable offline."""

import re
from urllib.parse import unquote, urlsplit

from serve.game import ROOT
from tools.stage import PIN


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


def test_worker_installation_matches_release_pin():
    assert re.fullmatch("[0-9a-f]{40}", PIN)
    setup = (ROOT / "docs/setup.md").read_text()
    assert f"git checkout --detach {PIN}" in setup
    for guide in ("setup", "architecture", "credits", "guide"):
        doc = (ROOT / f"docs/{guide}.md").read_text()
        assert re.search(rf"github.com/wezn/virtax-arm64/(blob|tree)/{PIN}[/)]", doc), guide
