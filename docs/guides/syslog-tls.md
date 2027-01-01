# Syslog over TLS

Plain syslog can be read by anyone on the network path, and anything that can reach the port can send. If logs come from a VPS, another site or a VLAN you do not trust, LogShed can also receive syslog over TLS (RFC 5425), normally on port 6514. It is off until you give it a certificate and key, and plain syslog keeps working beside it.

## Turning it on

You need a name or address that your senders use to reach LogShed, and a certificate for it. The steps below make your own certificate authority (CA): a certificate that vouches for other certificates. Your senders get a copy of it (`ca.pem`), and then trust the certificate you give LogShed (`syslog.pem`). A certificate from a public CA works too: see [Let's Encrypt](#lets-encrypt-certbot).

1. Make the CA and LogShed's certificate. Run these commands in a new folder on a Linux computer (or in WSL on Windows), not on the LogShed host. Replace `logshed.lan` and `192.168.1.20` with the name and address your senders use:

   ```bash
   openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes -days 1825 \
     -keyout ca-key.pem -out ca.pem -subj "/CN=LogShed syslog CA" -addext "keyUsage=critical,keyCertSign,cRLSign"
   openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
     -keyout syslog-key.pem -out syslog.csr -subj "/CN=logshed.lan"
   printf 'subjectAltName=DNS:logshed.lan,IP:192.168.1.20\nextendedKeyUsage=serverAuth\n' > syslog.ext
   openssl x509 -req -in syslog.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 \
     -out syslog.pem -extfile syslog.ext
   ```

   Keep the folder: you need it to renew the certificate. Keep `ca-key.pem` private and off the LogShed host: whoever has it can make certificates your senders trust.

2. Copy `syslog.pem` and `syslog-key.pem` into a `certs` folder in LogShed's data folder, so the container sees them in `/data/certs/`. LogShed must be able to read them as the user set in `PUID`; it takes ownership of everything under `/data` at start.

3. Add the port and the two variables to `docker-compose.yml`:

   ```yaml
   services:
     logshed:
       ports:
         - "6514:6514/tcp"
       environment:
         - SYSLOG_TLS_CERT_FILE=/data/certs/syslog.pem
         - SYSLOG_TLS_KEY_FILE=/data/certs/syslog-key.pem
   ```

   On Unraid, fill in the advanced **Syslog over TLS (TCP)** port and add the two variables with **Add another Path, Port, Variable, Label or Device**. To listen on another port, set [`SYSLOG_TLS_PORT`](../configuration/syslog.md#syslog-listener).

4. Recreate the container with `docker compose up -d` (**Apply** on Unraid). LogShed's log says `Started Syslog TLS server on 0.0.0.0:6514 ...`, and the **Ingestion health** panel (select the rate in the navbar) has a **Syslog TLS** row with the port and the expiry date.

5. Copy `ca.pem` to each sender and set it up: [rsyslog](#rsyslog-82108-or-later), [syslog-ng](#syslog-ng) or [OPNsense](#opnsense). Its logs then appear in the **Console**.

As set up here, anyone who can reach port 6514 can still send logs. To accept only your own senders, see [Who can send](#who-can-send).

## rsyslog (8.2108 or later)

Install the TLS driver: `rsyslog-openssl` on Debian and Ubuntu, `rsyslog-openssl` or `rsyslog-gnutls` on Fedora. Then add this to a file in `/etc/rsyslog.d/` and restart rsyslog:

```text
action(type="omfwd" target="logshed.lan" port="6514" protocol="tcp"
       TCP_Framing="octet-counted"
       StreamDriver="ossl" StreamDriverMode="1"
       StreamDriverAuthMode="x509/name" StreamDriverPermittedPeers="logshed.lan"
       StreamDriver.CAFile="/etc/rsyslog.d/logshed-ca.pem"
       queue.type="LinkedList" queue.size="10000"
       queue.timeoutEnqueue="0" action.resumeRetryCount="-1")
```

`StreamDriver.CAFile` is your `ca.pem`. `StreamDriverPermittedPeers` must match a name in LogShed's certificate. With GnuTLS, write `StreamDriver="gtls"`. The last two lines keep up to 10,000 logs waiting in memory while LogShed cannot be reached. After that, new logs for LogShed are dropped, so that the server's own logs carry on.

If LogShed asks for a client certificate, add `StreamDriver.CertFile="/etc/rsyslog.d/sender.pem"` and `StreamDriver.KeyFile="/etc/rsyslog.d/sender-key.pem"`.

## syslog-ng

Add this to a file in `/etc/syslog-ng/conf.d/` and restart syslog-ng. `ca-file` is your `ca.pem`, and `s_src` must be the name of the source in your main `syslog-ng.conf` (`s_sys` on Fedora):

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

If LogShed asks for a client certificate, add `cert-file("/etc/syslog-ng/sender.pem") key-file("/etc/syslog-ng/sender-key.pem")` inside `tls(...)`.

## OPNsense

1. Under **System > Trust > Authorities**, import your `ca.pem`.
2. In **System > Settings > Logging**, on the **Remote** tab, add a destination with **Transport** **TLS(4)** (or **TLS(6)** for IPv6), LogShed's host name and port `6514`. The host name must match LogShed's certificate.
3. If LogShed asks for a client certificate, import the sender's certificate and key under **System > Trust > Certificates**, then pick it under **Certificate** in the destination.

## Who can send

TLS hides the logs on their way and proves to the sender that it is talking to LogShed. It does not check the sender: **anyone who can reach the port can send logs**, as with plain syslog. To accept only your own senders, give each one a certificate and tell LogShed to ask for it.

1. Make a certificate for each sender, in the folder with your CA. Put its own name in place of `vps1` everywhere, so that each sender has its own files:

   ```bash
   openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
     -keyout vps1-key.pem -out vps1.csr -subj "/CN=vps1"
   printf 'extendedKeyUsage=clientAuth\n' > sender.ext
   openssl x509 -req -in vps1.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 \
     -out vps1.pem -extfile sender.ext
   ```

2. Copy `vps1.pem` and `vps1-key.pem` to that sender as `sender.pem` and `sender-key.pem`, and add them to its configuration, as described for it above.
3. Copy `ca.pem` (not `ca-key.pem`) into `/data/certs/`, add this variable, and recreate the container:

   ```yaml
       environment:
         - SYSLOG_TLS_CLIENT_CA_FILE=/data/certs/ca.pem
   ```

LogShed now refuses any TLS sender without a certificate from that CA. The plain syslog port still accepts everyone, so do not expose it to networks you do not trust.

**To shut out one sender later**, block its address in your firewall, or make a new CA and give the other senders new certificates from it. LogShed does not read certificate revocation lists. A changed CA file applies to new connections only, so restart LogShed to cut off a sender that is already connected.

## Naming senders by their certificate

Once LogShed asks for client certificates, it names a sender by its certificate instead of the host name it reports, unless the sender's address has a host alias. A VPS or a router with a changing address then keeps its name. The name is the first DNS name in the certificate, or the `CN` (`vps1` above) if it has none.

To show another name, select **Add Host Alias** in **Settings > Sources**, then **Add Certificate Name**, and enter the certificate's name. An alias by certificate works from any address, and wins over an alias for the address.

- Give every sender its own certificate. Senders that share one also share a name.
- If another host in LogShed already uses the certificate's name, the logs are named as if there were no certificate. Add an alias to fix that.
- An alias by certificate applies to new logs only. Adding, renaming or deleting it does not rename logs you already have.

[Quiet source rules](../rules/quiet-and-rate-rules.md) work with these aliases as with any other.

## Certificate expiry and the health panel

LogShed checks the certificate files every 5 minutes and uses a renewed certificate for new connections without a restart. If the new files cannot be loaded, it keeps the previous certificate and tries again at every check.

The **Syslog TLS** row in the **Ingestion health** panel shows the state:

| What it says | What to do |
|---|---|
| `port 6514 · certificate expires 14 Mar 2027` | Nothing: all is well. |
| `certificate expires in 9 days` | Renew the certificate. This starts 14 days before it expires, or later for a certificate that lives less than six weeks. |
| `certificate expired on 14 Mar 2027` | Renew it now. Senders that check the certificate stop delivering. |
| `off: the certificate files could not be loaded` | Check the paths, and that the files are readable by `PUID`. The reason is shown below. |
| `off: its port could not be opened` | Another program uses the port. The reason is shown below. |
| `Renewed certificate files could not be loaded` below the date | The previous certificate is still in use. Fix the new files; a `chmod` can be enough. |

All but the first turn the navbar's dot amber. While the listener is off, LogShed tries again every 30 seconds, and plain syslog keeps working. A certificate problem never makes Docker restart the container.

**To get a notification** before senders stop delivering, add the **LogShed's Own Failures** preset (**Presets** on the Alert Rules tab). It covers an expiring certificate, a renewal that could not be loaded, and a listener that is still off after 5 minutes. To watch only the certificate, make a pattern rule on host `127.0.0.1` that matches `Syslog TLS certificate expire`, with a cooldown of a day.

### Renew the certificates you made

The certificates for LogShed and for the senders last 825 days when you make them with the commands on this page, and the CA lasts five years.

- **LogShed's certificate:** run the last `openssl x509` command of [step 1](#turning-it-on) again in the same folder, and copy the new `syslog.pem` over the old one. LogShed uses it within 5 minutes.
- **The senders' certificates:** LogShed does not warn you about these, so note their date. Run the last command under [Who can send](#who-can-send) again with that sender's name, copy the new certificate over its `sender.pem`, and restart its syslog service. If you no longer have its `.csr` file, run all the commands there again and replace the key too. On OPNsense, import the new certificate and key, and pick them in the destination.
- **The CA:** LogShed does not warn you about this one either. Before its five years are over, make a new CA and new certificates with all the commands on this page, and give every sender the new `ca.pem`.

## A sender cannot connect

LogShed logs a warning with the sender's address and the reason when a TLS connection fails, at most once a minute for each address. The usual causes:

- The sender does not trust LogShed's certificate: it has the wrong `ca.pem`, or it connects to a name that is not in the certificate.
- The sender has no client certificate, or one from another CA, while `SYSLOG_TLS_CLIENT_CA_FILE` is set.
- The sender uses plain syslog on the TLS port.
- [`TLS_HYBRID_ONLY`](#with-tls_hybrid_only) is on and the sender's TLS library is too old.

If there is no warning at all, the sender most likely does not reach the port: check the port mapping and firewalls. A sender that hangs up during the handshake leaves no warning either, so look at its own log too. TLS connections also count toward the same [connection limits](syslog.md#udp-or-tcp-syslog) as plain TCP.

## Certificate files in the container

If your certificates are renewed by another program, mount their folder instead of copying files into `/data/certs/`:

- **Mount the folder, not single files.** With `-v /host/certs:/certs:ro`, point the variables at the files inside `/certs`. A single mounted file keeps its old content after a renewal until LogShed restarts.
- **Mount it read-only and outside `/data`.** At every start, LogShed changes the owner of everything under `/data` to `PUID`. A shared folder mounted there could stop working for your other services.

### Let's Encrypt (Certbot)

Certbot's private keys can be read only by root, and LogShed does not run as root, so mounting `/etc/letsencrypt` fails with a permission error. Use a deploy hook that copies the two files after each renewal.

Create the folder with `sudo mkdir -p /srv/logshed/certs`, and add `- /srv/logshed/certs:/certs:ro` under `volumes:` in `docker-compose.yml`. Then save this as `/etc/letsencrypt/renewal-hooks/deploy/logshed.sh` and make it executable:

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

Replace `1000` with your `PUID` and `PGID`, and set the two variables to `/certs/syslog.pem` and `/certs/syslog-key.pem`. Use `fullchain.pem`, not `cert.pem`, so senders get the whole certificate chain. For the first copy, run the script once by hand with your certificate's name:

```bash
sudo RENEWED_LINEAGE=/etc/letsencrypt/live/logshed.example.com /etc/letsencrypt/renewal-hooks/deploy/logshed.sh
```

### Which key type to use

Use P-384, as in the commands above, or RSA-3072. After the NSA's December 2026 advisory, P-256 and Ed25519 keys are no longer recommended and may be forgeable. LogShed still accepts them and notes it in its log at start. Certbot makes P-256 keys by default: add `--key-type ecdsa --elliptic-curve secp384r1` to get P-384.

P-384 and RSA-3072 are good for some years, not for ever: [NIST's schedule](https://csrc.nist.gov/projects/crypto-transitions/timelines) advises against them after 2028 and no longer allows them after 2032, when post-quantum keys should have replaced them. P-256 and Ed25519 are already advised against, and no longer allowed after 2027. These dates are rules for the US government and a guide for everyone else.

## With TLS_HYBRID_ONLY

If you set [`TLS_HYBRID_ONLY=true`](../configuration/security.md#hybrid-only-key-exchange), every sender needs a TLS library with the post-quantum key exchange X25519MLKEM768: OpenSSL 3.5 or later (used by rsyslog's `ossl` driver, syslog-ng and OPNsense), or GnuTLS 3.8.9 or later. LogShed refuses older senders, and the warning in its log names the setting.
