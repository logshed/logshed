"""
Live checks against the real AI providers (e2e: they spend the developer's money; see AGENTS.md,
"Paid API Calls and Secrets"). Each test skips without its key. Model lists are free; each analysis
is one small request.
"""
import logging
import os
import time
from pathlib import Path

import pytest

from app.core.ai_providers import provider_base_url
from app.services.ai_engine import execute_ai_analysis, execute_ai_follow_up, fetch_available_models

pytestmark = pytest.mark.e2e

LOG_LINE = "2026-11-16T10:00:00Z nas-01 smartd: Device /dev/sda, 8 Currently unreadable (pending) sectors"


def load_env_keys():
    keys = {}
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                keys[k.strip()] = v.strip().strip("'\"")
    for k in ("OPENAI_API_KEY", "GEMINI_API_KEY", "CLAUDE_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_KEY"):
        if k in os.environ:
            keys[k] = os.environ[k]
    return keys


def _key(provider: str) -> str:
    keys = load_env_keys()
    names = {
        "anthropic": ("CLAUDE_API_KEY", "ANTHROPIC_API_KEY"),
        "gemini": ("GEMINI_API_KEY",),
        "openai": ("OPENAI_API_KEY",),
        "openrouter": ("OPENROUTER_KEY",),
    }[provider]
    key = next((keys[n] for n in names if keys.get(n)), "")
    if not key:
        pytest.skip(f"{names[0]} not configured in .env or environment")
    return key


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["anthropic", "gemini", "openai", "openrouter"])
async def test_live_model_list(provider):
    """Each provider's list holds its chat models, read through LogShed's client for it."""
    models = await fetch_available_models(provider, api_key=_key(provider))
    print(f"\n--- {provider}: {len(models)} models ---")
    for m in models[:15]:
        print(f"  + {m['id']} ({m['name']})")
    assert models
    assert all(set(m) == {"id", "name", "description", "is_deprecated"} for m in models)
    if provider == "gemini":
        assert all("gemini" in m["id"] and not m["id"].startswith("models/") for m in models)
    if provider == "openrouter":
        assert not any(m["id"].endswith(":batch") for m in models)


async def _analysis(provider: str, model: str, caplog) -> tuple:
    started = time.monotonic()
    with caplog.at_level(logging.INFO, logger="app.services.ai_engine"):
        result = await execute_ai_analysis(
            provider=provider,
            model=model,
            api_key=_key(provider),
            base_url=provider_base_url(provider, None),
            source_alias="nas-01",
            app_name="smartd",
            redacted_logs=LOG_LINE,
            log_count=1,
            timeout=120,
        )
    seconds = time.monotonic() - started
    retries = [r.getMessage() for r in caplog.records if "refused reasoning_effort" in r.getMessage()]
    print(
        f"\n{provider} {model}: {seconds:.1f} s, in {result.tokens_in}, out {result.tokens_out}, "
        f"thinking {result.tokens_thoughts}, retries {retries}: {result.summary[:160]!r}"
    )
    return result, retries


@pytest.mark.asyncio
# One analysis per paid provider on its default model, and an OpenRouter free model (2026-12-21, no end
# date). The low reasoning effort is sent to every OpenAI-style model; a model that refuses it is
# asked again without it, which the log records.
@pytest.mark.parametrize(
    "provider, model",
    [
        ("gemini", "gemini-3.7-flash"),
        ("openai", "gpt-6.1-sol"),
        ("anthropic", "claude-sonnet-5-5"),
        ("openrouter", "nvidia/nemotron-3.5-super-vl:free"),
    ],
)
async def test_live_analysis(provider, model, caplog):
    result, _retries = await _analysis(provider, model, caplog)
    assert result.summary.strip()
    # The answer leaves room for the whole diagnosis, the last section included
    assert result.remediation.strip()
    assert result.model_used == model


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider, model",
    [("gemini", "gemini-3.7-flash"), ("openrouter", "nvidia/nemotron-3.5-super-vl:free")],
)
async def test_live_follow_up_streams(provider, model):
    """A follow-up question streams its answer."""
    deltas: list[str] = []

    async def on_progress(event):
        if event.get("stage") == "delta":
            deltas.append(event["content"])

    reply, tokens_in, tokens_out, _thoughts, _used, model_used = await execute_ai_follow_up(
        provider=provider,
        model=model,
        api_key=_key(provider),
        base_url=provider_base_url(provider, None),
        messages=[
            {"role": "user", "content": LOG_LINE},
            {"role": "assistant", "content": "## Summary\nThe disk /dev/sda has unreadable sectors."},
            {"role": "user", "content": "Which one command shows the disk's SMART attributes? Answer in one line."},
        ],
        timeout=120,
        on_progress=on_progress,
    )
    print(f"\n{provider} follow-up: in {tokens_in}, out {tokens_out}, {len(deltas)} chunks: {reply[:160]!r}")
    assert reply.strip() and len(deltas) >= 1
    assert model_used == model
