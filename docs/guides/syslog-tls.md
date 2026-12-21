# Syslog over TLS

Plain syslog crosses the network readable, and anything that can reach the port can send. For senders on a VPS, a remote site or an untrusted VLAN, LogShed can also listen for syslog over TLS (RFC 5425), normally on port 6514. It is off until you give it a certificate and key.

## Turning it on

1. Make a certificate for the name or address senders use to reach LogShed. A certificate from your own CA works (senders are given the CA certificate); so does one from a public CA. Use an RSA-3072 or P-384 key: after the December 2026 NSA advisory, P-256 and Ed25519 keys may be forgeable, and LogShed logs an info line at start for such a key (a warning for RSA under 2048 bits). With your own CA:

   ```bash
   openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes -days 3650 \
     -keyout ca-key.pem -out ca.pem -subj "/CN=LogShed syslog CA" -addext "keyUsage=critical,keyCertSign,cRLSign"
   openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
     -keyout syslog-key.pem -out syslog.csr -subj "/CN=logshed.lan"
   printf 'subjectAltName=DNS:logshed.lan,IP:192.168.1.20\nextendedKeyUsage=serverAuth\n' > syslog.ext
   openssl x509 -req -in syslog.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 \
     -out syslog.pem -extfile syslog.ext
   ```

   Replace `logshed.lan` and `192.168.1.20` with the name and address senders use. Keep `ca-key.pem` off the LogShed host.
