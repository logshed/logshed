"""
Text that LogShed shortens before it is masked: half a token no longer matches its pattern, so the
cut end is dropped first. Every place that cuts log text and then sends it out is checked with a
secret at each position across the cut.
"""

import datetime
from types import SimpleNamespace

import pytest

from app.api.ai import _stream_error_message
from app.core.pattern_miner import MAX_SAMPLE_CHARS
from app.core.redactor import REDACTED, TRUNCATION_MARKER, drop_cut_end, redact
from app.models import AlertHistoryItem
from app.services.alert_evaluator import AlertEvaluator, _rate_payload
from app.services.alert_history import redact_alert_item
from app.services.alert_incident import AiEnrichment, collect_alert_facts, format_alert_notification, short_error_note
from app.services.new_pattern_alerts import PatternInfo, pattern_prompt_lines
from app.services.rate_window import MESSAGE_KEY_LENGTH, culprit_values

# Whole secret, and the part that must never be seen (a few characters of it may be)
SECRETS = {
    "password": ("password=Tr0ub4dor-and-3x", "Tr0ub4dor-and-3x"),
    "quoted password": ('password="correct horse zebra quilt"', "correct horse zebra quilt"),
    "json password": ('{"user":"bob","password":"correct horse zebra","n":1}', "correct horse zebra"),
    "escaped json password": (r'{\"password\":\"correct horse zebra\",\"n\":1}', "correct horse zebra"),
    "sshpass": ("sshpass -p 'correct horse zebra' ssh nas", "correct horse zebra"),
    "github": ("ghp_" + "aB3dE5gH7j" * 3 + "aB3dE5", "aB3dE5gH7jaB3dE5gH7j"),
    "json token": ('{"id":7,"t":"ghp_' + "aB3dE5gH7j" * 3 + 'aB3dE5"}', "aB3dE5gH7jaB3dE5gH7j"),
    "jwt": ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r", "eyJzdWIiOiIxMjM0NTY3ODkwIn0"),
    "aws": ("AKIAIOSFODNN7EXAMPLE", "IOSFODNN7EXAMPLE"),
    "url": ("postgres://admin:S3cret,Zz=w0rd@db.lan/x", "S3cret,Zz=w0rd"),
    "bearer": ("Authorization: Bearer abcdef0123456789abcdef", "abcdef0123456789abcdef"),
    "private key": (
        "-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
        "MIIEowIBAAKCAQEA",
    ),
}


def pieces(hidden: str) -> set[str]:
    """Every 4-character piece of the hidden part."""
    return {hidden[i:i + 4] for i in range(len(hidden) - 3)}


def messages(limit: int, secret: str):
    """Messages with the secret at every position across a cut at limit characters."""
    for before in range(1, len(secret) + 1):
        yield ("log " * limit)[:limit - before - 1] + " " + secret + " and more words after it"


@pytest.mark.parametrize("name", SECRETS)
class TestSecretsAcrossACut:

    @staticmethod
    def assert_hidden(name: str, shown: str) -> None:
        assert not [p for p in pieces(SECRETS[name][1]) if p in shown], shown[-120:]

    @pytest.mark.parametrize("limit", [150, 200, 500, 1000])
    def test_no_piece_is_left(self, name, limit):
        for message in messages(limit, SECRETS[name][0]):
            self.assert_hidden(name, str(redact(drop_cut_end(message[:limit], limit))))

    async def test_a_log_storm_alert_and_its_prompt(self, name):
        rule = SimpleNamespace(
            name="storm", rule_type="rate", window_seconds=60, threshold_count=1, ai_enrichment=False,
        )
        for limit in (MESSAGE_KEY_LENGTH, 200):
            for message in messages(limit, SECRETS[name][0]):
                logs = [_rate_payload({"message": message, "app_name": "web", "source_alias": "nas", "timestamp": None})]
                facts = collect_alert_facts(rule, logs)
                title, body = format_alert_notification(rule, facts, AiEnrichment(), None, "")
                prompt, _ = await AlertEvaluator._redacted_prompt_logs(logs)
                self.assert_hidden(name, f"{title}\n{body}\n{prompt}\n{redact(facts.sample_log)}\n{facts.culprit_msg}")

    @pytest.mark.parametrize("limit", [200, 1000])
    def test_a_sample_already_in_alert_history(self, name, limit):
        for message in messages(limit, SECRETS[name][0]):
            item = AlertHistoryItem.model_construct(sample_log=message[:limit])
            self.assert_hidden(name, redact_alert_item(item).sample_log)

    def test_a_pattern_sample_in_a_prompt(self, name):
        for message in messages(MAX_SAMPLE_CHARS, SECRETS[name][0]):
            info = PatternInfo(
                id=1, app_name="web", template="log <*>", sample_message=message[:MAX_SAMPLE_CHARS], min_severity=3,
                first_seen="2026-12-26", last_seen="2026-12-26", total_count=1,
            )
            self.assert_hidden(name, pattern_prompt_lines([info]))

    def test_error_messages(self, name):
        for message in messages(500, SECRETS[name][0]):
            self.assert_hidden(name, _stream_error_message(RuntimeError(message)))
        for message in messages(247, SECRETS[name][0]):
            if "\n" not in SECRETS[name][0]:
                self.assert_hidden(name, str(redact(short_error_note(RuntimeError(message)))))


class TestDropCutEnd:

    def test_text_shorter_than_the_cut_is_unchanged(self):
        assert drop_cut_end("disk full on /dev/sda1", 200) == "disk full on /dev/sda1"

    def test_only_the_last_word_goes(self):
        assert drop_cut_end("disk full on /dev/sd", 20) == "disk full on"

    def test_a_firewall_line_keeps_its_whole_fields(self):
        line = "5,,,1000000103,igb0,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,60,192.168.1.5,10.0.0.1," * 3
        assert drop_cut_end(line[:150], 150) == line[:150].rsplit(",", 1)[0] + ","

    def test_a_closed_quoted_secret_and_what_follows_stay(self):
        for text in ('password="a b" user=bob logged i', r'{\"password\":\"a b\",\"user\":\"bob b'):
            kept = drop_cut_end(text, len(text))
            assert "bob" in kept and REDACTED in redact(kept)

    def test_an_unbroken_run_says_it_was_cut(self):
        assert drop_cut_end("x" * 200, 200) == TRUNCATION_MARKER

    def test_a_culprit_message_groups_as_before(self):
        long = "disk full " * 40
        assert culprit_values({"message": long})[2] == long[:MESSAGE_KEY_LENGTH]
        assert culprit_values({"message": "  disk full \n"})[2] == "disk full"

    def test_a_whole_message_of_a_rate_rule_is_kept(self):
        payload = _rate_payload({"message": "y" * 200, "timestamp": datetime.datetime.now().isoformat()})
        assert payload["message"] == "y" * 200 and payload["message_cut"] is False
