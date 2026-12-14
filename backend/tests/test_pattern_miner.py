"""Tests for the Drain log template miner (app.core.pattern_miner)."""

from app.core.pattern_miner import (
    WILD,
    WILD_MULTI,
    DrainMiner,
    constant_tokens,
    extract_pattern_text,
    matches_template,
    routing_key,
    tokenize_message,
)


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


def _dnsmasq_lines(domains: int) -> list[str]:
    lines = []
    for i in range(domains):
        name = f"host{chr(97 + i % 26)}{chr(97 + (i // 26) % 26)}{chr(97 + (i // 676) % 26)}.example.org"
        ip = f"10.{i % 250}.{i % 7}.{i % 13}"
        lines += [
            f"query[A] {name} from 192.168.1.20",
            f"forwarded {name} to 1.1.1.1",
            f"reply {name} is {ip}",
            f"cached {name} is NODATA",
            f"query[AAAA] {name} from 192.168.1.20",
        ]
    return lines


def test_variable_second_token_stays_under_cap():
    """A domain in the second token routes down the wildcard branch, so 5 templates stay 5."""
    miner = DrainMiner()
    for line in _dnsmasq_lines(3000):
        miner.match_or_create("dnsmasq", line)
    templates = sorted(n.template for n in miner.by_id.values())
    assert templates == [
        f"cached {WILD} is NODATA",
        f"forwarded {WILD} to {WILD}",
        f"query[AAAA] {WILD} from {WILD}",
        f"query[A] {WILD} from {WILD}",
        f"reply {WILD} is {WILD}",
    ]


def test_a_word_ending_in_a_colon_still_routes_by_itself():
    assert routing_key("error:") == "error:"
    assert routing_key("homeassistant.core") == WILD
    assert routing_key("alice@example.org") == WILD


def test_constant_tokens_unicode():
    """Whole words in any script, as the full-text index splits them."""
    words = constant_tokens("Ausführung fehlgeschlagen für Gerät")
    assert set(words) == {"Ausführung", "fehlgeschlagen", "für", "Gerät"}
    assert constant_tokens("snake_case_name ok") == ["snake", "case", "name"]


def test_camel_case_exception_names_are_kept():
    """A long CamelCase name is a word, not an opaque token; a random mixed-case id is masked."""
    toks = tokenize_message("ClientConnectorCertificateError raised during HTTPServerErrorHandlerFactory setup")
    assert toks[0] == "ClientConnectorCertificateError"
    assert toks[3] == "HTTPServerErrorHandlerFactory"
    assert tokenize_message("token aZbYcXdWeVfUgThSiRjQkPlO used") == ["token", WILD, "used"]
    assert tokenize_message("key QWxhZGRpbjpvcGVuIHNlc2FtZQ== used") == ["key", WILD, "used"]


SONARR_POSTER = "[Info] MediaCoverService: Downloading Poster for [{}][{}] https://image.tmdb.org/t/p/original/{}.jpg"
EMBY_REMOVE = "Removing item, Type: Movie, Name: {}, Path: {}, Id: {}"


def test_spaced_bracketed_titles_of_different_lengths_share_one_pattern():
    miner = DrainMiner()
    titles = ("Who The Hell Is Hamish?", "Sense and Sensibility", "Up", "The Lord of the Rings")
    nodes = [
        miner.match_or_create("sonarr", SONARR_POSTER.format(100 + i, title, f"abc{i}"))[0]
        for i, title in enumerate(titles)
    ]
    assert {n.pattern_id for n in nodes} == {nodes[0].pattern_id}
    assert nodes[-1].template == f"[Info] MediaCoverService: Downloading Poster for {WILD} [{WILD_MULTI}] {WILD}"


def test_one_word_brackets_stay_literal():
    assert tokenize_message("2026-12-14 [homeassistant.core] Bus started")[1] == "[homeassistant.core]"
    assert tokenize_message("[Info] Starting up")[0] == "[Info]"
    # Adjacent brackets are split before masking, so the one-word level stays readable
    assert tokenize_message("[2026-12-14 10:00:00][INFO] ready") == [f"[{WILD_MULTI}]", "[INFO]", "ready"]


def test_spaced_paths_become_one_token_and_keep_their_comma():
    sense = "/data/movies/Sense and Sensibility (2026)/Sense and Sensibility (2026) - WEBDL-2160p.mkv"
    heat = "/data/movies/Heat Wave (1995)/Heat Wave (1995).mkv"
    for path in (sense, heat):
        toks = tokenize_message(EMBY_REMOVE.format("Some Title", path, "5f3a9c2e8b7d4e1f"))
        assert toks[-4:] == ["Path:", f"{WILD_MULTI},", "Id:", WILD]
    miner = DrainMiner()
    a = miner.match_or_create("emby", EMBY_REMOVE.format("Some Title", sense, "5f3a9c2e8b7d4e1f"))[0]
    b = miner.match_or_create("emby", EMBY_REMOVE.format("Other Film", heat, "0a1b2c3d4e5f6a7b"))[0]
    assert a.pattern_id == b.pattern_id
    assert b.template == f"Removing item, Type: Movie, Name: {WILD} {WILD} Path: {WILD_MULTI}, Id: {WILD}"
    assert tokenize_message('open "/config/My File.txt" failed') == ["open", f'"{WILD_MULTI}"', "failed"]
    assert tokenize_message("Imported /tv/My Show/Season 1/My Show S01E01.mkv") == ["Imported", WILD_MULTI]


