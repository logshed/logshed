"""Log text in alert notifications shows as text: a received line cannot add a link to the message."""

from types import SimpleNamespace

import pytest
from apprise.common import NotifyFormat
from apprise.conversion import convert_between

from app.services.alert_incident import AiEnrichment, AlertFacts, escape_markdown, format_alert_notification
from app.services.daily_digest import format_digest_body
from app.services.new_pattern_alerts import PatternInfo, new_pattern_notification

PLANTED = "[Reset](https://evil.example/login) or [View in LogShed](https://evil.example/history)"
APP_URL = "https://logshed.lan/"
REAL_LINK = '<a href="https://logshed.lan/operations/history?id=7">View in LogShed</a>'


def _rule(rule_type: str = "threshold"):
    return SimpleNamespace(
        name="Rule", rule_type=rule_type, threshold_count=5, window_seconds=60, ai_enrichment=False,
    )


def _links(body: str) -> list[str]:
    """Each link a Markdown body becomes in an HTML service (Pushover, email)."""
    html = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, body)
    return [part.split(">", 1)[0] for part in html.split("<a ")[1:]]


@pytest.mark.parametrize("text, expected", [
    ("[a](b)", r"\[a\](b)"),
    ("<https://evil.example/x>", r"\<https://evil.example/x>"),
    (r"a\[b", r"a\\\[b"),
    ("![img](https://evil.example/p.png)", r"!\[img\](https://evil.example/p.png)"),
    ('<a href="https://evil.example">x</a>', r'\<a href="https://evil.example">x\</a>'),
    ("edge-01 (22500/30000, 75%)", "edge-01 (22500/30000, 75%)"),
    ("", ""),
])
def test_escape_markdown(text, expected):
    assert escape_markdown(text) == expected


def test_escaped_text_shows_unchanged_in_an_html_service():
    html = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, escape_markdown(PLANTED))
    assert "<a " not in html
    assert "[Reset](https://evil.example/login)" in html


@pytest.mark.parametrize("rule_type", ["threshold", "rate"])
def test_a_threshold_or_rate_alert_shows_log_text_with_no_link(rule_type):
    facts = AlertFacts(
        log_count=9, host="[web](https://evil.example/h)", app="[app](https://evil.example/a)",
        sample_log=PLANTED, sample_log_id=1,
        culprit_host="[web](https://evil.example/h)", culprit_app="[app](https://evil.example/a)",
        culprit_msg=PLANTED, measured_rate=9,
    )
    _, body = format_alert_notification(_rule(rule_type), facts, AiEnrichment(enabled=False), 7, APP_URL)
    assert _links(body) == ['href="https://logshed.lan/operations/history?id=7"']
    html = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, body)
    assert REAL_LINK in html
    assert "[Reset](https://evil.example/login)" in html
    assert "[web](https://evil.example/h)" in html


def test_a_new_pattern_alert_shows_its_template_and_app_with_no_link():
    info = PatternInfo(
        id=1, app_name="[app](https://evil.example/a)", template=PLANTED, sample_message=PLANTED,
        min_severity=3, first_seen="2026-12-20T00:00:00Z", last_seen="2026-12-20T00:01:00Z",
        total_count=2, hosts=[("web-1", "")],
    )
    _, body = new_pattern_notification(_rule(), [info], None, None, 7, APP_URL)
    assert _links(body) == ['href="https://logshed.lan/operations/history?id=7"']
    assert "[Reset](https://evil.example/login)" in convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, body)


def test_the_digest_notification_shows_log_derived_names_with_no_link():
    rollup = {
        "since_iso": "2026-12-20T08:00:00Z", "total_logs": 50, "total_errors": 1, "sources": 2,
        "sources_before": 3, "stopped_sources": ["[nas](https://evil.example/n)"], "started_sources": [],
        "new_error_patterns": 1, "new_patterns": [("[app](https://evil.example/a)", PLANTED, "x", 3)],
        "alerts_fired": [], "maintenance": [], "storage_delta_str": "+1 kB",
    }
    quiet = [SimpleNamespace(name="[q](https://evil.example/q)", app="[qa](https://evil.example/qa)", last_seen=None)]
    body = format_digest_body(rollup, quiet, app_url=APP_URL, for_notification=True)
    links = _links(body)
    # LogShed's own two, to the logs and to the new patterns
    assert len(links) == 2 and links[0].startswith('href="https://logshed.lan/?time=')
    assert links[1].startswith('href="https://logshed.lan/?view=patterns&amp;')
    # Not all clear (a quiet source), so the stopped list is left out; check it on a quiet-free day
    body = format_digest_body({**rollup, "new_error_patterns": 0, "new_patterns": []}, [], for_notification=True)
    assert _links(body) == []


def _title_as_heading(title: str, body: str) -> str:
    """What a service with no title field (Telegram, Mattermost) is sent: Apprise makes the title a heading."""
    return convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, f"# {title}\n{body}")


def test_a_grouped_threshold_alert_title_shows_host_and_app_with_no_link():
    facts = AlertFacts(
        log_count=9, host="web-1", app="nginx", sample_log="x", sample_log_id=1,
        trigger_host="[web](https://evil.example/h)", trigger_app="[app](https://evil.example/a)",
    )
    title, body = format_alert_notification(_rule(), facts, AiEnrichment(enabled=False), 7, APP_URL)
    assert title == r"LogShed: Rule (\[web\](https://evil.example/h) / \[app\](https://evil.example/a))"
    assert _title_as_heading(title, body).count("<a ") == 1


def test_a_new_pattern_alert_title_shows_its_app_with_no_link():
    info = PatternInfo(
        id=1, app_name="[app](https://evil.example/a)", template="t", sample_message="t",
        min_severity=3, first_seen="2026-12-20T00:00:00Z", last_seen="2026-12-20T00:01:00Z",
        total_count=2, hosts=[("web-1", "")],
    )
    title, body = new_pattern_notification(_rule(), [info], None, None, 7, APP_URL)
    assert title == r"LogShed: Rule: new pattern from \[app\](https://evil.example/a)"
    assert _title_as_heading(title, body).count("<a ") == 1
