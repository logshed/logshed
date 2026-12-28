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
CHECKED = [*(REPO_ROOT / name for name in ("README.md", "AGENTS.md", "CHANGELOG.md", "SECURITY.md")), *PAGES]

# Headings of the old single files, which older links point at: every index keeps all of them
OLD_ANCHORS = {
    "docs/CONFIGURATION.md": [
        "where-should-i-configure-settings",
        "the-three-tier-configuration-hierarchy",
        "example-docker-composeyml",
        "core-settings",
        "syslog-listener",
        "http-ingest-and-rule-patterns",
        "docker-log-tailing",
        "storage-and-retention",
        "ai-provider",
        "model-context-protocol-mcp",
        "security",
        "hybrid-only-key-exchange",
        "single-sign-on-oidc",
        "advanced",
        "settings-configured-strictly-in-the-web-ui",
        "data-persistence-paths",
        "backing-up-data",
        "recovery-mode",
        "logs-from-before-140",
        "going-back-to-an-older-version",
        "moving-the-configuration-to-another-server",
    ],
    "docs/RULES_GUIDE.md": [
        "alert-rules",
        "ingestion-drop-rules",
        "severity-rules",
        "maintenance-windows",
        "daily-digest",
        "drop-rules",
    ],
    "docs/SENDING_LOGS.md": [
        "udp-or-tcp-syslog",
        "syslog-over-tls",
        "certificate-expiry-and-the-health-panel",
        "certificate-files-in-the-container",
        "reading-the-navbar-health-figures",
        "opnsense",
        "proxmox-ve",
        "synology-dsm",
        "unifi-network",
        "pfsense",
        "home-assistant",
        "generic-linux-with-rsyslog",
        "generic-linux-with-syslog-ng",
        "docker-containers-via-dockertailer",
        "http-ingest-api",
    ],
    "docs/MCP_GUIDE.md": [
        "overview--why-use-mcp",
        "conversational-troubleshooting-examples",
        "quick-start-setup-3-steps",
        "client-configuration-guides",
        "available-mcp-tools-reference",
        "built-in-resources--prompts",
        "security--access-guardrails",
    ],
    "docs/SINGLE_SIGN_ON.md": [
        "before-you-start",
        "settings--security",
        "variables",
        "provider-examples",
        "signing-in-and-out",
        "turning-off-the-password-form",
        "the-admin-password-is-still-the-way-back-in",
        "troubleshooting",
    ],
    "docs/spec/ai-engine.md": [
        "1-analysis-modes",
        "2-ai-provider-abstraction",
        "3-prompt-templates--structures",
        "4-reasoning-effort-and-request-settings",
        "5-sensitive-token-redaction-before-dispatch",
        "6-audit-logging",
    ],
    "docs/spec/api.md": [
        "1-route-versioning--mirror-router",
        "2-query-pagination--evaluation-capping",
        "3-endpoint-directory",
    ],
    "docs/spec/architecture.md": [
        "1-system-architecture--process-model",
    ],
    "docs/spec/database.md": [
        "2-database-schema--storage-engine-sqlite--fts5",
    ],
    "docs/spec/frontend.md": [
        "1-overview--architecture",
        "2-navigation-hierarchy",
        "3-core-components--views",
        "4-theme--visual-styling",
        "5-build--asset-distribution",
    ],
    "docs/spec/pipeline.md": [
        "1-syslog-ingestion-syslogserver",
        "2-docker-ingestion-dockertailer",
        "3-keyed-multiline-assembler",
        "4-raw-log-storage",
        "5-bounded-buffer--in-memory-pipeline-queueconsumer",
        "6-internal-application-logs-internalloghandler",
    ],
    "docs/spec/security.md": [
        "1-overview",
        "2-password-hashing--verification",
        "3-first-run-setup-lockout",
        "4-session-security--cookie-handling",
        "5-cross-site-request-forgery-csrf-protection",
        "6-rate-limiting",
        "7-secret-key-generation-key-derivation--outbound-transport-security",
        "8-external-api-tokens--permissions",
        "9-cli-password-recovery",
        "10-response-headers--cross-origin-requests",
        "11-ai-answers-and-log-text",
    ],
    "CHANGELOG.md": ["upgrade-notes", "140---2026-11-30"],
}
INDEXES = [file for file in OLD_ANCHORS if file.startswith("docs/")]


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


def _without_code(line: str) -> str:
    """The line without its code spans, which can hold text that only looks like a link or a tag."""
    return re.sub(r"(`+)(?!`).*?(?<!`)\1(?!`)", "", line)


