# app/core/pricing.py

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_CATALOG_PATH = Path(__file__).resolve().parent / "pricing_catalog.json"


def _load_catalog(path: Path = _CATALOG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _build_pricing_config(catalog: dict) -> dict:
    """Build the legacy per-token PRICING_CONFIG from the JSON catalog.

    Prices in the catalog are per-million tokens; this converts them to
    per-token prices to match the historical ``PRICING_CONFIG`` shape.
    Providers with ``"default": null`` have no fallback price, so models not
    explicitly listed are unpriced (``cost_known=False``) rather than silently
    billed at $0.
    """
    config: dict = {}
    for provider, data in catalog.get("providers", {}).items():
        model_prices: dict = {}
        default = data.get("default")
        for model, price_data in (data.get("models") or {}).items():
            model_prices[model] = {
                "prompt": price_data["prompt_per_million"] / 1_000_000,
                "completion": price_data["completion_per_million"] / 1_000_000,
            }
        if default:
            model_prices["default"] = {
                "prompt": default["prompt_per_million"] / 1_000_000,
                "completion": default["completion_per_million"] / 1_000_000,
            }
        config[provider] = model_prices
    return config


_catalog = _load_catalog()
PRICING_CONFIG = _build_pricing_config(_catalog)
PROVIDER_ALIASES: dict[str, str] = _catalog.get("provider_aliases", {})

# Apply provider aliases so lookups work under both accepted spellings
# (gemini/google-genai, anthropic/claude).
for _alias, _target in PROVIDER_ALIASES.items():
    if _target in PRICING_CONFIG:
        PRICING_CONFIG[_alias] = PRICING_CONFIG[_target]


def reload_pricing_catalog() -> None:
    """Re-load ``pricing_catalog.json`` from disk.

    Allows an operator to re-price models without a code change or restart.
    """
    global PRICING_CONFIG, PROVIDER_ALIASES, _catalog
    _catalog = _load_catalog()
    PRICING_CONFIG = _build_pricing_config(_catalog)
    PROVIDER_ALIASES = _catalog.get("provider_aliases", {})
    for _alias, _target in PROVIDER_ALIASES.items():
        if _target in PRICING_CONFIG:
            PRICING_CONFIG[_alias] = PRICING_CONFIG[_target]


def _resolve_provider(provider: str) -> str:
    return PROVIDER_ALIASES.get(provider.strip().lower(), provider.strip().lower())


# Upstream prompt-cache multipliers applied to the provider's input price.
# These are *provider-native* cache rates, orthogonal to Echo Gate's semantic
# cache: OpenAI implicit caching bills cache reads at 0.5x, Anthropic charges
# 0.1x for cache reads and 1.25x for cache writes, and Gemini implicit caching
# bills cache reads at 0.25x.
_CACHE_MULTIPLIERS_RAW = _catalog.get("cache_token_multipliers", {})
CACHE_TOKEN_MULTIPLIERS: dict[str, tuple[float, float]] = {}
for _provider, _mult in _CACHE_MULTIPLIERS_RAW.items():
    CACHE_TOKEN_MULTIPLIERS[_provider] = (_mult["read"], _mult["write"])
_DEFAULT_MULT = _catalog.get(
    "cache_token_multiplier_default", {"read": 1.0, "write": 1.0}
)
DEFAULT_CACHE_TOKEN_MULTIPLIERS = (_DEFAULT_MULT["read"], _DEFAULT_MULT["write"])


def get_cache_token_multipliers(provider: str) -> tuple[float, float]:
    """Return ``(cache_read_multiplier, cache_write_multiplier)`` for a provider."""
    return CACHE_TOKEN_MULTIPLIERS.get(
        provider.lower(), DEFAULT_CACHE_TOKEN_MULTIPLIERS
    )


def get_model_price_info(provider: str, model: str) -> tuple[float, float, bool]:
    """Return ``(prompt_price_per_token, completion_price_per_token, cost_known)``.

    ``cost_known`` is ``False`` when neither the model nor its provider defines
    a price, so callers can surface an "unpriced" bucket instead of billing at
    $0.
    """
    provider_prices = PRICING_CONFIG.get(_resolve_provider(provider), {})
    if not provider_prices:
        return 0.0, 0.0, False

    model_prices = provider_prices.get(model)
    if model_prices:
        return model_prices["prompt"], model_prices["completion"], True

    default = provider_prices.get("default")
    if default:
        return default["prompt"], default["completion"], True

    return 0.0, 0.0, False


def get_model_prices(provider: str, model: str) -> tuple[float, float]:
    """Return ``(prompt_price_per_token, completion_price_per_token)``.

    Backward-compatible: unpriced models return ``(0.0, 0.0)``. Use
    :func:`get_model_price_info` when the ``cost_known`` distinction matters.
    """
    prompt, completion, _ = get_model_price_info(provider, model)
    return prompt, completion


def calculate_cost(
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float:
    """Price a completion, including provider-native prompt-cache discounts.

    ``prompt_tokens`` is total input (cached portions included). Non-cached
    input is billed at the normal prompt rate, cache reads at the provider's
    read multiplier, and cache writes at its write multiplier.
    """
    prompt_price, completion_price = get_model_prices(provider, model)
    read_multiplier, write_multiplier = get_cache_token_multipliers(provider)

    non_cached = max(prompt_tokens - cache_read_tokens - cache_creation_tokens, 0)
    input_cost = (
        non_cached * prompt_price
        + cache_read_tokens * prompt_price * read_multiplier
        + cache_creation_tokens * prompt_price * write_multiplier
    )
    return input_cost + completion_tokens * completion_price
