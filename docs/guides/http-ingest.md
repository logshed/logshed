# HTTP ingest API

Tools that cannot send syslog (scripts, Vector, Fluent Bit, edge services) can push logs over HTTP.

## Token

Create an API token in **Settings > API & MCP Access** with the `logs:write` scope (the "Edge Shipper / Ingest" preset has exactly that; choose **Custom** to tick the scopes yourself when no preset fits; see the [API Token Scopes Guide](../API_SCOPES.md)). The raw token (`ls_live_...`) is shown once. Send it in the `Authorization: Bearer <token>` header (the word `Bearer` is accepted in any letter case). Each token may send up to 6,000 requests per minute; responses carry `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`, and a `429` response also carries `Retry-After`. The name and scopes of a token can be changed later with **Edit** in the token list, without creating a new token: the token string stays the same, so Vector, Fluent Bit or script configurations need no update, and the change applies to the next request.

## Request

`POST /api/v1/ingest` with a JSON body in one of three shapes:
- a JSON array of entries: `[{"message": "a"}, {"message": "b"}]`;
- a single JSON object: `{"message": "a"}`, on one line or spread over several (pretty-printed);
- newline-delimited JSON (NDJSON), one entry per line (a line may also hold an array of entries).

A malformed body is refused with `400` naming the line, and nothing from it is stored. So is a body or NDJSON line that is a bare value instead of an object (a number, a string, `true`, `false` or `null`): "Log entry on line N is not a JSON object." Inside an array, values that are not objects are skipped, so one bad item does not drop the rest of the batch.

| Field | Meaning | Default |
|---|---|---|
| `message` (or `msg`) | The log text | empty |
| `timestamp` (or `time`, `ts`) | When the event happened: an ISO 8601 string, or Unix time in seconds or milliseconds, as a number or as a string of exactly 10 (seconds) or 13 (milliseconds) digits | the time LogShed received the entry |
| `severity` (or `level`) | `0` to `7`, or a name such as `error`, `warning`, `info` or `debug` | `6` (info) |
| `app_name` (or `app`) | Application or service name | `app` |
| `source_ip` | Address or name of the sending host | the address the request came from (behind a proxy listed in `TRUSTED_PROXIES`, the client address it passes on in `X-Forwarded-For`) |
| `source_alias` | Display name of the source host | `source_ip` |
| `raw` | The original unparsed line | `message` |
| `facility` | Syslog facility `0` to `23` | `1` |

Each entry is stored as one log entry. Entries are not merged with the previous one (indented lines or lines starting with `at ...` stay separate), and ANSI and control characters are removed from the text. Text that is not valid Unicode, such as a lone surrogate escape like `\ud800` in the JSON, is stored with the replacement character U+FFFD instead. Your drop rules apply to ingested entries as they do to syslog.

## Limits

- **Body size:** at most `INGEST_MAX_BODY_BYTES` (5 MiB by default); a larger body returns `413`.
- **Entries:** at most 10,000 per request; more returns `413`.
- **Text length:** `message` and `raw` are cut to 64 KB (65,536 characters) each.
- **Field length:** `source_ip`, `source_alias` and `app_name` are cut to 255 characters each. The entry is stored, not refused.
- **Timestamps:** an entry timestamp that is unreadable, older than your retention limit (`MAX_RETENTION_DAYS`, default 30 days), or more than 5 minutes ahead of the server clock is replaced with the time LogShed received the entry. A device with a clock up to 5 minutes fast keeps its own timestamps. This 5 minute window applies to every source, not only HTTP ingest.
- **Reserved identities:** LogShed's own identities cannot be used. If any entry has `source_ip` `docker` or starting with `docker:`, or `source_ip` `127.0.0.1` together with `source_alias` `logshed` (in any letter case), the **whole request** is refused with `422` and nothing is stored.

## Response

```json
{"status": "ok", "accepted": 2, "dropped": 0}
```

`accepted` is the number of entries queued for storage. `dropped` counts entries removed by a drop rule, or lost because LogShed's in-memory queue was full. Other status codes: `400` (the body is not valid JSON), `401` (missing or invalid token), `403` (the token lacks `logs:write`), `413`, `422` and `429` as above.

## Example

```bash
curl -X POST http://<LOGSHED_IP>:8080/api/v1/ingest \
  -H "Authorization: Bearer ls_live_REPLACE_WITH_YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '[
    {"message": "backup finished", "app_name": "backup", "source_alias": "nas", "severity": "info"},
    {"message": "disk almost full", "app_name": "backup", "source_alias": "nas", "severity": "warning", "timestamp": 1760000000}
  ]'
```

An NDJSON body works the same way; send one JSON object per line and use `Content-Type: application/x-ndjson`. To explore the other endpoints, open `/docs` in the browser after logging in to LogShed.