def _broken_links(path: Path) -> list[str]:
    broken = []
    for line in _prose(path.read_text(encoding="utf-8")):
        for url in re.findall(r"\]\(([^)\s]+)\)", _without_code(line)):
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
        "[bad](#same-2) [bad](gone.md)\n"
        "`code` [bad between code](lost.md) `code` and `[skipped](gone.md)`\n",
        encoding="utf-8",
    )
    assert _broken_links(page) == [
        "page.md: #same-2 (no such heading)",
        "page.md: gone.md (no such file)",
        "page.md: lost.md (no such file)",
    ]


def test_links_in_the_docs_exist():
    assert len(PAGES) > 50, "docs/ holds fewer pages than expected"
    broken = [link for path in CHECKED for link in _broken_links(path)]
    assert not broken, "broken links:\n" + "\n".join(broken)


def _site_file(page: str) -> str:
    """The file behind an address on docs.logshed.dev, which publishes only the pages in its sidebar (pages.ts)."""
    pages = (REPO_ROOT / "docs-site" / ".vitepress" / "pages.ts").read_text(encoding="utf-8")
    renamed = {new: old for old, new in re.findall(r"^  '([^']+\.md)': '([^']+\.md)',$", pages.split("movedPages")[0], re.M)}
    file = f"{page or 'index'}.md"
    published = set(re.findall(r"^ +\['([^']+\.md)', '", pages, re.M)) - set(renamed.values()) | set(renamed)
    return f"docs/{renamed.get(file, file)}" if file in published else f"{page} (not a page on the site)"


def test_an_address_the_site_does_not_have_is_found():
    for page, file in (("", "index.md"), ("api-scopes", "API_SCOPES.md"), ("rules/drop-rules", "rules/drop-rules.md")):
        assert _site_file(page) == f"docs/{file}"
        assert (DOCS / file).exists()
    for page in ("API_SCOPES", "RULES_GUIDE", "spec/api/endpoints-v1", "SPEC", "configuration/docker.md", "gone"):
        assert not (REPO_ROOT / _site_file(page)).exists(), page


def test_links_from_the_app_to_the_docs_exist():
    """The app links to docs.logshed.dev and to files on GitHub, both made from main, which this tree becomes."""
    sources = [
        REPO_ROOT / "unraid-template.xml",
        REPO_ROOT / ".env.example",
        *(REPO_ROOT / "frontend" / "src").rglob("*.ts*"),
        *(REPO_ROOT / "backend" / "app").rglob("*.py"),
    ]
    links = set()
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for file, anchor in re.findall(r"github\.com/logshed/logshed/blob/main/([\w./-]+\.md)(?:#([\w-]+))?", text):
            links.add((path.relative_to(REPO_ROOT), file, anchor))
        for page, anchor in re.findall(r"https://docs\.logshed\.dev/([\w./-]*)(?:#([\w-]+))?", text):
            links.add((path.relative_to(REPO_ROOT), _site_file(page), anchor))
    assert links, "the app links to no documentation page: has the address changed?"
    broken = [f"{path}: {file}#{anchor}" for path, file, anchor in links if _problem(REPO_ROOT / file, anchor)]
    assert not broken, f"links in the app to missing pages or headings: {sorted(broken)}"


@pytest.mark.parametrize("file", OLD_ANCHORS)
def test_old_addresses_still_lead_somewhere(file):
    missing = set(OLD_ANCHORS[file]) - _anchors(REPO_ROOT / file)
    assert not missing, f"{file} lost headings that older links point at: {sorted(missing)}"


@pytest.mark.parametrize("file", INDEXES)
def test_every_heading_in_an_index_links_to_its_new_page(file):
    sections = re.split(r"^#{2,6} ", (REPO_ROOT / file).read_text(encoding="utf-8"), flags=re.M)[1:]
    without = [section.splitlines()[0] for section in sections if "](" not in section.partition("\n")[2]]
    assert not without, f"{file} has headings that do not say where their text is now: {without}"


def test_placeholders_are_not_read_as_html():
    """A bare <name> is an HTML tag to GitHub, which hides it, and stops a documentation site from building."""
    hidden = []
    for path in [REPO_ROOT / "CHANGELOG.md", *PAGES]:
        for line in _prose(path.read_text(encoding="utf-8")):
            tags = re.findall(r"(?<!\\)</?[A-Za-z][^>]*>", _without_code(line))
            hidden += [f"{path.relative_to(REPO_ROOT)}: {t}" for t in tags if not re.fullmatch(r"<br>|</?a\b.*>", t)]
    assert not hidden, "write these as code or with a backslash (\\<name>):\n" + "\n".join(hidden)


def test_no_page_is_too_long():
    """One page answers one question; a longer one is split (AGENTS.md)."""
    long = {str(p.relative_to(REPO_ROOT)): p.stat().st_size for p in PAGES if p.stat().st_size > MAX_PAGE_BYTES}
    assert not long, f"pages over {MAX_PAGE_BYTES} bytes, to be split: {long}"
