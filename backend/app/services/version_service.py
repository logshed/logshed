"""
GHCR version checker service for LogShed.
Queries GitHub Container Registry for available image tags, filters for stable releases,
and checks if a newer version is available.
"""

import logging
import os
import time
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import parse_bool
from app.core.tls_policy import with_hybrid_only_hint
from app.version import APP_VERSION, SemVer, is_newer_stable_version, parse_semver

logger = logging.getLogger(__name__)

# In-memory cache configuration (1 hour TTL)
_CACHE_TTL_SECONDS = 3600
_MIN_QUERY_INTERVAL_SECONDS = 60.0
_cached_version_info: Optional[Dict[str, Any]] = None
_cached_at: float = 0.0
_last_live_query_at: float = 0.0
# Result of the last failed GHCR check when no successful result is cached yet. It is served
# until the minimum query interval has passed, so an unreachable registry is not retried on
# every request.
_failed_check_info: Optional[Dict[str, Any]] = None

# Target GHCR repository (lowercase required for GHCR token service)
DEFAULT_IMAGE_REPO = os.environ.get("LOGSHED_IMAGE_REPO", "logshed/logshed").lower()


def is_deprecated_image_repo(repo: str = DEFAULT_IMAGE_REPO) -> bool:
    """Return True if image repository points to deprecated personal namespace."""
    return repo.lower().startswith("benhornertech/")


if is_deprecated_image_repo(DEFAULT_IMAGE_REPO):
    logger.warning(
        "LogShed container repository 'ghcr.io/%s' is deprecated. "
        "Please update your container configuration to 'ghcr.io/logshed/logshed'.",
        DEFAULT_IMAGE_REPO,
    )


def clear_version_cache() -> None:
    """Clear in-memory cached version check data (useful in testing or manual invalidation)."""
    global _cached_version_info, _cached_at, _last_live_query_at, _failed_check_info
    _cached_version_info = None
    _cached_at = 0.0
    _last_live_query_at = 0.0
    _failed_check_info = None



def _extract_latest_stable_version(tags: List[str]) -> Optional[str]:
    """
    Given a list of tag strings from GHCR, find the highest stable semantic version.
    Excludes pre-release tags (beta, rc, etc.) and non-semver tags (latest, branches).
    """
    stable_versions: List[tuple[SemVer, str]] = []
    for tag in tags:
        parsed = parse_semver(tag)
        if parsed and parsed.is_stable():
            stable_versions.append((parsed, tag))

    if not stable_versions:
        return None

    # Sort using SemVer comparison
    stable_versions.sort(
        key=lambda item: (item[0].major, item[0].minor, item[0].patch),
        reverse=True,
    )
    return stable_versions[0][1]


async def fetch_ghcr_tags(image_repo: str = DEFAULT_IMAGE_REPO) -> List[str]:
    """
    Fetch all tags for a public GHCR repository using the anonymous OCI registry protocol.
    """
    async with httpx.AsyncClient(timeout=5.0) as client:
        # Step 1: Obtain anonymous pull token
        token_url = f"https://ghcr.io/token?service=ghcr.io&scope=repository:{image_repo}:pull"
        try:
            token_res = await client.get(token_url)
            token_res.raise_for_status()
        except Exception as exc:
            exc.ghcr_step = "token request"  # type: ignore[attr-defined]
            raise
        token_data = token_res.json()
        token = token_data.get("token")
        if not token:
            logger.warning("No token returned by GHCR token endpoint.")
            return []

        # Step 2: List repository tags
        tags_url = f"https://ghcr.io/v2/{image_repo}/tags/list"
        headers = {"Authorization": f"Bearer {token}"}
        try:
            tags_res = await client.get(tags_url, headers=headers)
            tags_res.raise_for_status()
        except Exception as exc:
            exc.ghcr_step = "tag list request"  # type: ignore[attr-defined]
            raise
        tags_data = tags_res.json()
        return tags_data.get("tags", [])


def _is_update_check_enabled_in_db(conn) -> bool:
    """Check if update checks are enabled in SQLite system_settings table."""
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM system_settings WHERE key = 'check_for_updates'")
    row = cursor.fetchone()
    if row is None:
        return True
    return parse_bool(row[0], True)


async def check_for_updates(
    force_refresh: bool = False,
    image_repo: str = DEFAULT_IMAGE_REPO,
) -> Dict[str, Any]:
    """
    Check if a newer stable version is available on GHCR.
    Respects the check_for_updates system setting.
    Caches results in memory for 1 hour. Fails gracefully on network or registry errors.
    At most one live GHCR query runs per minimum interval, whether the last one succeeded,
    failed or is still running.
    """
    global _cached_version_info, _cached_at, _last_live_query_at, _failed_check_info

    now = time.time()
    repo_deprecated = is_deprecated_image_repo(image_repo)

    is_enabled = True
    try:
        from app.api.deps import run_db_query
        is_enabled = await run_db_query(_is_update_check_enabled_in_db)
    except Exception as e:
        logger.warning(f"Could not read the update check setting, checking anyway: {e}")

    if not is_enabled:
        return {
            "current_version": APP_VERSION,
            "latest_version": None,
            "update_available": False,
            "check_enabled": False,
            "checked_at": now,
            "repo_deprecated": repo_deprecated,
        }

    if not force_refresh and _cached_version_info and (now - _cached_at < _CACHE_TTL_SECONDS):
        return _cached_version_info

    # Enforce minimum interval between live GHCR queries to prevent socket exhaustion and rate limiting.
    # This also holds when the last query failed (negative cache) or is still in flight.
    if now - _last_live_query_at < _MIN_QUERY_INTERVAL_SECONDS:
        return _cached_version_info or _failed_check_info or _unavailable_result(now, repo_deprecated)

    _last_live_query_at = now

    try:
        # If the container repo is deprecated, query the official logshed/logshed repository for releases
        query_repo = "logshed/logshed" if repo_deprecated else image_repo
        tags = await fetch_ghcr_tags(image_repo=query_repo)
        latest_stable = _extract_latest_stable_version(tags)

        update_available = False
        if latest_stable:
            update_available = is_newer_stable_version(latest_stable, APP_VERSION)

        result = {
            "current_version": APP_VERSION,
            "latest_version": latest_stable,
            "update_available": update_available,
            "check_enabled": True,
            "checked_at": now,
            "repo_deprecated": repo_deprecated,
        }

        _cached_version_info = result
        _cached_at = now
        _failed_check_info = None
        return result

    except Exception as exc:
        step = getattr(exc, "ghcr_step", "update check")
        logger.warning(
            with_hybrid_only_hint(f"Failed to check GHCR for updates ({step}): {type(exc).__name__}: {exc}", exc)
        )
        # The attempt time is kept in _last_live_query_at, so the next live query waits for the interval
        if _cached_version_info:
            # Return stale cache if available
            return _cached_version_info

        # Graceful fallback when unreachable, cached as a negative result
        _failed_check_info = _unavailable_result(now, repo_deprecated)
        return _failed_check_info


def _unavailable_result(now: float, repo_deprecated: bool) -> Dict[str, Any]:
    """Result used when no successful GHCR check is available."""
    return {
        "current_version": APP_VERSION,
        "latest_version": None,
        "update_available": False,
        "check_enabled": True,
        "checked_at": now,
        "repo_deprecated": repo_deprecated,
    }