2. Put `syslog.pem` and `syslog-key.pem` where the container can read them as `PUID` (copied into `/data/certs/`, or in a folder mounted read-only: see [Certificate files in the container](#certificate-files-in-the-container)), and set the variables and the port in `docker-compose.yml`:

   ```yaml
   services:
     logshed:
       ports:
         - "6514:6514/tcp"
       environment:
         - SYSLOG_TLS_CERT_FILE=/data/certs/syslog.pem
         - SYSLOG_TLS_KEY_FILE=/data/certs/syslog-key.pem
   ```

   On Unraid, fill in the advanced **Syslog over TLS (TCP)** port and add the two variables with **Add another Path, Port, Variable, Label or Device**.
3. Restart LogShed. Its log says `Started Syslog TLS server on 0.0.0.0:6514 ...`, and the Console's first-run card names the port. When a certificate file is missing or unreadable, or the port is taken, the log has an error, the Ingestion health panel says why (see [Certificate expiry and the health panel](#certificate-expiry-and-the-health-panel)), and plain syslog runs on without TLS. LogShed tries again every 30 seconds, so the TLS listener starts once the files are there (for example when a certificate container starts after LogShed).

LogShed checks the certificate files every 5 minutes, so a renewed certificate is used for new connections without a restart. When the new files cannot be loaded (a renewal caught half-written, or a key LogShed cannot read), it keeps the previous certificate, logs an error, and tries again at every check, so fixing the file is enough, even when the fix is only a `chmod`. A sender whose handshake fails (wrong CA, no client certificate, a plain-text sender on the TLS port) is logged as a warning with its address, at most once a minute per address (per /64 network for IPv6). A connection closed before any handshake, such as a port check from an uptime monitor, is not a warning.

## Certificate expiry and the health panel

Once TLS is configured, the **Ingestion health** panel (click or tap the rate in the navbar) has a **Syslog TLS** row:

- `port 6514 · certificate expires 14 Mar 2027` while all is well;
- `certificate expires in 9 days` from 14 days before the certificate expires (a certificate that lives less than six weeks: for the last third of its life, so a 24-hour certificate from 8 hours before), and `certificate expired on 14 Mar 2027` after;
- `off: the certificate files could not be loaded` or `off: its port could not be opened` when the listener could not start, with the reason below;
- the reason below the date when renewed files could not be loaded, so the previous certificate is still in use.

Each of the last three turns the navbar's health dot amber. They do not make LogShed unhealthy for Docker's health check, so a certificate problem never restarts the container.

From the same point, LogShed also logs one warning a day, `Syslog TLS certificate expires in 9 days (14 Mar 2027): renew it, LogShed picks it up within 5 minutes.` (`... expired on ...` once it has expired). The **LogShed's Own Failures** alert preset (**Presets** on the Alert Rules tab) catches it, along with renewed files that could not be loaded and a TLS listener still off 5 minutes after its first failed start (`Syslog over TLS is still off after 5 minutes: ...`; the first failure alone is not matched, since certificate files that appear a few seconds after LogShed starts are picked up within 30 seconds), so you hear about a broken renewal before senders stop delivering. To watch only the certificate, make a pattern rule on host `127.0.0.1` matching `Syslog TLS certificate expire`, with a cooldown of a day.

The same state is `syslog_tls` in `GET /api/health` (signed in) and `GET /api/v1/system/metrics`: `null` when TLS is not configured, otherwise `port` (`null` while it is off), `not_after`, `warn_from` (when the expiry warning starts), and `error`, `error_stage` (`load`, `listen` or `reload`) and `error_at` for the last failure, cleared by the next good start or reload.

## Certificate files in the container

- **Mount a folder, not single files.** A renewal usually writes new files and moves them into place, and Certbot points the links in `live/` at new files in `archive/`. A single-file mount (`-v /host/fullchain.pem:/certs/syslog.pem:ro`) keeps the file it found when the container started, so LogShed does not see the renewal until it is restarted. Mount the folder (`-v /host/certs:/certs:ro`) and point the variables at the files inside it.
- **Copy files into `/data/certs/`, or mount read-only outside `/data`.** On every start LogShed gives everything under `/data` to `PUID` (`chown -R`). Files you copied there are fine. A host folder that other services also use, mounted writable under `/data`, would change owner and could break those services. Mount such a folder read-only and somewhere else, for example as `/certs:ro`.
- **Let's Encrypt (Certbot).** Certbot keeps private keys readable only by root, and LogShed never runs as root, so mounting `/etc/letsencrypt` straight into LogShed fails with a permission error. Copy the two files after each renewal with a deploy hook instead. Certbot runs every executable in `/etc/letsencrypt/renewal-hooks/deploy/` after a renewal:

  ```sh
  #!/bin/sh
  # /etc/letsencrypt/renewal-hooks/deploy/logshed.sh (make it executable)
  set -e
  dest=/srv/logshed/certs   # mounted into LogShed as /certs:ro
  install -m 0644 -o 1000 -g 1000 "$RENEWED_LINEAGE/fullchain.pem" "$dest/syslog.pem.new"
  install -m 0600 -o 1000 -g 1000 "$RENEWED_LINEAGE/privkey.pem" "$dest/syslog-key.pem.new"
  mv "$dest/syslog-key.pem.new" "$dest/syslog-key.pem"
  mv "$dest/syslog.pem.new" "$dest/syslog.pem"
  ```

  Replace `1000` with your `PUID` and `PGID`, and use `fullchain.pem` (the certificate with its intermediates), not `cert.pem`. Run the hook once by hand for the first copy. Certbot's default key is P-256, which gets LogShed's key info line (step 1 above); `--key-type ecdsa --elliptic-curve secp384r1` gives a P-384 key.

## Who can send

Without a client CA, **anyone who can reach the TLS port can send logs**, as on the plain port: TLS then hides the logs on the way and proves LogShed's identity to the sender, but does not check the sender. To accept only senders you gave a certificate, set `SYSLOG_TLS_CLIENT_CA_FILE` to the CA that signs their certificates:

```bash
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
  -keyout sender-key.pem -out sender.csr -subj "/CN=vps1"
printf 'extendedKeyUsage=clientAuth\n' > sender.ext
openssl x509 -req -in sender.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 \
  -out sender.pem -extfile sender.ext
```

```yaml
       environment:
         - SYSLOG_TLS_CLIENT_CA_FILE=/data/certs/ca.pem
```

A sender without a certificate from that CA is refused during the handshake. A change to the client CA file applies to new connections only: a sender that is already connected stays connected until it reconnects, so restart LogShed to cut it off at once. LogShed does not read certificate revocation lists, so to stop trusting one sender, issue the other senders' certificates from a new CA (or block the sender's address at your firewall). Either way, TLS connections count against the same TCP limits as the plain port (`SYSLOG_MAX_TCP_CONNECTIONS`, `SYSLOG_MAX_TCP_CONNECTIONS_PER_IP`), checked before the handshake.

## Naming senders by their certificate

With a client CA, each sender is named by its certificate, so give each sender a certificate of its own with its name in it: the `-subj "/CN=vps1"` above, or a DNS name in the certificate's subject alternative names, which comes first when it has one. A sender whose address changes, such as a VPS or a home router on a dynamic address, then keeps its name:

- **With no host alias,** a sender's logs are shown under its certificate name, marked as self-reported, in place of the `HOSTNAME` it sends. **Self-reported sources** in Settings > Sources lists it by the address it last came from until a host alias names the certificate: alias it there with **Add Certificate Name** rather than by that address, which may change. As with `HOSTNAME`, a certificate name that a configured host already uses (a syslog host alias, a Docker host, or `logshed`) is not taken: the logs are named as without a certificate.
- **A host alias** in **Settings > Sources** can name certificate names as well as addresses (**Add Certificate Name** in its dialog). Logs over TLS with that certificate are shown under the alias from any address, and this wins over an alias of the address they came from. An alias may have certificate names and no address.

Logs are stored without their certificate, so adding a certificate name to an alias, renaming that alias or deleting it does not rename logs already received; logs by address follow alias changes as before. When several senders share one address (behind NAT or a relay), a change to the host alias of that address leaves the logs of senders named by a certificate name's alias under their own name, and they do not count toward that host's **Last seen** or keep its Quiet Source alert rules quiet. Multiline entries, such as tracebacks, are put together per certificate name, so lines from two senders behind one address never join each other's entries. In Settings > Sources each certificate name has its own **Last seen**, from whatever address its sender used, and a host alias named by certificate names only is watched by Quiet Source alert rules and counted by the Home Assistant source sensors like any other. Plain UDP and TCP, and TLS without a client CA, are named by address and `HOSTNAME` as before.

## rsyslog (8.2108 or later)

```text
action(type="omfwd" target="logshed.lan" port="6514" protocol="tcp"
       TCP_Framing="octet-counted"
       StreamDriver="ossl" StreamDriverMode="1"
       StreamDriverAuthMode="x509/name" StreamDriverPermittedPeers="logshed.lan"
       StreamDriver.CAFile="/etc/rsyslog.d/logshed-ca.pem"
       queue.type="LinkedList" queue.size="10000" action.resumeRetryCount="-1")
```

Install the TLS driver first (`rsyslog-openssl` on Debian and Ubuntu, `rsyslog-openssl` or `rsyslog-gnutls` on Fedora; with GnuTLS write `StreamDriver="gtls"`). For a client certificate add `StreamDriver.CertFile="/etc/rsyslog.d/sender.pem"` and `StreamDriver.KeyFile="/etc/rsyslog.d/sender-key.pem"`. `StreamDriverPermittedPeers` must match a name in LogShed's certificate.

## syslog-ng

```text
destination d_logshed_tls {
    syslog("logshed.lan" port(6514) transport("tls")
        tls(ca-file("/etc/syslog-ng/logshed-ca.pem") peer-verify(required-trusted))
    );
};

log {
    source(s_src);
    destination(d_logshed_tls);
};
```

The `syslog()` driver sends RFC 5424 messages with octet-counted framing. For a client certificate add `cert-file("/etc/syslog-ng/sender.pem") key-file("/etc/syslog-ng/sender-key.pem")` inside `tls(...)`.

## OPNsense

Under **System > Trust > Authorities**, import LogShed's CA certificate (and, for client certificates, import the sender certificate and key under **System > Trust > Certificates**). Then, in **System > Settings > Logging > Targets**, add a target with **Transport** `TLS4` (or `TLS6`), the LogShed host name and port `6514`; with `SYSLOG_TLS_CLIENT_CA_FILE` set, also pick the sender certificate under **Certificate**. The host name must match LogShed's certificate.

## With TLS_HYBRID_ONLY

With [`TLS_HYBRID_ONLY=true`](../configuration/security.md#hybrid-only-key-exchange), the listener takes only TLS 1.3 with the hybrid post-quantum key exchange X25519MLKEM768, so each sender's TLS library must have it: OpenSSL 3.5 or later (rsyslog's `ossl` driver, syslog-ng and OPNsense link OpenSSL) or GnuTLS 3.8.9 or later. Older senders are refused, and the warning in LogShed's log names the setting.