def test_words_after_a_path_stay_words():
    assert tokenize_message("Scanning /media/tv for new files") == ["Scanning", WILD, "for", "new", "files"]
    assert tokenize_message("Copied /a/b to /c/d done") == ["Copied", WILD, "to", WILD, "done"]
    assert tokenize_message("GET /api/items 200 from server.local") == ["GET", WILD, WILD, "from", "server.local"]
    assert tokenize_message("GET /api/items 200 from host.example.com")[-1] == "host.example.com"
    assert tokenize_message("fetch /a/b via http://x/y/z now") == ["fetch", WILD, "via", WILD, "now"]
    assert tokenize_message('"GET /api/x HTTP/1.1" 200') == ['"GET', WILD, WILD, WILD]


def test_a_path_with_no_spaces_keeps_later_words_with_a_slash():
    # Words such as read/write, a MIME type, a fraction or a date do not carry a path on
    assert tokenize_message("Mounted /mnt/disk1 read/write") == ["Mounted", WILD, "read/write"]
    assert tokenize_message("GET /api/items 200 text/html 12ms") == ["GET", WILD, WILD, "text/html", WILD]
    assert tokenize_message("Request /api/v1 took 5ms 3/5 retries")[-1] == "retries"
    assert tokenize_message("Started /usr/bin/foo with args a b e/f") == ["Started", WILD, "with", "args", "a", "b", "e/f"]
    assert tokenize_message("Backup /mnt/x finished 12/14/2026") == ["Backup", WILD, "finished", WILD]
    # A spaced path still becomes one token: a capitalised folder, a file, or a folder ending in "/"
    assert tokenize_message("Imported /media/TV Shows/Dune/ep1.mkv, Id: 5") == ["Imported", f"{WILD_MULTI},", "Id:", WILD]
    assert tokenize_message("Copy /mnt/my media/file.mkv done") == ["Copy", WILD_MULTI, "done"]
    assert tokenize_message("Scanning /mnt/Movies/The Big Film (2020)/ ok") == ["Scanning", WILD_MULTI, "ok"]


def test_multi_word_wildcard_matches_merges_and_routes_as_a_wildcard():
    tpl = f"Poster for [{WILD_MULTI}] done"
    assert matches_template("Poster for [Who The Hell Is Hamish?] done", tpl)
    assert matches_template("Poster for [Up] done", tpl)
    assert not matches_template("Poster for Up done", tpl)
    assert routing_key(f"[{WILD_MULTI}]") == WILD
    assert routing_key(WILD_MULTI) == WILD
    assert constant_tokens(f"Downloading [{WILD_MULTI}] {WILD_MULTI}, poster") == ["Downloading", "poster"]
    miner = DrainMiner()
    node, created, _ = miner.match_or_create("sonarr", "Poster for [Up] done now")
    assert created and node.template == "Poster for [Up] done now"
    node, created, changed = miner.match_or_create("sonarr", "Poster for [Up Again] done now")
    assert not created and changed and node.template == f"Poster for [{WILD_MULTI}] done now"
    # A one-word title fits "[<**>]", which keeps its brackets
    node, _, changed = miner.match_or_create("sonarr", "Poster for [Heat] done now")
    assert not changed and node.template == f"Poster for [{WILD_MULTI}] done now"
    # A word that does not fit it widens it to a bare "<**>"
    node, _, changed = miner.match_or_create("sonarr", "Poster for 12 done now")
    assert changed and node.template == f"Poster for {WILD_MULTI} done now"


OVERSEERR = '[Notifications]: Sending notification(s) for MEDIA_AUTO_APPROVED {{"subject":"{}"}}'


def test_spaced_json_string_values_of_different_lengths_share_one_pattern():
    miner = DrainMiner()
    titles = ("Spaceballs: The New One (2027)", "Up", "The Lord of the Rings", 'Say \\"Hi\\" Again')
    nodes = [miner.match_or_create("overseerr", OVERSEERR.format(title))[0] for title in titles]
    assert {n.pattern_id for n in nodes} == {nodes[0].pattern_id}
    assert nodes[-1].template.endswith(f'MEDIA_AUTO_APPROVED {{"subject":"{WILD_MULTI}"}}')
    for title in titles:
        assert matches_template(OVERSEERR.format(title), nodes[-1].template)
    assert not matches_template('[Notifications]: Sending notification(s) for MEDIA_AUTO_APPROVED {"title":"Up"}', nodes[-1].template)


def test_spaced_json_value_keeps_its_key_and_a_space_after_the_colon():
    assert tokenize_message('sent {"subject": "The Big Film", "id": 4}') == ["sent", '{"subject":', f'"{WILD_MULTI}",', '"id":', WILD]
    assert tokenize_message('event {"a":"x y","b":"z w"} done') == ["event", f'{{"a":"{WILD_MULTI}","b":"{WILD_MULTI}"}}', "done"]


def test_quoted_phrases_that_are_not_json_values_stay_literal():
    assert tokenize_message('dial tcp: "connection refused" retrying') == ["dial", "tcp:", '"connection', 'refused"', "retrying"]
    assert tokenize_message('status "no route to host"') == ["status", '"no', "route", "to", 'host"']
    # A one-word JSON value is left to the usual word masking
    assert tokenize_message('done {"state":"ok"}') == ["done", '{"state":"ok"}']
