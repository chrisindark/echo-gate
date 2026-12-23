"""Shared header handling for the three completion surfaces.

``/chat/completions``, ``/messages``, and ``/conversations/{id}/chat`` all speak
the same internal request/response model, so caller-facing gateway headers must
mean the same thing on each. Keeping the parsing and stamping here prevents the
surfaces from drifting (one used to miss ``compress``, another never reported a
streaming cache hit).
"""

from __future__ import annotations

from fastapi import Request

from app.core.config import config
from app.core.constants import EchoGateHeaders
from app.core.routing_diagnostics import serialize_routing_diagnostics
from app.modules.prompt_optimization.prompt_optimization_schema import (
    PromptOptimizationConfig,
)

_TRUE_VALUES = frozenset({"true", "1", "yes", "on"})
_FALSE_VALUES = frozenset({"false", "0", "no", "off"})


def is_cache_hit(cache_info: object) -> bool:
    """Single definition of "this response was served from cache".

    Older cache paths set ``matched``; serving paths set ``cache_hit``. Both
    mean a hit for caller-facing status and degradation reporting.
    """
    if not isinstance(cache_info, dict):
        return False
    return bool(cache_info.get("cache_hit") or cache_info.get("matched"))


def parse_timeout_budget(http_request: Request) -> float | None:
    """Read the per-request upstream deadline, then the server-side default."""
    raw = http_request.headers.get(EchoGateHeaders.TIMEOUT_BUDGET_MS)
    if raw:
        try:
            return float(raw.strip())
        except ValueError:
            pass
    fallback = getattr(config, "DEFAULT_TIMEOUT_BUDGET_MS", 0)
    return float(fallback) if fallback and fallback > 0 else None


def apply_prompt_optimization_header(request, http_request: Request) -> None:
    """Apply the prompt-optimization directive header when the body is silent."""
    if getattr(request, "prompt_optimization", None) is not None:
        return
    opt_header = http_request.headers.get(
        EchoGateHeaders.PROMPT_OPTIMIZATION
    ) or http_request.headers.get("X-Prompt-Optimization")
    if not opt_header:
        return

    value = opt_header.strip().lower()
    turns_header = http_request.headers.get(
        EchoGateHeaders.PROMPT_OPTIMIZATION_CCR_TURNS
    )
    keep_last_n = (
        int(turns_header.strip())
        if turns_header and turns_header.strip().isdigit()
        else 5
    )

    if value in _TRUE_VALUES:
        request.prompt_optimization = PromptOptimizationConfig(
            enabled=True, ccr_keep_last_n_turns=keep_last_n
        )
    elif value in _FALSE_VALUES:
        request.prompt_optimization = PromptOptimizationConfig(enabled=False)
    else:
        strategies = [part.strip().lower() for part in value.split(",")]
        request.prompt_optimization = PromptOptimizationConfig(
            enabled=True,
            whitespace="whitespace" in strategies,
            session_dedup="session-dedup" in strategies,
            json_table="json-table" in strategies,
            ccr="ccr" in strategies,
            ccr_keep_last_n_turns=keep_last_n,
            headroom_trim="headroom-trim" in strategies or "headroom" in strategies,
            compress="compress" in strategies,
        )


def completion_headers(
    *,
    request,
    response,
    quota_status=None,
) -> dict[str, str]:
    """Gateway headers common to every completion response, streamed or not.

    ``response`` may be ``None`` (an empty stream): that still produces honest
    MISS/none defaults rather than omitting the headers.
    """
    headers: dict[str, str] = {}

    headers[EchoGateHeaders.GATEWAY_DEGRADATION] = (
        getattr(response, "_degradation_state", None) or "none"
    )

    if getattr(request, "cache_bypassed", False):
        headers[EchoGateHeaders.CACHE] = "BYPASS"
    elif is_cache_hit(getattr(response, "cache_info", None)):
        headers[EchoGateHeaders.CACHE] = "HIT"
    else:
        headers[EchoGateHeaders.CACHE] = "MISS"

    if getattr(request, "disable_log", False):
        headers[EchoGateHeaders.DISABLE_LOG] = "true"

    optimization = getattr(response, "_prompt_optimization_result", None)
    if optimization and getattr(optimization, "applied", False):
        headers[EchoGateHeaders.PROMPT_OPTIMIZATION] = "applied"
        headers[EchoGateHeaders.PROMPT_SAVINGS] = (
            f"tokens={optimization.tokens_saved},chars={optimization.chars_saved}"
        )

    pii = getattr(response, "_pii_scrubbing_result", None)
    if pii and getattr(pii, "applied", False):
        headers[EchoGateHeaders.PII_REDACTED] = pii.to_header_value()

    guardrail = getattr(response, "_guardrail_result", None)
    if guardrail and getattr(guardrail, "applied", False):
        guard_header = guardrail.to_header_value()
        if guard_header:
            headers[EchoGateHeaders.GUARDRAIL_STATUS] = guard_header

    routing = getattr(response, "_routing_diagnostics", None)
    if routing:
        headers[EchoGateHeaders.ROUTE_ATTEMPTS] = serialize_routing_diagnostics(routing)
    resolved_provider = getattr(response, "_resolved_provider", None)
    if resolved_provider:
        headers[EchoGateHeaders.PROVIDER_RESOLVED] = str(resolved_provider)
    resolved_model = getattr(response, "_resolved_model", None)
    if resolved_model:
        headers[EchoGateHeaders.MODEL_RESOLVED] = str(resolved_model)

    # A StreamingResponse replaces the injected Response, so quota headers have
    # to be re-applied to the stream's own header set.
    if quota_status is not None and hasattr(quota_status, "to_headers"):
        headers.update(quota_status.to_headers())

    return headers
