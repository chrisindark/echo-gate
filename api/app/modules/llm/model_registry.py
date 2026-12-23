import json
import logging
from dataclasses import dataclass

from app.core.config import config

logger = logging.getLogger(__name__)

_CLAUDE_MODELS: tuple[str, ...] = (
    # Claude 5.x
    "claude-fable-5-2",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    # Claude 4.6
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    # Claude 4.5
    "claude-opus-4-5-20251101",
    "claude-sonnet-4-5-20250929",
    "claude-haiku-4-5-20251001",
    # Claude 4.x
    "claude-opus-4-1-20250805",
    "claude-sonnet-4-20250514",
    "claude-opus-4-20250514",
    # Claude 3.x
    "claude-3-7-sonnet-20250219",
    "claude-3-5-sonnet-20241022",
    "claude-3-5-haiku-20241022",
    "claude-3-opus-20240229",
    "claude-3-haiku-20240307",
)

DEFAULT_ALLOWED_MODELS: dict[str, list[str]] = {
    "ollama": [
        "qwen3:8b",
        "qwen2.5:3b",
        "qwen2.5:1.5b",
        "qwen2.5-coder:14b",
        "qwen2.5-coder:7b",
        "qwen2.5-coder:3b",
        "qwen2.5-coder:1.5b",
    ],
    "gemini": [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-pro-preview",
        "gemini-3.1-pro",
        "gemini-3.1-flash-lite",
        "gemini-2.5-pro",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-2.0-flash-lite",
        "gemini-1.5-pro",
        "gemini-1.5-flash",
    ],
    "google-genai": [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-pro-preview",
        "gemini-3.1-pro",
        "gemini-3.1-flash-lite",
        "gemini-2.5-pro",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-2.0-flash-lite",
        "gemini-1.5-pro",
        "gemini-1.5-flash",
    ],
    "openai": [
        # GPT-6
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6.1-sol",
        "gpt-6-luna",
        # GPT-5.x
        "gpt-5.4",
        "gpt-5.4-mini",
        "gpt-5.4-nano",
        "gpt-5.2",
        "gpt-5",
        "gpt-5-mini",
        "gpt-5-nano",
        # GPT-4.1 & GPT-4o
        "gpt-4.1",
        "gpt-4.1-mini",
        "gpt-4.1-nano",
        "gpt-4o",
        "gpt-4o-mini",
        # Reasoning o-series
        "o3",
        "o4-mini",
        "o3-mini",
    ],
    # Free-tier Groq chat models (verified against GET /openai/v1/models).
    # Audio/TTS/guard models are intentionally excluded: they cannot serve chat.
    "groq": [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "openai/gpt-oss-safeguard-20b",
        "qwen/qwen3.8-27b",
        "allam-2-7b",
    ],
    # Free-tier OpenRouter text chat models (verified against /api/v1/models
    # where prompt and completion pricing are both $0). Audio-output models and
    # the tool-only ScaleDown endpoint are intentionally excluded.
    "openrouter": [
        "z-ai/glm-5.3:free",
        "~z-ai/glm-latest:free",
        "google/gemma-4-26b-a4b-it:free",
        "google/gemma-4-31b-it:free",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "nvidia/nemotron-3.5-lightning:free",
        "nvidia/nemotron-3.5-super-vl:free",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "prime-intellect/intellect-4:free",
        "particle-ai/particle-1:free",
        "recursive/flint-v1.1:free",
        "~recursive/flint-latest:free",
        "liquid/lfm-3-1.7b:free",
        "openrouter/free",
    ],
    "claude": list(_CLAUDE_MODELS),
    "anthropic": list(_CLAUDE_MODELS),
}

