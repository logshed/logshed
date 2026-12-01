"""
The AI providers LogShed can call: one entry per provider.

Everything that differs between providers as data lives here (label, client, whether a key is
needed, default model, a fixed API address). LogShed has two clients: the OpenAI-compatible one,
which every provider but Anthropic uses (Gemini at its OpenAI-compatible address), and Anthropic's
own. The code each client needs (requests, streaming, model discovery) lives in
`services/ai_engine.py`, keyed by the entry's `sdk`. The web UI keeps the
same list in `frontend/src/utils/aiProviders.ts`, and `test_frontend_limits.py` keeps the two
in step.
"""

from dataclasses import dataclass
from typing import Literal, Optional


@dataclass(frozen=True)
class AiProvider:
    id: str
    label: str
    # Which client makes the calls
    sdk: Literal["openai", "anthropic"]
    # False for servers that may run without a key (a local model server, for example)
    needs_api_key: bool
    # The model used when none is chosen
    default_model: str
    # The provider's own API address, used whatever base URL is stored. None: the SDK's default,
    # or the stored base URL for servers the user names (OpenAI-Compatible).
    base_url: Optional[str] = None
    # The longest answer (reasoning included) a request asks for, or None for the provider's own
    # limit. OpenRouter needs one: without it, it reserves the model's longest possible answer
    # (65,536 tokens and more) against the key's credit and refuses a request a low-credit key
    # cannot cover (402).
    max_tokens: Optional[int] = None


AI_PROVIDERS: dict[str, AiProvider] = {
    p.id: p
    for p in (
        AiProvider(
            id="gemini",
            label="Google Gemini",
            sdk="openai",
            needs_api_key=True,
            default_model="gemini-3.7-flash",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        ),
        AiProvider(id="openai", label="OpenAI", sdk="openai", needs_api_key=True, default_model="gpt-6.1-sol"),
        AiProvider(id="anthropic", label="Anthropic Claude", sdk="anthropic", needs_api_key=True, default_model="claude-sonnet-5-5"),
        AiProvider(id="openai_compatible", label="OpenAI-Compatible", sdk="openai", needs_api_key=False, default_model="llama3.2"),
        AiProvider(
            id="openrouter",
            label="OpenRouter",
            sdk="openai",
            needs_api_key=True,
            default_model="google/gemini-3.7-flash",
            base_url="https://openrouter.ai/api/v1",
            max_tokens=16_000,
        ),
    )
}

# The provider used when none was ever saved
DEFAULT_AI_PROVIDER = "gemini"
# The default model for a provider name that is not in the registry
UNKNOWN_PROVIDER_DEFAULT_MODEL = AI_PROVIDERS["openai_compatible"].default_model


def get_ai_provider(provider_id: Optional[str]) -> Optional[AiProvider]:
    """The registry entry for a provider id (any case), or None for an unknown id."""
    return AI_PROVIDERS.get((provider_id or "").lower())


def normalize_provider_id(provider_id: Optional[str]) -> str:
    """A provider id as stored and compared: lower case, the default provider when empty."""
    return (provider_id or DEFAULT_AI_PROVIDER).lower()


def default_model_for(provider_id: str) -> str:
    """The model a provider uses when none is chosen."""
    entry = get_ai_provider(provider_id)
    return entry.default_model if entry else UNKNOWN_PROVIDER_DEFAULT_MODEL


def provider_needs_api_key(provider_id: str) -> bool:
    """Whether calls to this provider need an API key. Unknown ids count as needing one."""
    entry = get_ai_provider(provider_id)
    return entry.needs_api_key if entry else True


def provider_has_fixed_base_url(provider_id: str) -> bool:
    """Whether the provider is always called at its own address, so no base URL is stored for it."""
    entry = get_ai_provider(provider_id)
    return bool(entry and entry.base_url)


def provider_base_url(provider_id: str, stored_base_url: Optional[str]) -> Optional[str]:
    """
    The base URL calls to a provider go to: its fixed address when it has one, so a stored key is
    never sent elsewhere, otherwise the stored base URL (None when unset).
    """
    entry = get_ai_provider(provider_id)
    if entry and entry.base_url:
        return entry.base_url
    return stored_base_url or None


def stored_provider_setting(
    settings: dict[str, str], provider: str, name: str, active_provider: Optional[str] = None
) -> str:
    """
    A provider's stored value for `name` (`ai_api_key`, `ai_model` or `ai_base_url`): its own `<name>_<provider>` key, or for the active provider the
    single `<name>` key that LogShed versions before per-provider settings used. "" when unset.
    """
    active = active_provider if active_provider is not None else normalize_provider_id(settings.get("ai_provider"))
    value = settings.get(f"{name}_{provider}")
    if not value and provider == active:
        value = settings.get(name)
    return value or ""
