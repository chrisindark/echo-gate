"""Provider dispatch façade for every supported upstream LLM.

Each upstream lives in its own adapter module under
``app.modules.llm.providers`` (``openai``, ``groq``, ``openrouter``, ``ollama``,
``gemini``, ``claude``, ``mock``). This module keeps only what is genuinely
cross-provider: credential/client construction and the ``service_name`` →
adapter dispatch used by ``LlmRouterService``.

Provider-specific behaviour must be added to the owning adapter, not here.
"""

import logging
from collections.abc import AsyncIterator

from fastapi import HTTPException
from google import genai

from app.core.config import config
from app.core.logger import log_latency
from app.modules.chat.chat_schema import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
)
from app.modules.llm.providers.claude import ClaudeProvider
from app.modules.llm.providers.gemini import GeminiProvider
from app.modules.llm.providers.groq import GroqProvider
from app.modules.llm.providers.mock import MockProvider
from app.modules.llm.providers.ollama import OllamaProvider
from app.modules.llm.providers.openai import OpenAIProvider
from app.modules.llm.providers.openrouter import OpenRouterProvider

logger = logging.getLogger(__name__)


class LlmProviderService(
    OpenAIProvider,
    GroqProvider,
    OpenRouterProvider,
    OllamaProvider,
    GeminiProvider,
    ClaudeProvider,
    MockProvider,
):
    """Facade over the per-provider adapters, keyed by ``service_name``."""

    def __init__(self) -> None:
        self.openai_api_key: str | None = config.OPENAI_API_KEY
        self.openai_base_url: str = config.OPENAI_BASE_URL

        self.gemini_api_key: str | None = config.GEMINI_API_KEY
        self.ollama_base_url: str = config.OLLAMA_URL

        self.groq_api_key: str | None = config.GROQ_API_KEY
        self.groq_base_url: str = config.GROQ_BASE_URL

        self.openrouter_api_key: str | None = config.OPENROUTER_API_KEY
        self.openrouter_base_url: str = config.OPENROUTER_BASE_URL

        self.claude_api_key: str | None = config.CLAUDE_API_KEY
        self.claude_base_url: str = config.CLAUDE_BASE_URL

        self.gemini_client = None
        if genai and self.gemini_api_key:
            self.gemini_client = genai.Client(api_key=self.gemini_api_key)

    def service_availability(
        self,
        tenant_id: str | None = None,
        byok_service=None,
    ) -> dict[str, bool]:
        """Map every dispatchable service to whether this deployment can call it.

        Availability means *configured*: a provider with no credential (or no
        base URL) can never succeed, while a configured one may still fail and
        is handled by the router's retry, fallback, and circuit-breaker paths.
        This is deliberately not a health probe — model discovery must stay
        fast and must not depend on upstream uptime.

        A tenant with an active BYOK credential for a provider makes that
        provider available even when no platform credential is configured.
        Lookup failures are fail-open here (model listing only).
        """
        availability = {
            "openai": bool(self.openai_api_key),
            "groq": bool(self.groq_api_key),
            "openrouter": bool(self.openrouter_api_key),
            "ollama": bool(self.ollama_base_url),
            # "gemini" and "google-genai" are the same upstream under two names.
            "gemini": bool(self.gemini_api_key),
            "google-genai": bool(self.gemini_api_key),
            # "claude" and "anthropic" are the same upstream under two names.
            "claude": bool(self.claude_api_key),
            "anthropic": bool(self.claude_api_key),
            "mock": True,
        }
        if tenant_id and byok_service is not None:
            for service_name in (
                "openai",
                "groq",
                "openrouter",
                "gemini",
                "claude",
            ):
                if availability.get(service_name):
                    continue
                try:
                    if byok_service.has_active_for_call(tenant_id, service_name):
                        availability[service_name] = True
                        if service_name == "gemini":
                            availability["google-genai"] = True
                        elif service_name == "claude":
                            availability["anthropic"] = True
                except Exception:
                    logger.warning(
                        "BYOK availability lookup failed for %s (ignored)",
                        service_name,
                        exc_info=True,
                    )
        return availability

    @log_latency()
    async def generate_completion(
        self,
        request: ChatCompletionRequest,
        service_name: str | None = None,
        provider_api_key: str | None = None,
    ) -> ChatCompletionResponse:
        service = (
            service_name or request.service_name or config.DEFAULT_LLM_SERVICE
        ).lower()

        def call(method):
            # Keep the original single-argument call for platform credentials.
            if provider_api_key is None:
                return method(request)
            return method(request, provider_api_key)

        if service in ["gemini", "google-genai"]:
            return await call(self.generate_gemini_completion)
        elif service == "openai":
            return await call(self.generate_openai_completion)
        elif service == "groq":
            return await call(self.generate_groq_completion)
        elif service == "openrouter":
            return await call(self.generate_openrouter_completion)
        elif service == "ollama":
            return await call(self.generate_ollama_completion)
        elif service in ["claude", "anthropic"]:
            return await call(self.generate_claude_completion)
        elif service == "mock":
            return self.generate_mock_response(request)
        else:
            logger.error(f"Unsupported LLM service: {service}")
            raise HTTPException(
                status_code=400, detail=f"Unsupported LLM service: {service}"
            )

    async def generate_stream(
        self,
        request: ChatCompletionRequest,
        service_name: str | None = None,
        provider_api_key: str | None = None,
    ) -> AsyncIterator[ChatCompletionChunk]:
        service = (
            service_name or request.service_name or config.DEFAULT_LLM_SERVICE
        ).lower()

        def call(method):
            if provider_api_key is None:
                return method(request)
            return method(request, provider_api_key)

        if service in ["gemini", "google-genai"]:
            async for chunk in call(self.generate_gemini_stream):
                yield chunk
        elif service == "openai":
            async for chunk in call(self.generate_openai_stream):
                yield chunk
        elif service == "groq":
            async for chunk in call(self.generate_groq_stream):
                yield chunk
        elif service == "openrouter":
            async for chunk in call(self.generate_openrouter_stream):
                yield chunk
        elif service == "ollama":
            async for chunk in call(self.generate_ollama_stream):
                yield chunk
        elif service in ["claude", "anthropic"]:
            async for chunk in call(self.generate_claude_stream):
                yield chunk
        elif service == "mock":
            async for chunk in self.generate_mock_stream(request):
                yield chunk
        else:
            logger.error(f"Unsupported LLM service: {service}")
            raise HTTPException(
                status_code=400, detail=f"Unsupported LLM service: {service}"
            )