DEFAULT_MODEL_ALIASES: dict[str, list[dict[str, str]]] = {
    "fast": [
        {"service": "groq", "model": "openai/gpt-oss-20b"},
        {"service": "google-genai", "model": "gemini-3.1-flash-lite"},
        {"service": "openai", "model": "gpt-4o-mini"},
    ],
    # Free-first ordering: strongest free models across OpenRouter and Groq,
    # with paid cheap fallbacks only when free providers are unavailable.
    "cheap": [
        {"service": "openrouter", "model": "z-ai/glm-5.3:free"},
        {"service": "groq", "model": "openai/gpt-oss-120b"},
        {"service": "openrouter", "model": "nvidia/nemotron-3-ultra-550b-a55b:free"},
        {"service": "groq", "model": "openai/gpt-oss-20b"},
        {"service": "google-genai", "model": "gemini-3.1-flash-lite"},
        {"service": "openai", "model": "gpt-4o-mini"},
    ],
    "quality": [
        {"service": "claude", "model": "claude-3-7-sonnet-20250219"},
        {"service": "google-genai", "model": "gemini-3.8-flash"},
        {"service": "openai", "model": "gpt-4o-mini"},
    ],
}

DEFAULT_MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    # OpenAI
    "gpt-6.2-astra": 1_050_000,
    "gpt-6.2-sol": 1_050_000,
    "gpt-6.1-sol": 1_050_000,
    "gpt-6-luna": 1_050_000,
    "gpt-5.4": 1_050_000,
    "gpt-5.4-mini": 400_000,
    "gpt-5.4-nano": 400_000,
    "gpt-5.2": 400_000,
    "gpt-5": 400_000,
    "gpt-5-mini": 400_000,
    "gpt-5-nano": 400_000,
    "gpt-4.1": 1_047_576,
    "gpt-4.1-mini": 1_047_576,
    "gpt-4.1-nano": 1_047_576,
    "gpt-4o": 128_000,
    "gpt-4o-mini": 128_000,
    "o3": 200_000,
    "o4-mini": 200_000,
    "o3-mini": 200_000,
    # Gemini
    "gemini-3.8-flash": 1_048_576,
    "gemini-3.5-flash-lite": 1_048_576,
    "gemini-3.1-pro-preview": 1_048_576,
    "gemini-3.1-pro": 1_048_576,
    "gemini-3.1-flash-lite": 1_048_576,
    "gemini-2.5-pro": 2_097_152,
    "gemini-2.5-flash": 1_048_576,
    "gemini-2.5-flash-lite": 1_048_576,
    "gemini-2.0-flash": 1_048_576,
    "gemini-2.0-flash-lite": 1_048_576,
    "gemini-1.5-pro": 2_097_152,
    "gemini-1.5-flash": 1_048_576,
    # Claude / Anthropic
    "claude-fable-5-2": 1_000_000,
    "claude-opus-5-5": 1_000_000,
    "claude-sonnet-5-5": 1_000_000,
    "claude-haiku-5-5": 1_000_000,
    "claude-opus-4-6": 1_000_000,
    "claude-sonnet-4-6": 1_000_000,
    "claude-opus-4-5-20251101": 200_000,
    "claude-sonnet-4-5-20250929": 200_000,
    "claude-haiku-4-5-20251001": 200_000,
    "claude-opus-4-1-20250805": 200_000,
    "claude-sonnet-4-20250514": 200_000,
    "claude-opus-4-20250514": 200_000,
    "claude-3-7-sonnet-20250219": 200_000,
    "claude-3-5-sonnet-20241022": 200_000,
    "claude-3-5-haiku-20241022": 200_000,
    "claude-3-opus-20240229": 200_000,
    "claude-3-haiku-20240307": 200_000,
    # Groq / OpenRouter / Ollama
    "openai/gpt-oss-120b": 131_072,
    "openai/gpt-oss-20b": 131_072,
    "openai/gpt-oss-safeguard-20b": 131_072,
    "qwen/qwen3.8-27b": 131_072,
    "allam-2-7b": 4_096,
    "z-ai/glm-5.3:free": 1_048_576,
    "~z-ai/glm-latest:free": 1_048_576,
    "google/gemma-4-26b-a4b-it:free": 262_144,
    "google/gemma-4-31b-it:free": 262_144,
    "nvidia/nemotron-3-ultra-550b-a55b:free": 1_000_000,
    "nvidia/nemotron-3.5-lightning:free": 1_000_000,
    "nvidia/nemotron-3.5-super-vl:free": 1_000_000,
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": 256_000,
    "prime-intellect/intellect-4:free": 1_048_576,
    "particle-ai/particle-1:free": 1_048_576,
    "recursive/flint-v1.1:free": 262_144,
    "~recursive/flint-latest:free": 262_144,
    "liquid/lfm-3-1.7b:free": 262_144,
    "openrouter/free": 200_000,
    "qwen3:8b": 32_768,
    "qwen2.5-coder:14b": 32_768,
    "qwen2.5-coder:1.5b": 32_768,
    "qwen2.5-coder:3b": 32_768,
    "qwen2.5-coder:7b": 32_768,
}
DEFAULT_FALLBACK_CONTEXT_WINDOW = 32_768


