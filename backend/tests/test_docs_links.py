"""
The Markdown documentation: links and anchors that exist, and pages short enough to read.

The old single-file guides (docs/RULES_GUIDE.md and so on) stay as indexes of their old headings,
because released apps, the Home Assistant integration and logshed.dev link to them.
"""

import re
from collections import Counter
from functools import cache
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"
MAX_PAGE_BYTES = 20 * 1024

PAGES = sorted(DOCS.rglob("*.md"))
CHECKED = [REPO_ROOT / "README.md", REPO_ROOT / "AGENTS.md", REPO_ROOT / "CHANGELOG.md", *PAGES]

# Anchors of the old single-file guides that something outside this repository links to or names
OLD_ANCHORS = {
    "docs/CONFIGURATION.md": [
        "docker-log-tailing",
        "hybrid-only-key-exchange",
        "backing-up-data",
        "recovery-mode",
        "logs-from-before-140",
        "going-back-to-an-older-version",
        "moving-the-configuration-to-another-server",
    ],
    "docs/RULES_GUIDE.md": [
        "alert-rules",
        "drop-rules",
        "ingestion-drop-rules",
        "severity-rules",
        "maintenance-windows",
        "daily-digest",
    ],
    "docs/SENDING_LOGS.md": [
        "udp-or-tcp-syslog",
        "syslog-over-tls",
        "certificate-expiry-and-the-health-panel",
        "certificate-files-in-the-container",
        "reading-the-navbar-health-figures",
        "opnsense",
        "pfsense",
        "proxmox-ve",
        "synology-dsm",
        "unifi-network",
        "http-ingest-api",
    ],
    "docs/MCP_GUIDE.md": ["security--access-guardrails"],
    "CHANGELOG.md": ["upgrade-notes", "140---2026-11-30"],
}


def _slug(heading: str) -> str:
    """The anchor GitHub gives a heading, before it numbers repeats."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").replace("*", "")
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _prose(text: str) -> list[str]:
    """The lines outside code fences."""
    lines, fenced = [], False
    for line in text.splitlines():
        if re.match(r"[\s>]*(```|~~~)", line):
            fenced = not fenced
        elif not fenced:
            lines.append(line)
    return lines


@cache
def _anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    seen: Counter[str] = Counter()
    for line in _prose(path.read_text(encoding="utf-8")):
        anchors.update(re.findall(r'<a id="([^"]+)"', line))
        if heading := re.match(r"#{1,6} (.+)", line):
            slug = _slug(heading[1])
            anchors.add(f"{slug}-{seen[slug]}" if seen[slug] else slug)
            seen[slug] += 1
    return anchors


def _problem(target: Path, anchor: str) -> str | None:
    if not target.exists():
        return "no such file"
    if anchor and target.suffix == ".md" and anchor not in _anchors(target):
        return "no such heading"
    return None


def _broken_links(path: Path) -> list[str]:
    broken = []
    for line in _prose(path.read_text(encoding="utf-8")):
        # Inline code can hold text that only looks like a link
        for url in re.findall(r"\]\(([^)\s]+)\)", re.sub(r"`[^`]*\]\([^`]*`", "", line)):
            if re.match(r"[a-z][a-z0-9+.-]*:", url):
                continue
            file, _, anchor = url.partition("#")
            if problem := _problem((path.parent / file).resolve() if file else path, anchor):
                broken.append(f"{path.relative_to(REPO_ROOT)}: {url} ({problem})")
    return broken


def test_the_link_check_sees_links_and_headings(tmp_path, monkeypatch):
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    page = tmp_path / "page.md"
    page.write_text(
        "# A `code` & heading\n## Same\n## Same\n```\n[skipped](gone.md)\n```\n"
        "[ok](#a-code--heading) [ok](#same-1) [ok](page.md#same) [ok](https://example.com/x.md)\n"
        "[bad](#same-2) [bad](gone.md)\n",
        encoding="utf-8",
    )
    assert _broken_links(page) == ["page.md: #same-2 (no such heading)", "page.md: gone.md (no such file)"]


def test_links_in_the_docs_exist():
    assert len(PAGES) > 50, "docs/ holds fewer pages than expected"
    broken = [link for path in CHECKED for link in _broken_links(path)]
    assert not broken, "broken links:\n" + "\n".join(broken)


def test_links_from_the_app_to_the_docs_exist():
    """The app links to the files on GitHub's main branch, which this tree becomes at the release."""
    sources = [*(REPO_ROOT / "frontend" / "src").rglob("*.ts*"), *(REPO_ROOT / "backend" / "app").rglob("*.py")]
    links = {
        (path.relative_to(REPO_ROOT), file, anchor)
        for path in sources
        for file, anchor in re.findall(
            r"github\.com/logshed/logshed/blob/main/([\w./-]+\.md)(?:#([\w-]+))?", path.read_text(encoding="utf-8")
        )
    }
    assert links, "the app links to no documentation page: has the address changed?"
    broken = [f"{path}: {file}#{anchor}" for path, file, anchor in links if _problem(REPO_ROOT / file, anchor)]
    assert not broken, f"links in the app to missing pages or headings: {sorted(broken)}"


@pytest.mark.parametrize("file", OLD_ANCHORS)
def test_old_addresses_still_lead_somewhere(file):
    missing = set(OLD_ANCHORS[file]) - _anchors(REPO_ROOT / file)
    assert not missing, f"{file} lost headings that older links point at: {sorted(missing)}"


def test_placeholders_are_not_read_as_html():
    """A bare <name> is an HTML tag to GitHub, which hides it, and stops a documentation site from building."""
    hidden = []
    for path in PAGES:
        for line in _prose(path.read_text(encoding="utf-8")):
            text = re.sub(r"(`+)(?!`).*?(?<!`)\1(?!`)", "", line)
            tags = re.findall(r"(?<!\\)</?[A-Za-z][^>]*>", text)
            hidden += [f"{path.relative_to(REPO_ROOT)}: {t}" for t in tags if not re.fullmatch(r"<br>|</?a\b.*>", t)]
    assert not hidden, "write these as code or with a backslash (\\<name>):\n" + "\n".join(hidden)


def test_no_page_is_too_long():
    """One page answers one question; a longer one is split (AGENTS.md)."""
    long = {str(p.relative_to(REPO_ROOT)): p.stat().st_size for p in PAGES if p.stat().st_size > MAX_PAGE_BYTES}
    assert not long, f"pages over {MAX_PAGE_BYTES} bytes, to be split: {long}"
