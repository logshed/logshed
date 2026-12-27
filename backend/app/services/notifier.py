"""
Notification delivery service for LogShed.

Integrates with Apprise to provide universal webhook and alert notifications
across 80+ platforms (Discord, Gotify, Telegram, Ntfy, Pushover, Slack, Email, etc.).
Handles URL encryption at rest via LogShed master encryption key, token masking,
test deliveries, and asynchronous dispatch using asyncio.to_thread.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import logging
import re
import socket
from typing import Optional, Tuple, Union
import urllib.parse

import apprise
from apprise.attachment.http import AttachHTTP

from app.core.net_guard import (
    CLOUD_METADATA,
    LINK_LOCAL,
    LOOPBACK,
    NOTIFICATION_TARGETS,
    PRIVATE,
    blocked_address_class,
    notification_policy,
)
from app.core.security import MASKED_SECRET, decrypt_value, encrypt_value
from app.core.tls_policy import capture_thread_warnings, notification_hybrid_only_hint

logger = logging.getLogger(__name__)

# The logger Apprise reports failed deliveries on (as log lines, not exceptions)
APPRISE_LOGGER = "apprise"

# Dedicated notification worker pool
_notification_executor: ThreadPoolExecutor = ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="logshed-notifier",
)


def get_notification_executor() -> ThreadPoolExecutor:
    """Return the dedicated notification ThreadPoolExecutor instance."""
    global _notification_executor
    if _notification_executor is None or getattr(_notification_executor, "_shutdown", False):
        _notification_executor = ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="logshed-notifier",
        )
    return _notification_executor


def shutdown_notifier_executor(wait: bool = True) -> None:
    """Terminate the dedicated notification ThreadPoolExecutor gracefully."""
    global _notification_executor
    if _notification_executor is not None:
        _notification_executor.shutdown(wait=wait)


_BLOCKED_PORTS = NOTIFICATION_TARGETS.blocked_ports
_DANGEROUS_SCHEMES = {"file", "attach"}
_BLOCKED_ADDRESS_MESSAGES = {
    CLOUD_METADATA: "Target IP {ip} is a blocked cloud metadata service address.",
    LINK_LOCAL: "Target IP {ip} is within blocked link-local and cloud metadata ranges (169.254.0.0/16, fe80::/10).",
    LOOPBACK: "Target IP {ip} is within blocked container loopback ranges (127.0.0.0/8, ::1).",
    PRIVATE: "Target IP {ip} is within private network ranges and private targets are disabled.",
}


def _safe_port(parsed: urllib.parse.SplitResult) -> Optional[int]:
    """
    Return the numeric port of a parsed URL, or None when the netloc segment after
    ':' is not an integer. Apprise URLs such as tgram://<bot_id>:<bot_token>/<chat_id>
    carry a token where urllib expects a port, and SplitResult.port raises ValueError.
    """
    try:
        return parsed.port
    except ValueError:
        return None


def _check_ip_address_safety(
    ip_addr: Union[ipaddress.IPv4Address, ipaddress.IPv6Address],
    allow_private: bool,
) -> Tuple[bool, Optional[str]]:
    """Check an IP address against the notification policy (net_guard): metadata, link-local, loopback, private."""
    address_class = blocked_address_class(ip_addr, notification_policy(allow_private))
    if address_class is None:
        return True, None
    return False, _BLOCKED_ADDRESS_MESSAGES[address_class].format(ip=ip_addr)


def mask_notification_url(raw_url: str) -> str:
    """
    Mask sensitive secrets, tokens, and passwords in a notification URL for safe client display.

    Uses Apprise's native privacy mode if parseable, with fallback redaction
    and credential scrubbing for arbitrary URLs.
    """
    if not raw_url:
        return ""

    stripped = raw_url.strip()
    try:
        ap_obj = apprise.Apprise()
        if ap_obj.add(stripped):
            masked_urls = [server.url(privacy=True) for server in ap_obj]
            if masked_urls:
                clean_url = masked_urls[0].split("/?")[0] if "/?" in masked_urls[0] else masked_urls[0].split("?")[0]
                return clean_url
    except Exception as e:
        logger.debug(f"Apprise privacy mask fallback: {e}")

    try:
        parsed = urllib.parse.urlsplit(stripped)
        if parsed.scheme:
            netloc = parsed.netloc
            if "@" in netloc:
                _, host_part = netloc.rsplit("@", 1)
                netloc = f"***:***@{host_part}"
            if parsed.path and parsed.path != "/":
                return f"{parsed.scheme}://{netloc}/********"
            elif "/" in stripped.split("://", 1)[-1]:
                return f"{parsed.scheme}://{netloc}/********"
            return f"{parsed.scheme}://{netloc}"
    except Exception as e:
        logger.debug(f"urlsplit mask fallback: {e}")

    if "://" in stripped:
        scheme, remainder = stripped.split("://", 1)
        if "/" in remainder:
            host_part, _ = remainder.split("/", 1)
            if "@" in host_part:
                _, h = host_part.rsplit("@", 1)
                host_part = f"***:***@{h}"
            return f"{scheme}://{host_part}/********"
        if "@" in remainder:
            _, h = remainder.rsplit("@", 1)
            remainder = f"***:***@{h}"
        return f"{scheme}://{remainder}"
    return MASKED_SECRET


def validate_notification_url(url: str) -> Tuple[bool, Optional[str]]:
    """
    Validate that a notification URL is supported, syntax-valid according to Apprise,
    and adheres to SSRF protection policies.

    Returns:
        (is_valid, error_message)
    """
    if not url or not url.strip():
        return False, "Notification URL cannot be empty."

    trimmed = url.strip()

    # 1. Scheme checks (disallow dangerous schemes like file:// and attach://)
    try:
        parsed = urllib.parse.urlsplit(trimmed)
    except Exception as exc:
        return False, f"Invalid notification URL syntax: {exc}"

    scheme = (parsed.scheme or "").lower()
    if scheme in _DANGEROUS_SCHEMES or trimmed.lower().startswith(("file://", "attach://", "file:", "attach:")):
        return False, f"Scheme '{scheme}' is not allowed for notification targets."

    # 2. Port checks on URL (standard Docker daemon ports 2375, 2376)
    url_port = _safe_port(parsed)
    if url_port in _BLOCKED_PORTS:
        return False, f"Port {url_port} is blocked to protect container control sockets."

    # 3. Hostname loopback checks
    hostname = (parsed.hostname or "").strip()
    clean_host = hostname.lower().rstrip(".")
    if clean_host == "localhost" or clean_host.endswith(".localhost"):
        return False, "Container loopback target 'localhost' is not allowed."

    # 4. Apprise syntax validation
    try:
        ap_obj = apprise.Apprise()
        added = ap_obj.add(trimmed)
        if not added:
            if scheme in ("http", "https"):
                # Links that Apprise knows, such as a Discord webhook's, were added above
                webhook_scheme = "jsons" if scheme == "https" else "json"
                return False, (
                    f"LogShed does not know the service at this {scheme}:// address. "
                    f"For a plain webhook, write {webhook_scheme}:// instead of {scheme}://."
                )
            return False, "Unsupported notification URL schema or invalid format."
    except Exception as exc:
        return False, f"Invalid notification URL: {exc}"

    # Verify server ports on configured Apprise plugin instances
    for server in ap_obj:
        server_port = getattr(server, "port", None)
        if server_port in _BLOCKED_PORTS:
            return False, f"Port {server_port} is blocked to protect container control sockets."

    # 5. Dynamic configuration for private notification targets
    from app.core.config import get_cached_setting
    allow_private = bool(get_cached_setting("allow_private_notification_targets", True))

    # 6. Verify destination IPs against blocked ranges
    hosts_to_verify: list[str] = []
    if hostname:
        clean_ip_str = hostname.strip("[]")
        try:
            ipaddress.ip_address(clean_ip_str)
            hosts_to_verify.append(hostname)
        except ValueError:
            pass

    # Hosts of fixed-endpoint plugins. Many such plugins keep a token or ID in the URL host (for
    # example Discord webhook IDs), but some switch to a self-hosted mode and post to that host
    # (for example notica://host/token). These hosts are checked when they look like a network
    # host, and an unresolvable one is not an error.
    fixed_plugin_hosts: list[str] = []
    has_non_host_plugin = False

    for server in ap_obj:
        shost = getattr(server, "host", None)
        shost = shost.strip() if isinstance(shost, str) else None

        # If the plugin uses a fixed public cloud endpoint, verify that endpoint host
        cloud_url = getattr(server, "notify_url", None)
        if (
            isinstance(cloud_url, str)
            and (cloud_url.startswith("http://") or cloud_url.startswith("https://"))
            and "{host}" not in cloud_url
        ):
            cloud_host = urllib.parse.urlsplit(cloud_url).hostname
            if cloud_host and cloud_host not in hosts_to_verify:
                hosts_to_verify.append(cloud_host)
            if shost and _looks_like_network_host(shost) and shost not in fixed_plugin_hosts:
                fixed_plugin_hosts.append(shost)
            continue

        # Nostr puts the secret key in server.host; its destinations are server.relays (checked below).
        if getattr(server, "secure_protocol", None) == "nostr" or isinstance(
            getattr(server, "relays", None), (list, tuple)
        ):
            has_non_host_plugin = True
            continue

        # Some services have an address without a host. ntfy://topic goes to ntfy.sh, and Apprise leaves
        # its host empty. Slack's address never holds a host, so what stands in its place is a token,
        # which need not resolve. A self-hosted name must: a mistyped one would lose alerts later.
        templates = [str(template) for template in getattr(server, "templates", None) or ()]
        takes_a_host = any("{host}" in template for template in templates)
        if templates and (not takes_a_host or (not shost and any("{host}" not in t for t in templates))):
            has_non_host_plugin = True
            if shost and _looks_like_network_host(shost) and shost not in fixed_plugin_hosts:
                fixed_plugin_hosts.append(shost)
            continue

        if shost and shost not in hosts_to_verify:
            hosts_to_verify.append(shost)

    if not hosts_to_verify and not has_non_host_plugin and hostname:
        hosts_to_verify.append(hostname)

    # Hosts a plugin connects to besides its main one, written in the URL: the email smtp= server and
    # the Nostr relay= list. A name that does not resolve passes (it cannot be reached).
    for host_target in _extra_destination_hosts(ap_obj):
        if host_target in hosts_to_verify:
            continue
        is_safe, err = _check_host_target(host_target, allow_private, require_resolution=False)
        if not is_safe:
            return False, err

    for host_target in fixed_plugin_hosts:
        if host_target in hosts_to_verify:
            continue
        is_safe, err = _check_host_target(host_target, allow_private, require_resolution=False)
        if not is_safe:
            return False, err

    for host_target in hosts_to_verify:
        is_safe, err = _check_host_target(host_target, allow_private, require_resolution=True)
        if not is_safe:
            return False, err

    return True, None


def _extra_destination_hosts(ap_obj: apprise.Apprise) -> list[str]:
    """
    Hosts of each server's smtp_host and relays (Apprise attributes) and of the files it fetches (such
    as Firebase's keyfile= with a web address), in order, without repeats.
    """
    hosts: list[str] = []
    for server in ap_obj:
        candidates: list[str] = []
        smtp_host = getattr(server, "smtp_host", None)
        if isinstance(smtp_host, str) and smtp_host.strip():
            candidates.append(smtp_host.strip())
        relays = getattr(server, "relays", None)
        urls = [str(relay) for relay in relays] if isinstance(relays, (list, tuple)) else []
        for value in vars(server).values():
            if isinstance(value, apprise.AppriseAttachment):
                urls.extend(file.url() for file in value if isinstance(file, AttachHTTP))
        for url in urls:
            try:
                url_host = urllib.parse.urlsplit(url).hostname
            except ValueError:
                url_host = None
            if url_host:
                candidates.append(url_host)
        for host in candidates:
            if host not in hosts:
                hosts.append(host)
    return hosts


def _looks_like_network_host(host: str) -> bool:
    """True for an IP literal, localhost or a dotted name with letters; False for bare tokens and IDs."""
    clean = host.lower().rstrip(".").strip("[]")
    if not clean:
        return False
    if clean == "localhost" or clean.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(clean)
        return True
    except ValueError:
        pass
    return "." in clean and any(ch.isalpha() for ch in clean)


def _check_host_target(
    host_target: str,
    allow_private: bool,
    require_resolution: bool,
) -> Tuple[bool, Optional[str]]:
    """
    Check one destination host (IP literal or resolved name) against the blocked ranges.
    With require_resolution False, a name that does not resolve passes (it cannot be reached).
    """
    clean_target = host_target.lower().rstrip(".").strip("[]")
    if clean_target == "localhost" or clean_target.endswith(".localhost"):
        return False, f"Container loopback target '{host_target}' is not allowed."

    try:
        ip_obj = ipaddress.ip_address(clean_target)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        return _check_ip_address_safety(ip_obj, allow_private)

    # Hostname is not an IP literal; resolve via socket.getaddrinfo
    unresolvable_msg = (
        f"Unable to resolve destination hostname '{host_target}'"
        if _looks_like_network_host(host_target)
        else "Unable to resolve destination hostname."
    )
    try:
        addr_info = socket.getaddrinfo(clean_target, None)
    except (socket.gaierror, socket.herror, OSError, Exception) as dns_err:
        if _looks_like_network_host(host_target):
            logger.debug(f"Could not resolve host '{host_target}' during validation: {dns_err}")
        else:
            logger.debug(f"Could not resolve destination host during validation: {dns_err}")
        if not require_resolution:
            return True, None
        return False, unresolvable_msg
    if not addr_info:
        if not require_resolution:
            return True, None
        return False, unresolvable_msg
    for addr in addr_info:
        resolved_ip_str = addr[4][0]
        try:
            resolved_ip = ipaddress.ip_address(resolved_ip_str.strip("[]"))
        except ValueError:
            continue
        is_safe, err = _check_ip_address_safety(resolved_ip, allow_private)
        if not is_safe:
            return False, err
    return True, None


def encrypt_channel_url(url: str) -> str:
    """Encrypt a plaintext notification URL for persistent storage in SQLite."""
    return encrypt_value(url.strip())


def decrypt_channel_url(encrypted_url: str) -> str:
    """Decrypt a stored ciphertext notification URL into plaintext."""
    return decrypt_value(encrypted_url)


def _clean_pushover_message(msg: str) -> str:
    """
    Remove unsupported container tags and redundant line break tags to ensure Pushover
    clients render single-line spacing without blank newline gaps in the app,
    while preserving newline characters so lock screen notifications retain line breaks.
    """
    if not msg:
        return msg

    # Convert headers <h1..6>...</h1..6> to <b>...</b>
    cleaned = re.sub(r"<h[1-6]>(.*?)</h[1-6]>", r"<b>\1</b>\n", msg)

    # Convert <li> to bullet points with single newline
    cleaned = re.sub(r"\s*<li>(.*?)</li>\s*", r"• \1\n", cleaned)

    # Remove container block tags: <ul>, </ul>, <ol>, </ol>, <p>, </p>
    cleaned = re.sub(r"</?(?:ul|ol|p)[^>]*>", "", cleaned)

    # Replace <br />\n, <br>\n, or standalone <br />, <br> with \n
    cleaned = re.sub(r"<br\s*/?>\s*", "\n", cleaned)

    # Collapse 3 or more consecutive newlines down to 2
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)

    return cleaned.strip()


# Discord's message flag SUPPRESS_EMBEDS: no link previews under the message
_DISCORD_SUPPRESS_EMBEDS = 1 << 2


def _configure_apprise_servers(ap_obj: apprise.Apprise, ai_text: bool = False) -> None:
    """
    Ensure rich formatting (HTML/Markdown) is enabled on notification services
    that support it (such as Pushover, Discord, Gotify, Ntfy) when not explicitly set in the URL.
    For Pushover, enables HTML formatting so bold labels and paragraphs render natively
    rather than showing unrendered raw markdown asterisks, and strips redundant newline gaps.
    With ai_text (the body holds an AI answer), link previews are turned off where Apprise has a
    switch for them, so a link the answer carries is not fetched without a click: Discord (unless
    the URL picks format=markdown, which sends embeds the flag would hide) and Telegram.
    """
    for server in ap_obj:
        cls_name = server.__class__.__name__
        if cls_name == "NotifyPushover":
            if server.notify_format == apprise.NotifyFormat.TEXT:
                server.notify_format = apprise.NotifyFormat.HTML
            orig_send = server._send

            def _wrapped_pushover_send(payload, *args, _orig=orig_send, **kwargs):
                if (
                    isinstance(payload, dict)
                    and payload.get("html") == 1
                    and not payload.get("encrypted")
                    and "message" in payload
                ):
                    payload["message"] = _clean_pushover_message(payload["message"])
                return _orig(payload, *args, **kwargs)

            server._send = _wrapped_pushover_send
        elif cls_name in ("NotifyDiscord", "NotifyNtfy", "NotifyGotify"):
            if server.notify_format == apprise.NotifyFormat.TEXT:
                server.notify_format = apprise.NotifyFormat.MARKDOWN
            if (
                ai_text
                and cls_name == "NotifyDiscord"
                and getattr(server, "_format_override", None) != apprise.NotifyFormat.MARKDOWN
            ):
                server.flags = (server.flags or 0) | _DISCORD_SUPPRESS_EMBEDS
        elif cls_name == "NotifyTelegram" and ai_text:
            server.preview = False


def _new_dispatch_apprise() -> apprise.Apprise:
    """
    Apprise instance for a send or a channel test. HTTP redirects are not followed, because where
    they lead is not checked: a destination that redirects fails unless its URL adds redirect=yes.
    """
    return apprise.Apprise(asset=apprise.AppriseAsset(http_redirects=False))


# ---------------------------------------------------------------------------
# Log scrubbing for Apprise errors
# ---------------------------------------------------------------------------

_URL_IN_TEXT_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")
# urllib3 and requests errors name the request path without the scheme ("with url: /path?query")
_URL_PATH_IN_TEXT_RE = re.compile(r"(\burl: )\S+", re.IGNORECASE)


def _scrub_error_text(exc: BaseException) -> str:
    """Exception text safe to log: URLs masked, request paths hidden, secrets redacted."""
    from app.core.redactor import redact

    text = f"{type(exc).__name__}: {exc}"
    text = _URL_IN_TEXT_RE.sub(lambda m: mask_notification_url(m.group(0)), text)
    text = _URL_PATH_IN_TEXT_RE.sub(r"\1/********", text)
    return redact(text)


def _sync_send_notification(
    urls: list[str],
    title: str,
    body: str,
    body_format: str = apprise.NotifyFormat.MARKDOWN,
    ai_text: bool = False,
) -> bool:
    """
    Synchronous Apprise dispatch function executed in a worker thread via asyncio.to_thread.
    Passes body_format (defaults to NotifyFormat.MARKDOWN) so services like Pushover, Slack,
    Discord, and Telegram receive rich formatted text (HTML/Markdown) rather than raw text.
    """
    if not urls:
        logger.debug("No notification URLs provided to dispatch.")
        return False

    # Enforce current security policies at dispatch time
    safe_urls: list[str] = []
    for u in urls:
        is_valid, err = validate_notification_url(u)
        if is_valid:
            safe_urls.append(u)
        else:
            logger.warning(
                f"Skipping notification URL '{mask_notification_url(u)}' at dispatch time: {err}"
            )

    if not safe_urls:
        logger.warning("No notification URLs passed security validation at dispatch time.")
        return False

    try:
        ap_obj = _new_dispatch_apprise()
        for u in safe_urls:
            ap_obj.add(u)
        _configure_apprise_servers(ap_obj, ai_text=ai_text)

        with capture_thread_warnings(APPRISE_LOGGER) as apprise_warnings:
            success = ap_obj.notify(
                title=title,
                body=body,
                body_format=body_format,
            )
        hint = None if success else notification_hybrid_only_hint(apprise_warnings, len(safe_urls) > 1)
        if hint:
            logger.warning(f"Notification delivery failed. {hint}")
        return bool(success)
    except Exception as exc:
        logger.error(f"Failed to dispatch notification: {_scrub_error_text(exc)}")
        return False


def _sync_test_channel(
    url: str,
    title: str,
    body: str,
    body_format: str = apprise.NotifyFormat.MARKDOWN,
) -> Tuple[bool, str]:
    """
    Synchronously test a single notification URL via Apprise in a worker thread.
    """
    # Enforce current security policies at dispatch time
    is_valid, err = validate_notification_url(url)
    if not is_valid:
        return False, err or "Invalid or disallowed notification URL."

    try:
        ap_obj = _new_dispatch_apprise()
        added = ap_obj.add(url.strip())
        if not added:
            return False, "Failed to set up notification target. Please check URL syntax."
        _configure_apprise_servers(ap_obj)

        with capture_thread_warnings(APPRISE_LOGGER) as apprise_warnings:
            success = ap_obj.notify(
                title=title,
                body=body,
                body_format=body_format,
            )
        if success:
            return True, "Notification sent successfully."
        hint = notification_hybrid_only_hint(apprise_warnings)
        if hint:
            return False, f"Notification test delivery failed due to a connection error. {hint}"
        return False, "Notification service rejected delivery. Please verify webhook credentials or token permissions."
    except Exception as exc:
        # No exc_info: the stored internal logs would include the raw traceback text
        logger.error(f"Notification delivery test failed: {_scrub_error_text(exc)}")
        return False, "Notification test delivery failed due to a connection or server error. Please verify host connectivity and credentials."




class NotifierService:
    """
    Notification service managing channel decryption, testing, and async dispatches.
    """

    def __init__(self, db_path=None):
        self._db_path = db_path

    async def test_channel(
        self,
        url: str,
        title: str = "LogShed Notification Test",
        body: str = "**LogShed Test:** Connection successful! LogShed is configured to send alerts to this channel.",
        body_format: str = apprise.NotifyFormat.MARKDOWN,
    ) -> Tuple[bool, str]:
        """
        Deliver an immediate test notification to verify connectivity.
        """
        # validate_notification_url resolves DNS, so it must not run on the event loop
        valid, err = await asyncio.to_thread(validate_notification_url, url)
        if not valid:
            return False, err or "Invalid notification URL."

        return await asyncio.to_thread(_sync_test_channel, url, title, body, body_format)

    async def send_notification(
        self,
        title: str,
        body: str,
        channel_id: Optional[int] = None,
        body_format: str = apprise.NotifyFormat.MARKDOWN,
        ai_text: bool = False,
    ) -> bool:
        """
        Dispatch a notification to enabled channels (or a specific channel ID). ai_text: the body
        holds an AI answer, so link previews are turned off where the service allows it.
        """
        from pathlib import Path
        from app.api.deps import run_db_query
        from app.core.config import get_db_path

        db_path = self._db_path or get_db_path()

        def _fetch_channel_urls(conn) -> list[str]:
            cur = conn.cursor()
            if channel_id is not None:
                cur.execute(
                    "SELECT url FROM notification_channels WHERE id = ? AND is_enabled = 1",
                    (channel_id,),
                )
            else:
                cur.execute(
                    "SELECT url FROM notification_channels WHERE is_enabled = 1"
                )
            rows = cur.fetchall()
            decrypted_urls = []
            for r in rows:
                encrypted_url = r["url"] if hasattr(r, "keys") else r[0]
                try:
                    plain_url = decrypt_channel_url(encrypted_url)
                    if plain_url:
                        decrypted_urls.append(plain_url)
                except Exception as e:
                    logger.error(f"Failed to decrypt notification channel URL: {e}")
            return decrypted_urls

        try:
            urls = await run_db_query(_fetch_channel_urls, custom_db_path=Path(db_path))
        except Exception as exc:
            logger.error(f"Error querying notification channels: {exc}")
            return False

        if not urls:
            logger.debug("No active notification channels found for dispatch.")
            return False

        loop = asyncio.get_running_loop()
        executor = _notification_executor if (_notification_executor is not None and not getattr(_notification_executor, "_shutdown", False)) else get_notification_executor()
        return await loop.run_in_executor(
            executor,
            _sync_send_notification,
            urls,
            title,
            body,
            body_format,
            ai_text,
        )

    def shutdown(self, wait: bool = True) -> None:
        """Terminate the notification worker pool gracefully."""
        shutdown_notifier_executor(wait=wait)


_notifier_instance: Optional[NotifierService] = None


def get_notifier() -> NotifierService:
    """Return the global NotifierService singleton instance."""
    global _notifier_instance
    if _notifier_instance is None:
        _notifier_instance = NotifierService()
    return _notifier_instance
