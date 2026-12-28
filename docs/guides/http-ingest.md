# HTTP ingest API

Send logs to LogShed over HTTP from anything that cannot send syslog: your own scripts, Vector, Fluent Bit or a service outside your network.

## Send your first log

1. In LogShed, go to **Settings > API & MCP Access** and select **Generate Token**.
2. Give it a name, choose the **Edge Shipper / Ingest** preset, and select **Create Token**. This preset can only send logs (`logs:write`). Set **Expiration** to **No expiration** if it should keep running: the default is 90 days, and logs stop arriving when the token expires. See [API token scopes](../API_SCOPES.md) for other combinations.
3. Copy the token (`ls_live_...`). It is shown only once.
4. Send something, with LogShed's address and your token filled in:

   ```bash
   curl -X POST http://<LOGSHED_IP>:8080/api/v1/ingest \
     -H "Authorization: Bearer ls_live_REPLACE_WITH_YOUR_TOKEN" \
     -H "Content-Type: application/json" \
     -d '[
       {"message": "backup finished", "app_name": "backup", "source_alias": "nas", "severity": "info"},
       {"message": "disk almost full", "app_name": "backup", "source_alias": "nas", "severity": "warning"}
     ]'
   ```

5. LogShed answers with `{"status": "ok", "accepted": 2, "dropped": 0}`, and both lines appear in the **Console** under the source `nas`.

`accepted` is the number of entries taken in. `dropped` is the number discarded by your drop rules, or lost because LogShed's queue was full.

You can change a token's name and scopes later with **Edit** in the token list. The token itself stays the same, so your scripts keep working.

## What you can send

Send a `POST` to `/api/v1/ingest` with the token in an `Authorization: Bearer <token>` header. The body is JSON in one of these shapes:

- a list of entries: `[{"message": "a"}, {"message": "b"}]`
- one entry: `{"message": "a"}`
- one entry per line (NDJSON), with `Content-Type: application/x-ndjson`

| Field | Meaning | If you leave it out |
|---|---|---|
| `message` (or `msg`, `log`) | The log text | `raw`, or else the whole entry as JSON |
| `timestamp` (or `time`, `ts`, `date`) | When it happened: an ISO 8601 string, or Unix time in seconds or milliseconds | the time LogShed received it |
| `severity` (or `level`) | `0` to `7`, or a name such as `error`, `warning`, `info` or `debug` | `6` (info) |
| `app_name` (or `app`) | Application or service name | `app` |
| `source_ip` | Address or name of the host the log is from | the address the request came from |
| `source_alias` | The host name to show in LogShed | `source_ip` |
| `raw` | The original line, before you parsed it | `message` |
| `facility` | Syslog facility, `0` to `23` | `1` |

Each entry is stored as one log. LogShed does not join lines, so send a stack trace as one entry with line breaks in `message`. Terminal formatting codes and control characters are removed, and your drop rules apply.

If LogShed is behind a reverse proxy and you leave out `source_ip`, list the proxy in `TRUSTED_PROXIES` (see [Behind a reverse proxy](../configuration/reverse-proxy.md)). Otherwise every entry gets the proxy's address.

### Fluent Bit

This configuration (`fluent-bit.yaml`) follows a log file and sends each new line to LogShed. Fill in the address, the token, the file and the names to show:

```yaml
pipeline:
  inputs:
    - name: tail
      path: /var/log/myapp/*.log
  filters:
    - name: modify
      match: '*'
      add:
        - app_name myapp
        - source_alias web1
  outputs:
    - name: http
      match: '*'
      host: <LOGSHED_IP>
      port: 8080
      uri: /api/v1/ingest
      format: json
      header: Authorization Bearer ls_live_REPLACE_WITH_YOUR_TOKEN
```

Fluent Bit sends the text as `log` and the time as `date`, which LogShed reads. If a parser splits the line into fields of your own, name the field with the text `message`. Otherwise LogShed stores the whole entry as JSON.

## Limits

- **Requests:** 6,000 per minute for each token.
- **Body size:** 5 MiB. Change it with [`INGEST_MAX_BODY_BYTES`](../configuration/syslog.md#http-ingest-and-rule-patterns).
- **Entries:** 10,000 per request.
- **Text:** `message` and `raw` are cut to 65,536 characters each; `source_ip`, `source_alias` and `app_name` to 255.
- **Timestamps:** some are replaced with the time LogShed received the entry. See [Importing old logs](#importing-old-logs).

### Importing old logs

Raise the [retention](../configuration/core.md#storage-and-retention) first. Logs older than it (14 days unless you changed it on the **Storage** page) are deleted at the next cleanup. The **Storage** page goes up to 30 days. For older logs, set `MAX_RETENTION_DAYS` to more days than the age of your oldest log before you import, and read [what removing it later deletes](../configuration/core.md#storage-and-retention).

LogShed replaces a timestamp with the time it received the entry when the timestamp:

- cannot be read;
- is more than 30 days old, or older than `MAX_RETENTION_DAYS` if you set it;
- is more than 5 minutes in the future.

## When a request is refused

Nothing from a refused request is stored.

| Status | What went wrong | What to do |
|---|---|---|
| `400` | The body is not valid JSON, or an entry is a bare value such as a number instead of an object. | Fix the entry. The error names the line. |
| `401` | The token is missing, not valid or expired. | Check the `Authorization` header, and the token's **Expires** date in the token list. |
| `403` | The token lacks the `logs:write` scope. | Edit the token's scopes. |
| `413` | The body is too large, or has more than 10,000 entries. | Send smaller batches. |
| `422` | An entry uses a name reserved for LogShed: a `source_ip` that is `docker` or starts with `docker:`, or the `source_ip` `127.0.0.1` together with the `source_alias` `logshed`. | Use another `source_ip`. |
| `429` | The token sent more than 6,000 requests in a minute. | Wait for the number of seconds in the `Retry-After` header, and put more entries in each request. |

Inside a list, values that are not objects are skipped instead, and the rest of the list is stored. They are not counted in `dropped`.

To see LogShed's other API endpoints, sign in and open `/docs` in the browser.
