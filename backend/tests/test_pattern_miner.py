"""Tests for the Drain log template miner (app.core.pattern_miner)."""

import random
import re
import time

import pytest

from app.services.pattern_membership import AppMatcher
from app.core.pattern_miner import (
    WILD,
    WILD_MULTI,
    DrainMiner,
    _looks_like_email,
    _looks_like_ipv6,
    _is_variable_value,
    _keeps_status,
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
    assert tokenize_message("GET /api/items 200 from server.local") == ["GET", WILD, "200", "from", "server.local"]
    assert tokenize_message("GET /api/items 200 from host.example.com")[-1] == "host.example.com"
    assert tokenize_message("fetch /a/b via http://x/y/z now") == ["fetch", WILD, "via", WILD, "now"]
    assert tokenize_message('"GET /api/x HTTP/1.1" 200') == ['"GET', WILD, WILD, "200"]


def test_a_path_with_no_spaces_keeps_later_words_with_a_slash():
    # Words such as read/write, a MIME type, a fraction or a date do not carry a path on
    assert tokenize_message("Mounted /mnt/disk1 read/write") == ["Mounted", WILD, "read/write"]
    assert tokenize_message("GET /api/items 200 text/html 12ms") == ["GET", WILD, "200", "text/html", WILD]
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


# HTTP status codes (BL-339)

POCKET_ID = "INF {method} /api/users/{uid}/profile-picture.png {status} {ms}ms ip=172.22.2.{ip} request_id={rid}"


def _pocket_id(miner, method, status, i):
    line = POCKET_ID.format(
        method=method, status=status, uid=f"{i:08x}-1111-2222-3333-444455556666", ms=f"{i % 9}.{i % 7}{i % 5}2",
        ip=i % 250, rid=f"{i * 7:08x}-aaaa-bbbb-cccc-ddddeeeeffff",
    )
    return miner.match_or_create("pocket-id", line)[0]


def test_http_status_codes_stay_apart_while_paths_latencies_and_ids_merge():
    miner = DrainMiner()
    ids = {}
    for i in range(40):
        for method in ("GET", "POST"):
            for status in ("200", "401", "404", "500"):
                node = _pocket_id(miner, method, status, i)
                ids.setdefault((method, status), set()).add(node.pattern_id)
    assert all(len(v) == 1 for v in ids.values())
    assert len({next(iter(v)) for v in ids.values()}) == 8
    node = miner.by_id[next(iter(ids[("GET", "404")]))]
    assert node.template == f"INF GET {WILD} 404 {WILD} ip={WILD} request_id={WILD}"


def test_status_code_after_a_protocol_token_is_kept():
    line = '10.0.0.1 - - [20/Dec/2026:10:00:00 +0000] "GET /x/y HTTP/1.1" 404 512 "-" "curl/8.0"'
    assert tokenize_message(line)[7:9] == ["404", WILD]
    miner = DrainMiner()
    a = miner.match_or_create("nginx", line)[0]
    b = miner.match_or_create("nginx", line.replace("404 512", "200 9120").replace("/x/y", "/a/b"))[0]
    c = miner.match_or_create("nginx", line.replace("404 512", "404 77").replace("10.0.0.1", "10.0.0.9"))[0]
    assert a.pattern_id != b.pattern_id
    assert a.pattern_id == c.pattern_id


def test_three_digit_numbers_outside_http_context_are_masked():
    assert tokenize_message("Processed 404 items in batch") == ["Processed", WILD, "items", "in", "batch"]
    assert tokenize_message("GET 200 items") == ["GET", WILD, "items"]
    assert tokenize_message("retry status=500 later") == ["retry", f"status={WILD}", "later"]
    assert tokenize_message("DELETE /a/b 999 x")[2] == WILD


# Cross-length <**> merges (BL-339)

RADARR = "[Info] DownloadService: Report for {title} sent to SABnzbd from indexer NZBgeek. {release}"


def _radarr(title, year):
    release = title.replace(" ", ".").replace(":", "") + f".{year}.1080p.BluRay.x264-GRP"
    return RADARR.format(title=f"{title} ({year})", release=release)


def test_radarr_titles_of_different_lengths_share_one_variable_pattern():
    miner = DrainMiner()
    lines = [
        _radarr("Dune", 2021),
        _radarr("The Dark Knight", 2008),
        _radarr("The Lord of the Rings The Return of", 2003),
    ]
    nodes = [miner.match_or_create("radarr", ln) for ln in lines]
    assert nodes[0][1] is True
    assert nodes[1] == (nodes[0][0], False, True)
    node = nodes[0][0]
    assert node.template == f"[Info] DownloadService: Report for {WILD_MULTI} {WILD} sent to SABnzbd from indexer NZBgeek. {WILD}"
    assert nodes[2][0] is node and len(miner.by_id) == 1
    assert node.in_multi and [node] == [n for g in miner.multi["radarr"].values() for n in g]
    assert not any(leaf for length in miner.trees.get("radarr", {}).values() for leaf in _leaves(length))
    for ln in lines + [_radarr("Alien", 1979)]:
        assert matches_template(ln, node.template)
    matcher = AppMatcher("radarr", 0, _reload(miner), None, "")
    assert all(matcher.classify(ln) == node.pattern_id for ln in lines)


def _leaves(tree):
    out = []
    stack = [tree]
    while stack:
        cur = stack.pop()
        for k, v in cur.items():
            if k == "":
                out.append(v)
            else:
                stack.append(v)
    return out


def _reload(miner):
    fresh = DrainMiner()
    for pid, node in sorted(miner.by_id.items()):
        fresh.load_existing(pid, node.app_name, node.template, node.is_overflow)
    return fresh


def test_a_variable_pattern_widens_to_the_anchor_floor_and_no_further():
    miner = DrainMiner()
    a = miner.match_or_create("radarr", _radarr("The Hobbit: An Unexpected Journey", 2012))[0]
    miner.match_or_create("radarr", _radarr("The Hobbit: The Battle of the Five Armies", 2014))
    assert a.template.startswith(f"[Info] DownloadService: Report for The Hobbit: {WILD_MULTI} {WILD} sent")
    node, created, changed = miner.match_or_create("radarr", _radarr("Heat", 1995))
    assert (node, created, changed) == (a, False, True)
    assert a.template.startswith(f"[Info] DownloadService: Report for {WILD_MULTI} {WILD} sent")
    # Below "Report for" only two anchors would stay before the <**>: a new pattern
    other = "[Info] DownloadService: Report queued sent to SABnzbd from indexer NZBgeek. x.1080p"
    node, created, _ = miner.match_or_create("radarr", other)
    assert created and node is not a
    assert a.template.startswith(f"[Info] DownloadService: Report for {WILD_MULTI}")


def test_a_trailing_title_merges_after_five_anchors():
    miner = DrainMiner()
    a = miner.match_or_create("plex", "Generated new chapter thumbnails for Heat")[0]
    node, created, changed = miner.match_or_create("plex", "Generated new chapter thumbnails for The Grand Budapest Hotel")
    assert (node, created, changed) == (a, False, True)
    assert a.template == f"Generated new chapter thumbnails for {WILD_MULTI}"
    assert miner.match_or_create("plex", "Generated new chapter thumbnails for Up")[0] is a
    assert matches_template("Generated new chapter thumbnails for A Quiet Place", a.template)
    assert not matches_template("Generated new chapter thumbnails for", a.template)


def test_formulaic_and_short_prefix_lines_do_not_merge_across_lengths():
    miner = DrainMiner()
    lines = [
        "[Error] Worker: Failed to connect to the database after 3 retries",
        "[Error] Worker: Timed out after 3 retries",
        "[Error] AuthService: Failed to refresh token",
        "[Error] AuthService: Failed to load the signing key from disk",
        "User alice added to group admins",
        "User bob removed from the group admins",
        "Failed to connect to backup server",
        "Failed to connect to the remote backup server at night",
    ]
    for ln in lines:
        assert miner.match_or_create("app", ln)[1] is True
    assert not miner.multi.get("app")


def test_a_status_code_is_never_absorbed_by_a_cross_length_merge():
    miner = DrainMiner()
    a = miner.match_or_create("web", "INF Request handled for user GET /a/b 200 done at the edge proxy")[0]
    b = miner.match_or_create("web", "INF Request handled for user GET /a/b/c x 404 done at the edge proxy")[0]
    assert a is not b
    assert "404" not in a.template


def test_spaced_path_templates_match_as_before_at_the_same_length():
    miner = DrainMiner()
    a = miner.match_or_create("sonarr", "Scanning /media/TV Shows/Dune/ep1.mkv for new files")[0]
    assert a.tokens == ["Scanning", WILD_MULTI, "for", "new", "files"] and a.in_multi
    assert miner.match_or_create("sonarr", "Scanning /media/Other Show/x.mkv for new files")[0] is a
    # A longer line with only one anchor before the <**> does not match it
    node, created, _ = miner.match_or_create("sonarr", "Scanning some other thing for new files")
    assert created and node is not a
    fresh = _reload(miner)
    assert fresh.best_match("sonarr", tokenize_message("Scanning /x/A B/c.mkv for new files")).pattern_id == a.pattern_id


def test_a_variable_template_with_another_first_word_does_not_match():
    miner = DrainMiner()
    miner.load_existing(1, "app", f"Alpha beta gamma delta {WILD_MULTI} one two three", False)
    assert miner.best_match("app", tokenize_message("Omega beta gamma delta x y one two three")) is None
    assert miner.best_match("app", tokenize_message("Alpha beta gamma delta x y one two three")).pattern_id == 1


def test_a_same_length_line_does_not_wear_a_variable_templates_anchors_away():
    miner = DrainMiner()
    a = miner.match_or_create("radarr", "[Info] DiskScanService: Completed scanning disk for Heat")[0]
    miner.match_or_create("radarr", "[Info] DiskScanService: Completed scanning disk for The Big Lebowski")
    assert a.template == f"[Info] DiskScanService: Completed scanning disk for {WILD_MULTI}"
    # Same length, other words: matching would leave one anchor before the <**>
    node, created, _ = miner.match_or_create("radarr", "[Info] DiskScanService: Skipping refresh of series: Up")
    assert created and node is not a
    assert a.template == f"[Info] DiskScanService: Completed scanning disk for {WILD_MULTI}"
    assert miner.match_or_create("radarr", "[Info] DiskScanService: Completed scanning disk for Up")[0] is a


def test_status_codes_after_other_forms_and_other_protocols():
    # After a URL, a spaced path's <**> and an unquoted HTTP/2: kept
    assert tokenize_message("GET https://a.example/x 503 9ms")[2] == "503"
    assert _keeps_status(["GET", WILD_MULTI, "206", "12ms"], 2)
    assert tokenize_message("10.0.0.1 HTTP/2 301 0")[2] == "301"
    assert tokenize_message("SIP/2.0 180 Ringing")[1] == "180"
    # Other protocols' numbers stay masked
    assert tokenize_message("TLS/1.3 256 bits") == [WILD, WILD, "bits"]
    assert tokenize_message("NFS/4 100 clients") == [WILD, WILD, "clients"]
    # A tab before the only 3-digit word skips the check (the fast pre-check looks for a space)
    assert tokenize_message("GET /x\t404 hi")[2] == WILD


def test_a_template_mined_before_status_codes_were_kept_no_longer_takes_http_lines():
    # Patterns are unreleased (2.0.0), so only test data has such rows: the hand-over says to refresh it
    miner = DrainMiner()
    miner.load_existing(1, "app", f"GET {WILD} {WILD} {WILD}", False)
    node, created, _ = miner.match_or_create("app", "GET /x 404 12ms")
    assert created is True and node.template == f"GET /x 404 {WILD}"


def test_a_shorter_title_that_starts_the_longer_one_keeps_the_fixed_words_after_it():
    miner = DrainMiner()
    line = "Search report for {} sent to SABnzbd for download now"
    a = miner.match_or_create("radarr", line.format("Dune"))[0]
    b = miner.match_or_create("radarr", line.format("Dune Part Two"))[0]
    assert a.pattern_id == b.pattern_id
    assert b.template == f"Search report for {WILD_MULTI} sent to SABnzbd for download now"
    c, created, _ = miner.match_or_create("radarr", line.format("Arrival"))
    assert c.pattern_id == a.pattern_id and created is False


def test_a_cross_length_merge_still_happens_at_the_cap_and_other_lines_overflow():
    miner = DrainMiner(cap_per_app=2)
    line = "[Info] DownloadService: Report for {} sent to SABnzbd from indexer"
    a = miner.match_or_create("radarr", line.format("Dune"))[0]
    miner.match_or_create("radarr", "something else entirely here")
    # At the cap: a title of another length still joins the existing pattern rather than overflowing
    b, created, changed = miner.match_or_create("radarr", line.format("The Long Title Here"))
    assert (b.pattern_id, created, changed) == (a.pattern_id, False, True)
    assert miner.per_app_count["radarr"] == 2
    over = miner.match_or_create("radarr", "[Info] DownloadService: nothing alike at all")[0]
    assert over.is_overflow is True


def _elapsed_ms(check, value) -> float:
    start = time.perf_counter()
    check(value)
    return (time.perf_counter() - start) * 1000


@pytest.mark.parametrize("line", ["error a" + ":" * 1200 + "g", "a" + ":" * 1996 + "g"], ids=["1200", "1996"])
def test_a_word_of_colons_tokenizes_in_linear_time(line):
    # The IPv6 check once backtracked on such a word, for seconds per line with the GIL held
    assert _elapsed_ms(tokenize_message, line) < 500


@pytest.mark.parametrize(
    "word",
    ["a@" + "." * 20000 + "@", "a@" + "a." * 10000 + "@"],
    ids=["dots", "labels"],
)
def test_the_email_check_takes_linear_time_on_a_long_word(word):
    # Longer than a mined line (2,000 characters), so a check that grows faster than the word shows
    assert _elapsed_ms(_is_variable_value, word) < 500


def test_ipv6_and_email_words_mask_as_before():
    for word in ["fe80::1", "2001:db8::1", "::1", "::ffff:10.0.0.1", "[2001:db8::1]:514", "fe80::abcd", "dead::beef", "DEAD::BEEF"]:
        assert tokenize_message(f"peer {word} left") == ["peer", WILD, "left"], word
    for word in ["a:b", "key:value", "std::vector", "::ab", "ab::", "user@host", "@a.b", "a@b."]:
        assert tokenize_message(f"peer {word} left") == ["peer", word, "left"], word
    assert tokenize_message("mail alice@example.org sent") == ["mail", WILD, "sent"]


def test_address_checks_accept_the_same_words_as_the_regexes_they_replace():
    old_ipv6 = re.compile(r"^[0-9a-fA-F:]{2,}:[0-9a-fA-F:]*:[0-9a-fA-F:]*$")
    old_email = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    rng = random.Random(7)
    for _ in range(20000):
        word = "".join(rng.choice("aF9:g@.x\t") for _ in range(rng.randint(0, 9)))
        assert _looks_like_ipv6(word) == bool(old_ipv6.match(word)), word
        assert _looks_like_email(word) == bool(old_email.match(word)), word


def test_masked_words_are_remembered_up_to_a_length_only():
    """A repeated short word is masked once; long words, mostly identifiers, take no place in the memory."""
    from app.core import pattern_miner as pm

    pm._mask_short_token.cache_clear()
    long_word = "x" * pm.MAX_REMEMBERED_WORD + "."
    line = f"job 17 user=bob took 42ms, {long_word}"
    first = tokenize_message(line)
    assert first == [pm._mask_token(word) for word in line.split()]
    assert tokenize_message(line) == first
    info = pm._mask_short_token.cache_info()
    assert (info.misses, info.hits) == (5, 5)


_ACCESS = "[supervisor.api.middleware.security] /supervisor/info access from cebe7a76_hassio_google_drive_backup"
_HOST_INFO = "[supervisor.host.info] Updating local host information"
_HOST_NETWORK = "[supervisor.host.network] Updating local network information"
_HOST_RELOAD = "[supervisor.host.manager] Host information reload completed"


def test_lines_that_share_no_word_never_merge_into_a_template_of_wildcards_only():
    miner = DrainMiner()
    access, _, _ = miner.match_or_create("supervisor", _ACCESS)
    assert access.template == "[supervisor.api.middleware.security] <*> access from <*>"
    for line in (_HOST_INFO, _HOST_NETWORK, _HOST_RELOAD, _ACCESS):
        miner.match_or_create("supervisor", line)
    assert sorted(node.template for node in miner.by_id.values()) == [
        "<*> Updating local <*> information",
        "[supervisor.api.middleware.security] <*> access from <*>",
        "[supervisor.host.manager] Host information reload completed",
    ]


def test_a_stored_template_of_wildcards_only_takes_no_more_lines_with_words():
    miner = DrainMiner()
    miner.load_existing(7, "supervisor", "<*> <*> <*> <*> <*>", False)
    assert miner.best_match("supervisor", tokenize_message(_HOST_RELOAD)) is None
    node, created, _ = miner.match_or_create("supervisor", _HOST_RELOAD)
    assert created is True
    assert node.template == _HOST_RELOAD
    # A line of values only still belongs to it
    assert miner.match_or_create("supervisor", "1 2 3 4 5")[0].pattern_id == 7


def test_a_line_of_values_only_does_not_wipe_a_templates_words():
    miner = DrainMiner()
    first, _, _ = miner.match_or_create("meter", "10.5 20 kWh")
    second, created, _ = miner.match_or_create("meter", "10.5 20 30")
    assert created is True
    assert (first.template, second.template) == ("<*> <*> kWh", "<*> <*> <*>")


def test_a_shared_key_is_a_fixed_word_that_allows_a_merge():
    miner = DrainMiner()
    miner.match_or_create("app", "10 20 state=open")
    node, created, _ = miner.match_or_create("app", "11 21 state=closed")
    assert created is False
    assert node.template == "<*> <*> state=<*>"


def test_a_variable_template_is_not_left_without_a_fixed_word():
    miner = DrainMiner()
    first, _, _ = miner.match_or_create("media", "10 20 INFO /media/My Show/Season 1/one.mkv")
    assert first.template == "<*> <*> INFO <**>"
    node, created, _ = miner.match_or_create("media", "10 20 deleted /media/My Show/Season 1/one.mkv")
    assert created is True
    assert (first.template, node.template) == ("<*> <*> INFO <**>", "<*> <*> deleted <**>")


def test_a_level_word_alone_does_not_hold_a_merge_together():
    miner = DrainMiner()
    for line in (
        "2026-12-02 13:15:54.1: Info: Web Socket active",
        "2026-12-02 13:15:55.2: Info: Starting HA interface",
        "2026-12-02 13:15:56.3: Info: Web Socket closed",
    ):
        miner.match_or_create("predbat", line)
    assert sorted(node.template for node in miner.by_id.values()) == [
        "<*> <*>: Info: Starting HA interface",
        "<*> <*>: Info: Web Socket <*>",
    ]


def test_a_stored_template_of_wildcards_and_a_level_takes_no_more_lines_with_words():
    miner = DrainMiner()
    miner.load_existing(7, "predbat", "<*> <*>: Info: <*> <*> <*>", False)
    assert miner.best_match("predbat", tokenize_message("2026-12-02 13:15:54.1: Info: Web Socket active")) is None
    assert miner.best_match("predbat", tokenize_message("2026-12-02 13:15:54.1: Info: 1 2 3")).pattern_id == 7


def test_lines_of_values_with_different_levels_stay_apart():
    miner = DrainMiner()
    for line in ("10 20 INFO 30", "11 21 ERROR 31", "12 22 INFO 32"):
        miner.match_or_create("meter", line)
    assert sorted(node.template for node in miner.by_id.values()) == ["<*> <*> ERROR <*>", "<*> <*> INFO <*>"]