@dataclass(frozen=True)
class ModelTarget:
    """Resolved candidate target containing provider and model name."""

    service: str
    model: str


class DynamicModelRegistry:
    """Dynamic, config-driven model registry and intelligent alias mapper.

    Allows runtime addition of allowed models and intelligent aliases without
    code deployment or gateway redeployment.
    """

    def __init__(self) -> None:
        self._models: dict[str, set[str]] = {}
        self._disabled_models: set[tuple[str, str]] = set()
        self._aliases: dict[str, list[ModelTarget]] = {}
        self.reload()

    def reload(self) -> None:
        """Reload models and aliases from defaults and environment config."""
        self._models = {
            svc: set(models) for svc, models in DEFAULT_ALLOWED_MODELS.items()
        }

        # Override/extend from ALLOWED_MODELS_JSON
        env_models = getattr(config, "ALLOWED_MODELS_JSON", None)
        if env_models:
            try:
                parsed = json.loads(env_models)
                if isinstance(parsed, dict):
                    for svc, models in parsed.items():
                        if isinstance(models, list):
                            self._models.setdefault(svc, set()).update(models)
            except Exception as e:
                logger.error("Failed to parse ALLOWED_MODELS_JSON: %s", e)

        # Load aliases
        self._aliases = {}
        for alias, targets in DEFAULT_MODEL_ALIASES.items():
            self._aliases[alias] = [
                ModelTarget(service=t["service"], model=t["model"]) for t in targets
            ]

        env_aliases = getattr(config, "MODEL_ALIASES_JSON", None)
        if env_aliases:
            try:
                parsed_aliases = json.loads(env_aliases)
                if isinstance(parsed_aliases, dict):
                    for alias, targets in parsed_aliases.items():
                        if isinstance(targets, list):
                            self._aliases[alias] = [
                                ModelTarget(
                                    service=t["service"],
                                    model=t["model"],
                                )
                                for t in targets
                                if isinstance(t, dict)
                                and "service" in t
                                and "model" in t
                            ]
            except Exception as e:
                logger.error("Failed to parse MODEL_ALIASES_JSON: %s", e)

        # Load context window overrides
        self._context_windows = dict(DEFAULT_MODEL_CONTEXT_WINDOWS)
        env_cw = getattr(config, "MODEL_CONTEXT_WINDOWS_JSON", None)
        if env_cw:
            try:
                parsed_cw = json.loads(env_cw)
                if isinstance(parsed_cw, dict):
                    for m, limit in parsed_cw.items():
                        try:
                            self._context_windows[m.strip().lower()] = int(limit)
                        except (TypeError, ValueError):
                            pass
            except Exception as e:
                logger.error("Failed to parse MODEL_CONTEXT_WINDOWS_JSON: %s", e)

    def get_allowed_models(self, service: str | None = None) -> list[str]:
        if service is None:
            all_models = set()
            for models in self._models.values():
                all_models.update(models)
            return sorted(all_models)
        normalized = service.strip().lower()
        return sorted(self._models.get(normalized, set()))

    def get_allowed_models_dict(self) -> dict[str, list[str]]:
        return {svc: sorted(models) for svc, models in self._models.items()}

    def register_model(self, service: str, model: str) -> None:
        normalized_svc = service.strip().lower()
        self._models.setdefault(normalized_svc, set()).add(model.strip())

    def unregister_model(self, service: str, model: str) -> None:
        normalized_svc = service.strip().lower()
        if normalized_svc in self._models:
            self._models[normalized_svc].discard(model.strip())

    def toggle_model(self, service: str, model: str, enabled: bool) -> None:
        pair = (service.strip().lower(), model.strip())
        if enabled:
            self._disabled_models.discard(pair)
        else:
            self._disabled_models.add(pair)

    def is_model_enabled(self, service: str, model: str) -> bool:
        pair = (service.strip().lower(), model.strip())
        return pair not in self._disabled_models

    def is_model_allowed(self, service: str, model: str) -> bool:
        normalized_svc = service.strip().lower()
        allowed = self._models.get(normalized_svc)
        if not allowed:
            return False
        return model in allowed and self.is_model_enabled(normalized_svc, model)

    def is_alias(self, name: str) -> bool:
        return name.strip().lower() in self._aliases

    def register_alias(self, alias: str, targets: list[dict[str, str]]) -> None:
        normalized = alias.strip().lower()
        self._aliases[normalized] = [
            ModelTarget(service=t["service"], model=t["model"]) for t in targets
        ]

    def get_alias_targets(self, alias: str) -> list[ModelTarget]:
        return self._aliases.get(alias.strip().lower(), [])

    def get_aliases(self) -> dict[str, list[ModelTarget]]:
        """Snapshot every alias and its ranked targets, sorted by alias.

        Returns copies so callers cannot mutate the registry's routing table.
        """
        return {
            alias: list(targets) for alias, targets in sorted(self._aliases.items())
        }

    def resolve_targets(
        self, service_name: str | None, model: str
    ) -> list[ModelTarget]:
        """Resolve a requested model or alias into a ranked list of candidate ModelTargets."""
        if self.is_alias(model):
            return self.get_alias_targets(model)

        svc = service_name or getattr(config, "DEFAULT_LLM_SERVICE", "google-genai")
        return [ModelTarget(service=svc, model=model)]

    def is_valid_request(self, service_name: str | None, model: str) -> bool:
        if self.is_alias(model):
            return True
        service = service_name or "ollama"
        allowed = self._models.get(service.strip().lower())
        if allowed is not None and model not in allowed:
            return False
        return True

    def get_service_for_model(self, model: str) -> str | None:
        """Find the service name that hosts a given model or alias."""
        norm_model = model.strip()
        if self.is_alias(norm_model):
            targets = self.get_alias_targets(norm_model)
            if targets:
                return targets[0].service
        preferred_order = [
            "claude",
            "anthropic",
            "google-genai",
            "gemini",
            "openai",
            "groq",
            "openrouter",
            "ollama",
        ]
        for svc in preferred_order:
            if svc in self._models and norm_model in self._models[svc]:
                return svc
        for svc, models in self._models.items():
            if norm_model in models:
                return svc
        return None

    def get_context_window(self, model: str) -> int:
        """Resolve maximum context window limit (in tokens) for a model or alias."""
        norm = model.strip().lower()
        if self.is_alias(norm):
            targets = self.get_alias_targets(norm)
            if targets:
                return self.get_context_window(targets[0].model)
        return self._context_windows.get(norm, DEFAULT_FALLBACK_CONTEXT_WINDOW)

    def register_context_window(self, model: str, context_window: int) -> None:
        """Register or override a context window limit at runtime."""
        self._context_windows[model.strip().lower()] = context_window


model_registry = DynamicModelRegistry()
