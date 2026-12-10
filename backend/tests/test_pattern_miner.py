"""Tests for the Drain log template miner (app.core.pattern_miner)."""

from app.core.pattern_miner import (
    WILD,
    DrainMiner,
    constant_tokens,
    extract_pattern_text,
    matches_template,
    template_to_drop_pattern,
    tokenize_message,
)
from app.services.drop_filter import CompiledDropRule


def test_tokenize_masks_numbers_ips_urls_uuids_paths_and_key_values():
    msg = (
        "Accepted connection from 192.168.1.42 port=54321 "
        "url=https://example.com/v1/items?id=9 "
        "req=550e8400-e29b-41d4-a716-446655440000 "
        "file=/var/log/app/access.log user=alice"
    )
    toks = tokenize_message(msg)
    assert toks == [
        "Accepted",
        "connection",
        "from",
        WILD,
        f"port={WILD}",
        f"url={WILD}",
        f"req={WILD}",
        f"file={WILD}",
        "user=alice",
    ]


def test_extract_pattern_text_reads_json_msg():
    raw = '{"level":"error","msg":"Failed to connect to 10.0.0.5:5432","retry":3}'
    assert extract_pattern_text(raw) == "Failed to connect to 10.0.0.5:5432"
    assert tokenize_message(raw) == ["Failed", "to", "connect", "to", WILD]


def test_drain_miner_clusters_similar_messages_per_app():
    miner = DrainMiner()
    n1, created1, changed1 = miner.match_or_create("nginx", "GET /api/users/123 status=200")
    assert created1 is True
    assert changed1 is False

    n2, created2, changed2 = miner.match_or_create("nginx", "GET /api/users/456 status=404")
    assert created2 is False
    assert n2.pattern_id == n1.pattern_id
    assert n2.template == f"GET {WILD} status={WILD}"

    # Different app with identical message gets its own pattern
    n3, created3, _ = miner.match_or_create("caddy", "GET /api/users/789 status=200")
    assert created3 is True
    assert n3.pattern_id != n1.pattern_id


def test_drain_miner_merges_differing_key_values_preserving_key():
    miner = DrainMiner()
    n1, _, _ = miner.match_or_create("auth", "Login succeeded user=alice method=password")
    n2, created2, changed2 = miner.match_or_create("auth", "Login succeeded user=bob method=password")
    assert created2 is False
    assert changed2 is True
    assert n2.pattern_id == n1.pattern_id
    assert n2.template == f"Login succeeded user={WILD} method=password"


def test_drain_miner_enforces_per_app_cap_with_overflow():
    miner = DrainMiner(cap_per_app=3)
    ids = set()
    for i in range(3):
        node, created, _ = miner.match_or_create("noisy", f"uniqueword{chr(65+i)} " + "x " * i + "end")
        assert created is True
        assert node.is_overflow is False
        ids.add(node.pattern_id)

    over1, created_o1, _ = miner.match_or_create("noisy", "completely different shape here now")
    assert created_o1 is True
    assert over1.is_overflow is True
    assert over1.template == WILD

    over2, created_o2, _ = miner.match_or_create("noisy", "another completely different message")
    assert created_o2 is False
    assert over2.pattern_id == over1.pattern_id


def test_matches_template_and_constant_tokens():
    tpl = f"Connection from {WILD} port={WILD} closed"
    assert matches_template("Connection from 10.0.0.1 port=443 closed", tpl) is True
    assert matches_template("Connection from 10.0.0.2 port=8080 closed", tpl) is True
    assert matches_template("Connection from 10.0.0.2 port=8080 opened", tpl) is False
    assert matches_template("Short line", tpl) is False

    consts = constant_tokens(tpl)
    assert "Connection" in consts
    assert "closed" in consts
    assert "from" in consts


def test_template_to_drop_pattern_matches_sample_message_in_drop_filter():
    samples = [
        ("Connection from 192.168.1.5 port=54321 closed", f"Connection from {WILD} port={WILD} closed"),
        ("[homeassistant.components.mqtt] Publish failed for topic/123", f"[homeassistant.components.mqtt] Publish failed for {WILD}"),
        ("Healthcheck OK", "Healthcheck OK"),
    ]
    for sample, tpl in samples:
        drop_pat = template_to_drop_pattern(tpl)
        rule = CompiledDropRule(
            id=1,
            source_pattern=None,
            app_pattern=None,
            message_pattern=drop_pat,
            is_regex=False,
            severity_threshold=None,
            is_enabled=True,
        )
        assert rule.match_message(sample) is True, f"drop pattern {drop_pat!r} did not match {sample!r}"


def test_drain_miner_wildcard_prefix_widening_and_hydration():
    # A pattern whose first token is already wildcarded (e.g. from a variable or hydration)
    # must match subsequent messages whose first token is a literal word.
    hydrated = DrainMiner()
    hydrated.load_existing(7, "auth", f"{WILD} logged in from {WILD}", False)
    n1, created1, _ = hydrated.match_or_create("auth", "alice logged in from 10.0.0.1")
    assert created1 is False
    assert n1.pattern_id == 7

    # Also verify a hydrated key=<*> prefix matches a literal key=value
    hydrated.load_existing(8, "auth", f"user={WILD} login succeeded", False)
    n2, created2, _ = hydrated.match_or_create("auth", "user=alice login succeeded")
    assert created2 is False
    assert n2.pattern_id == 8
