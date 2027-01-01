# Behind a reverse proxy

How to run LogShed behind a reverse proxy such as nginx, Caddy or Traefik: tell LogShed the proxy's address, check that it works, and fix the usual problems.

A reverse proxy passes requests on, so LogShed sees the proxy's address instead of the visitor's. The proxy reports the visitor's address in a header called `X-Forwarded-For`, and whether they used HTTPS in `X-Forwarded-Proto`. Anyone can send these headers, so LogShed believes them only from the addresses you list.

## Tell LogShed the proxy's address

Set `TRUSTED_PROXIES` to the address your proxy connects from, usually its container IP. You can set it in the Compose file, or in **Settings > Security > Network & Reverse Proxy**:

```yaml
- TRUSTED_PROXIES=172.18.0.5
```

To find the address, run this with your proxy container's name:

```bash
docker inspect -f '{{range $name, $net := .NetworkSettings.Networks}}{{$name}} {{$net.IPAddress}}{{"\n"}}{{end}}' <PROXY_CONTAINER>
```

It prints each Docker network the proxy is in, with its address there. Use the address on the network it shares with LogShed. If the proxy runs on another machine, use that machine's address instead. Docker can give the container another address when it is recreated. To prevent that, give the network a `subnet` and the proxy a fixed `ipv4_address` in the Compose file.

> [!WARNING]
> List only the proxies themselves, not a range that your visitors' own addresses are in. LogShed skips every trusted address when it looks for the visitor's, so a visitor inside the range can send a made-up one and get past the login limit. **Trust Docker Bridge Networks** (`TRUST_DOCKER_PROXIES`) covers all of `172.16.0.0/12`: do not use it if your network is in that range.

Two setups need more:

- **Your Docker network has IPv6:** since 2.0.0 the web port listens on IPv6 too, so the proxy may connect over it. List both addresses, for example `TRUSTED_PROXIES=172.18.0.5,fd00:5e7:1::5`.
- **The proxy shares LogShed's network:** a sidecar in the same network, or a proxy or tunnel on the host with `network_mode: host`, connects from loopback (`127.0.0.1` or `::1`, the machine's address for itself). Loopback is trusted only when you list it: `TRUSTED_PROXIES=127.0.0.1,::1`.

> [!WARNING]
> List loopback only if that proxy adds the client's address to `X-Forwarded-For` (as nginx's `$proxy_add_x_forwarded_for` does) or replaces the header. If it passes the client's own header on unchanged, anyone can send a different address with each attempt and get past the login limit.

## Check that it works

To check the setting, [send a test log](../guides/http-ingest.md#send-your-first-log) from another computer. In the command, put your proxy's address, such as `https://logshed.example.com`, in place of `http://<LOGSHED_IP>:8080`, and leave out `source_alias`. In the **Console**, the log's source should be that computer's address, or the name you gave it. If it is the proxy's address instead, put that address in `TRUSTED_PROXIES`.

If it is an address ending in `.1` that belongs to neither, it is probably a Docker network's gateway. **Do not list a gateway:** other visitors can arrive from it too, and could then fake their address. Put the proxy and LogShed on the same Docker network, and let the proxy connect to LogShed by its container name.

With the proxy in `TRUSTED_PROXIES`, LogShed sees each visitor's own address, which the login limit uses. That address is also the default source address of logs sent to the HTTP ingest API.

## Session cookies

With the `Secure` flag, browsers send the session cookie over HTTPS only. While `COOKIE_SECURE` is empty, the **Force Secure Session Cookies** switch decides:

- **Off** (the default): the cookie gets the flag when LogShed knows that the sign-in came over HTTPS. Behind a proxy in `TRUSTED_PROXIES`, it knows this from the header `X-Forwarded-Proto: https`. After a single sign-on, an `https` App URL is enough.
- **On:** the cookie always gets the flag.

If the proxy does not send `X-Forwarded-Proto`, set `COOKIE_SECURE=true`, or turn on **Force Secure Session Cookies**. Browsers then keep the session only over HTTPS, so signing in at a plain `http://` address stops working.

## If the Console keeps reconnecting

If the Console reloads its list about every 40 seconds, the proxy is holding back the live stream. Turn off buffering and compression for `text/event-stream` responses. LogShed already sends `X-Accel-Buffering: no`, which tells nginx not to buffer them.

The proxy does not need to compress LogShed's web files: they are sent compressed already. API responses are not.

## If an iPhone hangs after being locked

If reloading LogShed on an iPhone hangs for up to a minute after the phone was locked, turn off HTTP/3 (QUIC) for LogShed's host in the proxy. iOS drops the HTTP/3 connection when the phone locks, and the browser keeps trying it after unlock. HTTP/2 reconnects at once.

Also have the host send `Alt-Svc: clear`, or phones that were offered HTTP/3 keep using it until the proxy's offer expires (a day on NPMplus). In NPMplus, add this to the host's Advanced tab:

```nginx
add_header Alt-Svc 'clear' always;
```

Some proxies, NPMplus among them, still answer HTTP/3 on port 443 for every host while any one host has it on.

## TLS keys for the reverse proxy

This is optional hardening. Your proxy's certificate and key exchange are what protect the web login. After the December 2026 NSA advisory, prefer an RSA-3072 or P-384 certificate to P-256 (the default in Caddy and certbot), and offer hybrid key exchange. [Which key type to use](../guides/syslog-tls.md#which-key-type-to-use) says how long each key type is expected to last. For each proxy:

- **Caddy:** `tls { key_type p384 }` in the site block (or `rsa4096`). Caddy built with Go 1.24 or later offers X25519MLKEM768 by default.
- **nginx:** `certbot --key-type ecdsa --elliptic-curve secp384r1` (or `--key-type rsa --rsa-key-size 3072`), and `ssl_ecdh_curve X25519MLKEM768:X25519;` with OpenSSL 3.5 or later (`X25519MLKEM768` alone refuses browsers without it).
- **Traefik:** `keyType: EC384` (or `RSA4096`) under the ACME resolver, and `curvePreferences: [X25519MLKEM768, X25519]` in the TLS options (Traefik 3.4 or later, built with Go 1.24).
