from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from app.core.config import (
    DEFAULT_MAX_COMPLETION_TOKENS_CAP,
    MAX_CACHE_TTL_SECONDS,
    MAX_PROMPT_CHARS,
)
from app.core.helpers import validate_max_tokens_cap
from app.modules.guardrails.guardrails_schema import GuardrailsConfig
from app.modules.llm.model_registry import model_registry
from app.modules.prompt_optimization.prompt_optimization_schema import (
    PromptOptimizationConfig,
)


class _AllowedModelsProxy(dict):
    def __getitem__(self, item: str) -> list[str]:
        return model_registry.get_allowed_models(item)

    def __contains__(self, item: object) -> bool:
        if isinstance(item, str):
            return item.lower() in model_registry.get_allowed_models_dict()
        return False

    def get(self, item: str, default: Any = None) -> Any:
        res = model_registry.get_allowed_models(item)
        return res if res else default


ALLOWED_MODELS = _AllowedModelsProxy()


class FunctionCall(BaseModel):
    name: str
    arguments: str


class ToolCall(BaseModel):
    id: str
    type: str = "function"
    function: FunctionCall


class FunctionDefinition(BaseModel):
    name: str
    description: str | None = None
    parameters: dict[str, Any] | None = None
    strict: bool | None = None


class Tool(BaseModel):
    type: str = "function"
    function: FunctionDefinition


def _normalize_content_part(raw: Any) -> dict[str, Any]:
    """Normalize one OpenAI/Anthropic content block into an ordered tagged part.

    The original wire shape is kept so each provider adapter can translate it
    without losing data. Unknown block types raise instead of being dropped.
    """
    if isinstance(raw, str):
        return {"type": "text", "text": raw}
    if not isinstance(raw, dict):
        raise ValueError("content array entries must be strings or objects")

    part_type = raw.get("type")
    if part_type == "text":
        text = raw.get("text")
        if not isinstance(text, str):
            raise ValueError("text content part requires a string `text`")
        return {"type": "text", "text": text}
    if part_type == "image_url":
        image_url = raw.get("image_url")
        if not isinstance(image_url, dict) or not isinstance(image_url.get("url"), str):
            raise ValueError(
                "image_url content part requires image_url.url as a string"
            )
        return {"type": "image_url", "image_url": dict(image_url)}
    if part_type in ("image", "document"):
        source = raw.get("source")
        if not isinstance(source, dict):
            raise ValueError(f"{part_type} content part requires a source object")
        return {"type": part_type, "source": dict(source)}
    raise ValueError(f"Unsupported content part type: {part_type!r}")


def _split_message_content(
    content: list[Any],
) -> tuple[str | None, list[dict[str, Any]]]:
    parts = [_normalize_content_part(item) for item in content]
    texts = [part["text"] for part in parts if part["type"] == "text"]
    return ("\n".join(texts) if texts else None), parts


def content_parts_digest(parts: list[dict[str, Any]] | None) -> str:
    """Stable digest of a message's ordered blocks for exact cache keys."""
    return hashlib.sha256(json.dumps(parts or [], sort_keys=True).encode()).hexdigest()


class ChatMessage(BaseModel):
    role: str
    # Always text. Input content arrays are split into this text plus ordered
    # private parts, so every existing consumer can keep treating it as a string.
    content: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    reasoning_content: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[ToolCall] | None = None

    # Anthropic `cache_control` annotation carried through the internal model.
    # Private so it never appears in the OpenAI request/response schema or the
    # cache key; the Claude adapter re-attaches it when building blocks.
    _cache_control: dict[str, Any] | None = PrivateAttr(default=None)
    # Ordered multimodal blocks (text/image_url/image/document). Private for the
    # same reason: adapters read them explicitly, schema/cache-key/serialization
    # stay text-only unless an adapter opts in.
    _content_parts: list[dict[str, Any]] | None = PrivateAttr(default=None)

    @model_validator(mode="wrap")
    @classmethod
    def _capture_content_parts(cls, value: Any, handler: Any, info: Any) -> ChatMessage:
        parts: list[dict[str, Any]] | None = None
        if isinstance(value, dict) and isinstance(value.get("content"), list):
            text, parts = _split_message_content(value["content"])
            value = {**value, "content": text}
        model = handler(value)
        if parts is not None:
            model._content_parts = parts
        return model

    @property
    def cache_control(self) -> dict[str, Any] | None:
        return self._cache_control

    @cache_control.setter
    def cache_control(self, value: dict[str, Any] | None) -> None:
        self._cache_control = value

    @property
    def content_parts(self) -> list[dict[str, Any]] | None:
        return self._content_parts

    @content_parts.setter
    def content_parts(self, value: list[dict[str, Any]] | None) -> None:
        self._content_parts = value

    @property
    def has_non_text_content(self) -> bool:
        return bool(
            self._content_parts
            and any(part["type"] != "text" for part in self._content_parts)
        )


class ChatCompletionRequest(BaseModel):
    _ALLOWED_INIT_KEYS = None

    service_name: str | None = "ollama"
    model: str
    messages: list[ChatMessage]
    temperature: float = 0.7
    top_p: float | None = 1.0
    n: int | None = 1
    stream: bool | None = False
    stop: list[str] | None = None
    max_tokens: int | None = Field(
        default=None, ge=1, le=DEFAULT_MAX_COMPLETION_TOKENS_CAP
    )

    @field_validator("max_tokens")
    @classmethod
    def _validate_max_tokens(cls, value: int | None) -> int | None:
        return validate_max_tokens_cap(value)

    presence_penalty: float | None = 0.0
    frequency_penalty: float | None = 0.0
    logit_bias: dict[str, float] | None = None
    # `user` is the OpenAI-compatible end-user field. It is NOT an identity:
    # the quota guard no longer reads it, because a caller-supplied value used
    # to overwrite the identity resolved from X-API-Key and mint a fresh
    # rate-limit bucket per request.
    user: dict[str, Any] | str | None = None
    session_id: str | None = None
    conversation_id: str | None = None
    response_format: dict | None = None
    reasoning_effort: str | None = None
    thinking: bool | None = False
    thinking_budget: int | None = None
    tools: list[Tool] | None = None
    tool_choice: str | dict[str, Any] | None = None
    prompt_optimization: PromptOptimizationConfig | bool | None = None
    cache_enabled: bool | None = None
    cache_ttl: int | None = Field(default=None, ge=0, le=MAX_CACHE_TTL_SECONDS)
    retries: int | None = Field(default=None, ge=0, le=10)
    stream_pacing: bool | None = None
    stream_pacing_delay_ms: float | None = Field(default=None, ge=0.0, le=1000.0)
    disable_log: bool | None = None
    redact_pii: bool | None = None
    guardrails: GuardrailsConfig | bool | Literal["block", "inject", "off"] | None = (
        None
    )
    # OpenAI request-field parity (P4 item 4).
    seed: int | None = None
    logprobs: bool | None = None
    top_logprobs: int | None = Field(default=None, ge=0, le=20)
    parallel_tool_calls: bool | None = None
    metadata: dict[str, Any] | None = None
    stream_options: dict[str, Any] | None = None
    extra_body: dict[str, Any] | None = None

    # Tenant policy is resolved once per request. Private so it stays out of
    # the published schema and out of the exact-match cache key.
    _tenant_policy_resolved: bool = PrivateAttr(default=False)
    # A decrypted BYOK credential, attached by the router for one call only.
    # Private so it never enters model_dump, the upstream payload, cache keys,
    # logs or the OpenAPI schema.
    _byok_credential: Any | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _validate_metadata_size(self) -> ChatCompletionRequest:
        if self.metadata is None:
            return self
        if not isinstance(self.metadata, dict):
            raise ValueError("metadata must be an object")
        if len(self.metadata) > 16:
            raise ValueError("metadata may contain at most 16 keys")
        for key, value in self.metadata.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("metadata keys must be non-empty strings")
            if len(key) > 64:
                raise ValueError("metadata keys must be <= 64 characters")
            if not isinstance(value, (str, int, float, bool)) and value is not None:
                raise ValueError(
                    "metadata values must be string, number, boolean, or null"
                )
            if isinstance(value, str) and len(value) > 256:
                raise ValueError("metadata string values must be <= 256 characters")
        try:
            serialized = json.dumps(self.metadata, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"metadata must be JSON-serializable: {exc}") from exc
        if len(serialized.encode("utf-8")) > 4096:
            raise ValueError("metadata exceeds the 4 KiB size limit")
        return self

    @model_validator(mode="after")
    def _validate_extra_body_size(self) -> ChatCompletionRequest:
        if self.extra_body is None:
            return self
        if not isinstance(self.extra_body, dict):
            raise ValueError("extra_body must be an object")
        if len(self.extra_body) > 64:
            raise ValueError("extra_body may contain at most 64 keys")
        try:
            serialized = json.dumps(self.extra_body, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"extra_body must be JSON-serializable: {exc}") from exc
        if len(serialized) > 65536:
            raise ValueError("extra_body exceeds the 64 KiB size limit")
        return self

    # Resolved identity. These are deliberately *not* body fields: they are set
    # by the chat controller from the tenant/user that ``X-API-Key`` resolved to,
    # and they must never be settable by the caller. As private attributes they
    # stay out of the request body and the OpenAPI schema (a body carrying
    # ``tenant_id`` is ignored, not honoured) while internal services can still
    # read them off the request object.
    _tenant_id: str | None = PrivateAttr(default=None)
    _user_id: str | None = PrivateAttr(default=None)
    _allowed_providers: frozenset[str] | None = PrivateAttr(default=None)

    @property
    def tenant_id(self) -> str | None:
        return self._tenant_id

    @tenant_id.setter
    def tenant_id(self, value: str | None) -> None:
        self._tenant_id = value

    @property
    def user_id(self) -> str | None:
        return self._user_id

    @user_id.setter
    def user_id(self, value: str | None) -> None:
        self._user_id = value

    @property
    def allowed_providers(self) -> frozenset[str] | None:
        return self._allowed_providers

    @allowed_providers.setter
    def allowed_providers(self, value: frozenset[str] | None) -> None:
        self._allowed_providers = value

    def __init__(self, **data: Any) -> None:
        allowed = set(self.__class__.model_fields.keys()) | {"tenant_id", "user_id"}
        unknown = set(data) - allowed
        if unknown:
            raise ValueError(
                "Unsupported request field(s): " + ", ".join(sorted(unknown))
            )
        # Identity is never accepted from the request body, even when a caller
        # passes it through the constructor (tests, internal callers). Drop it
        # silently so the request stays anonymous until the controller stamps
        # the resolved identity.
        data.pop("tenant_id", None)
        data.pop("user_id", None)
        super().__init__(**data)

    @model_validator(mode="after")
    def validate_model_for_service(self) -> ChatCompletionRequest:
        if model_registry.is_alias(self.model):
            return self
        service = self.service_name or "ollama"
        if service in ALLOWED_MODELS and self.model not in ALLOWED_MODELS[service]:
            allowed = ", ".join(ALLOWED_MODELS[service])
            raise ValueError(
                f"Model '{self.model}' is not allowed for provider '{service}'. Allowed models are: {allowed}"
            )
        return self

    @property
    def has_non_text_content(self) -> bool:
        return any(msg.has_non_text_content for msg in self.messages)

    @property
    def cache_bypassed(self) -> bool:
        """Whether serving-time cache reads and writes must be skipped.

        Zero-retention mode (``disable_log``) always forces cache bypass so no
        prompt or completion is read from or persisted to Redis or Qdrant.
        Non-text blocks have no text embedding, so they are excluded from the
        semantic cache unless a caller explicitly opts in with
        ``cache_enabled: true``. Explicit opt-in still uses only exact lookups
        keyed by a digest of the ordered blocks.
        """
        if self.disable_log:
            return True
        if self.cache_enabled is False:
            return True
        return self.has_non_text_content and self.cache_enabled is not True


class ChatEstimateRequest(BaseModel):
    """Input for the pre-flight cost estimate.

    Deliberately not ``ChatCompletionRequest``: the estimate prices *every*
    enabled model, so it takes only what changes the token count and never a
    provider/model pair that must pass registry validation.
    """

    messages: list[ChatMessage]
    tools: list[Tool] | None = None
    max_tokens: int | None = Field(
        default=None, ge=1, le=DEFAULT_MAX_COMPLETION_TOKENS_CAP
    )

    @field_validator("max_tokens")
    @classmethod
    def _validate_max_tokens(cls, value: int | None) -> int | None:
        return validate_max_tokens_cap(value)

    # Tokenizer hint only. Aliases are resolved to their first target.
    model: str | None = None


class ModelCostEstimate(BaseModel):
    service: str
    model: str
    cost_prompt: float
    cost_completion: float
    cost_total: float


class ChatEstimateResponse(BaseModel):
    model: str = Field(description="Model whose tokenizer produced the counts")
    tokenizer: str = Field(
        description="Tokenizer actually used; a `heuristic` label means the BPE vocabulary was unavailable"
    )
    prompt_tokens: int
    completion_tokens: int
    estimates: list[ModelCostEstimate]


class Choice(BaseModel):
    index: int
    message: ChatMessage
    finish_reason: str | None = None


class PromptTokensDetails(BaseModel):
    """OpenAI-style prompt token breakdown.

    ``cached_tokens`` is the subset of ``prompt_tokens`` served from the
    provider's native prompt cache (OpenAI implicit caching).
    """

    cached_tokens: int | None = None
    audio_tokens: int | None = None


class Usage(BaseModel):
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    prompt_tokens_details: PromptTokensDetails | None = None
    # Anthropic reports cache reads/writes outside `input_tokens`. `prompt_tokens`
    # is normalized to total input for every provider, so non-cached input is
    # `prompt_tokens - cache_read_input_tokens - cache_creation_input_tokens`.
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None

    @property
    def cache_read_tokens(self) -> int:
        """Provider-reported prompt-cache reads (OpenAI details or Anthropic)."""
        if self.cache_read_input_tokens:
            return self.cache_read_input_tokens
        if self.prompt_tokens_details and self.prompt_tokens_details.cached_tokens:
            return self.prompt_tokens_details.cached_tokens
        return 0

    @property
    def cache_creation_tokens(self) -> int:
        """Provider-reported prompt-cache writes (Anthropic only)."""
        return self.cache_creation_input_tokens or 0


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[Choice]
    usage: Usage | None = None
    system_fingerprint: str | None = None
    cache_info: dict[str, Any] | None = None

    # Set by the router: which degradation state produced this answer. Private so
    # it never leaks into the response body or the OpenAPI schema. ``None`` means
    # "not resolved yet".
    _degradation_state: str | None = PrivateAttr(default=None)
    # Caller-facing routing diagnostics: requested alias/model, candidate
    # attempts (success/skipped/error and observed upstream throttle), and final
    # resolved target. Private so the JSON body remains OpenAI-compatible; the
    # controller exposes it via X-EchoGate-Route-Attempts / *-Resolved headers.
    _routing_diagnostics: dict[str, Any] | None = PrivateAttr(default=None)
    _resolved_provider: str | None = PrivateAttr(default=None)
    _resolved_model: str | None = PrivateAttr(default=None)


# --- Streaming Schemas & Helpers (OpenAI SSE Protocol) ---

SSE_DONE_EVENT = "data: [DONE]\n\n"


class FunctionCallChunk(BaseModel):
    name: str | None = None
    arguments: str | None = None


class ToolCallChunk(BaseModel):
    index: int
    id: str | None = None
    type: str | None = "function"
    function: FunctionCallChunk | None = None


class ChunkDelta(BaseModel):
    role: str | None = None
    content: str | None = None
    reasoning_content: str | None = None
    tool_calls: list[ToolCallChunk] | None = None


class ChunkChoice(BaseModel):
    index: int
    delta: ChunkDelta
    finish_reason: str | None = None


class ChatCompletionChunk(BaseModel):
    id: str
    object: str = Field(default="chat.completion.chunk")
    created: int
    model: str
    choices: list[ChunkChoice]
    usage: Usage | None = None
    system_fingerprint: str | None = None
    cache_info: dict[str, Any] | None = None

    # Set by the router on the first chunk only (see ChatCompletionResponse).
    # ``None`` means the chunk came from a cache path, not a provider.
    _degradation_state: str | None = PrivateAttr(default=None)
    _routing_diagnostics: dict[str, Any] | None = PrivateAttr(default=None)
    _resolved_provider: str | None = PrivateAttr(default=None)
    _resolved_model: str | None = PrivateAttr(default=None)


def format_sse_event(data: str | BaseModel | dict[str, Any]) -> str:
    """Format data as a Server-Sent Event (SSE) line."""
    if isinstance(data, str):
        payload = data
    elif isinstance(data, BaseModel):
        payload = data.model_dump_json(exclude_none=True)
    else:
        payload = json.dumps(data)
    return f"data: {payload}\n\n"


def split_content_into_natural_chunks(
    text: str,
    words_per_chunk: int = 3,
    max_chars_per_chunk: int = 16,
) -> list[str]:
    """Split text into natural word/token slices preserving exact whitespace, newlines, and CJK characters."""
    if not text:
        return []

    raw_parts = re.split(r"(\s+)", text)
    cjk_pattern = re.compile(r"([\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af])")

    tokens: list[str] = []
    for part in raw_parts:
        if not part:
            continue
        if part.isspace():
            tokens.append(part)
        else:
            sub_parts = cjk_pattern.split(part)
            for sp in sub_parts:
                if not sp:
                    continue
                if len(sp) > max_chars_per_chunk:
                    for i in range(0, len(sp), max_chars_per_chunk):
                        tokens.append(sp[i : i + max_chars_per_chunk])
                else:
                    tokens.append(sp)

    chunks: list[str] = []
    current_chunk: list[str] = []
    word_count = 0
    current_len = 0

    for tok in tokens:
        current_chunk.append(tok)
        current_len += len(tok)
        if not tok.isspace():
            word_count += 1

        if (
            word_count >= words_per_chunk
            or "\n" in tok
            or current_len >= max_chars_per_chunk * 2
        ):
            chunks.append("".join(current_chunk))
            current_chunk = []
            word_count = 0
            current_len = 0

    if current_chunk:
        chunks.append("".join(current_chunk))

    return chunks


def response_to_stream_chunks(
    response: ChatCompletionResponse,
    natural: bool = False,
    words_per_chunk: int = 3,
) -> list[ChatCompletionChunk]:
    """
    Converts a full ChatCompletionResponse into a list of ChatCompletionChunk objects
    for SSE playback to streaming clients.

    When natural=True, splits content and reasoning_content into natural word/token
    chunks rather than a single monolithic chunk.
    """
    chunks: list[ChatCompletionChunk] = []
    base_id = response.id
    created = response.created
    model = response.model
    cache_info = response.cache_info

    for choice in response.choices:
        idx = choice.index
        msg = choice.message

        # 1. Initial role chunk
        chunks.append(
            ChatCompletionChunk(
                id=base_id,
                created=created,
                model=model,
                choices=[
                    ChunkChoice(
                        index=idx,
                        delta=ChunkDelta(role=msg.role),
                        finish_reason=None,
                    )
                ],
                cache_info=cache_info,
            )
        )

        # 1.5 Reasoning content chunk (if any)
        if msg.reasoning_content:
            if natural:
                reasoning_slices = split_content_into_natural_chunks(
                    msg.reasoning_content, words_per_chunk=words_per_chunk
                )
            else:
                reasoning_slices = [msg.reasoning_content]

            for r_slice in reasoning_slices:
                chunks.append(
                    ChatCompletionChunk(
                        id=base_id,
                        created=created,
                        model=model,
                        choices=[
                            ChunkChoice(
                                index=idx,
                                delta=ChunkDelta(reasoning_content=r_slice),
                                finish_reason=None,
                            )
                        ],
                        cache_info=cache_info,
                    )
                )

        # 2. Content chunk (if any)
        if msg.content:
            if natural:
                content_slices = split_content_into_natural_chunks(
                    msg.content, words_per_chunk=words_per_chunk
                )
            else:
                content_slices = [msg.content]

            for c_slice in content_slices:
                chunks.append(
                    ChatCompletionChunk(
                        id=base_id,
                        created=created,
                        model=model,
                        choices=[
                            ChunkChoice(
                                index=idx,
                                delta=ChunkDelta(content=c_slice),
                                finish_reason=None,
                            )
                        ],
                        cache_info=cache_info,
                    )
                )

        # 3. Tool calls chunk (if any)
        if msg.tool_calls:
            tool_chunks = [
                ToolCallChunk(
                    index=tc_idx,
                    id=tc.id,
                    type=tc.type,
                    function=FunctionCallChunk(
                        name=tc.function.name,
                        arguments=tc.function.arguments,
                    ),
                )
                for tc_idx, tc in enumerate(msg.tool_calls)
            ]
            chunks.append(
                ChatCompletionChunk(
                    id=base_id,
                    created=created,
                    model=model,
                    choices=[
                        ChunkChoice(
                            index=idx,
                            delta=ChunkDelta(tool_calls=tool_chunks),
                            finish_reason=None,
                        )
                    ],
                    cache_info=cache_info,
                )
            )

        # 4. Final finish chunk
        chunks.append(
            ChatCompletionChunk(
                id=base_id,
                created=created,
                model=model,
                choices=[
                    ChunkChoice(
                        index=idx,
                        delta=ChunkDelta(),
                        finish_reason=choice.finish_reason or "stop",
                    )
                ],
                usage=response.usage,
                cache_info=cache_info,
            )
        )

    # Preserve metadata attributes on generated chunks
    degradation = getattr(response, "_degradation_state", None)
    prompt_opt = getattr(response, "_prompt_optimization_result", None)
    for chunk in chunks:
        if degradation is not None:
            chunk._degradation_state = degradation
        if prompt_opt is not None:
            chunk._prompt_optimization_result = prompt_opt

    return chunks


def response_to_stream_chunks_natural(
    response: ChatCompletionResponse,
    words_per_chunk: int = 3,
) -> list[ChatCompletionChunk]:
    """Helper to convert a ChatCompletionResponse into natural word/token streaming chunks."""
    return response_to_stream_chunks(
        response, natural=True, words_per_chunk=words_per_chunk
    )


class StreamAccumulator:
    """
    Accumulates streaming chunks (text deltas, tool call chunks, usage, finish reason)
    to assemble a full ChatCompletionResponse upon stream completion for caching and logging.

    Includes memory guardrails (max_content_bytes) to prevent unbounded memory growth / OOMs
    during abnormally large responses.
    """

    def __init__(
        self,
        model: str = "",
        request_id: str | None = None,
        max_content_bytes: int = 2 * 1024 * 1024,
    ):
        self.id: str | None = request_id
        self.model: str = model
        self.created: int = int(time.time())
        self.system_fingerprint: str | None = None
        self.role: str = "assistant"
        self.content_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.tool_calls_map: dict[int, dict[str, Any]] = {}
        self.finish_reason: str | None = None
        self.usage: Usage | None = None
        self.max_content_bytes: int = max_content_bytes
        self.current_content_bytes: int = 0
        self.overflowed: bool = False

    def add_chunk(self, chunk: ChatCompletionChunk | dict[str, Any]) -> None:
        if isinstance(chunk, dict):
            chunk = ChatCompletionChunk.model_validate(chunk)
        if not self.id and chunk.id:
            self.id = chunk.id
        if chunk.model:
            self.model = chunk.model
        if chunk.created:
            self.created = chunk.created
        if chunk.system_fingerprint:
            self.system_fingerprint = chunk.system_fingerprint
        if chunk.usage:
            self.usage = chunk.usage

        for choice in chunk.choices:
            if choice.finish_reason:
                self.finish_reason = choice.finish_reason
            delta = choice.delta
            if delta.role:
                self.role = delta.role
            if delta.reasoning_content:
                reasoning_bytes = len(delta.reasoning_content.encode("utf-8"))
                if (
                    self.current_content_bytes + reasoning_bytes
                    > self.max_content_bytes
                ):
                    self.overflowed = True
                else:
                    self.reasoning_parts.append(delta.reasoning_content)
                    self.current_content_bytes += reasoning_bytes
            if delta.content:
                content_bytes = len(delta.content.encode("utf-8"))
                if self.current_content_bytes + content_bytes > self.max_content_bytes:
                    self.overflowed = True
                else:
                    self.content_parts.append(delta.content)
                    self.current_content_bytes += content_bytes
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index
                    args_bytes = (
                        len(tc.function.arguments.encode("utf-8"))
                        if (tc.function and tc.function.arguments)
                        else 0
                    )
                    if self.current_content_bytes + args_bytes > self.max_content_bytes:
                        self.overflowed = True

                    if idx not in self.tool_calls_map:
                        self.tool_calls_map[idx] = {
                            "id": tc.id or "",
                            "type": tc.type or "function",
                            "name": (
                                tc.function.name
                                if tc.function and tc.function.name
                                else ""
                            ),
                            "arguments_parts": (
                                [tc.function.arguments]
                                if tc.function
                                and tc.function.arguments
                                and not self.overflowed
                                else []
                            ),
                        }
                    else:
                        if tc.id:
                            self.tool_calls_map[idx]["id"] = tc.id
                        if tc.type:
                            self.tool_calls_map[idx]["type"] = tc.type
                        if tc.function:
                            if tc.function.name:
                                self.tool_calls_map[idx]["name"] = tc.function.name
                            if tc.function.arguments and not self.overflowed:
                                self.tool_calls_map[idx]["arguments_parts"].append(
                                    tc.function.arguments
                                )
                    if not self.overflowed and args_bytes > 0:
                        self.current_content_bytes += args_bytes

    def build_response(self) -> ChatCompletionResponse:
        content = "".join(self.content_parts) if self.content_parts else None
        reasoning_content = (
            "".join(self.reasoning_parts) if self.reasoning_parts else None
        )
        tool_calls = None
        if self.tool_calls_map:
            tool_calls = []
            for idx in sorted(self.tool_calls_map.keys()):
                entry = self.tool_calls_map[idx]
                tool_calls.append(
                    ToolCall(
                        id=entry["id"] or f"call_{uuid.uuid4().hex}",
                        type=entry["type"] or "function",
                        function=FunctionCall(
                            name=entry["name"],
                            arguments="".join(entry["arguments_parts"]),
                        ),
                    )
                )

        return ChatCompletionResponse(
            id=self.id or f"chatcmpl-{uuid.uuid4().hex}",
            object="chat.completion",
            created=self.created,
            model=self.model,
            choices=[
                Choice(
                    index=0,
                    message=ChatMessage(
                        role=self.role,
                        content=content,
                        reasoning_content=reasoning_content,
                        tool_calls=tool_calls,
                    ),
                    finish_reason=self.finish_reason
                    or (
                        "length"
                        if self.overflowed
                        else ("tool_calls" if tool_calls else "stop")
                    ),
                )
            ],
            usage=self.usage,
            system_fingerprint=self.system_fingerprint,
        )


def apply_request_directives(request: Any, headers: Any) -> None:
    """Extract and apply per-request gateway directives from HTTP headers onto request object."""
    if not hasattr(headers, "get"):
        return

    from app.core.constants import EchoGateHeaders

    cache_header = (
        headers.get(EchoGateHeaders.CACHE_CONTROL)
        or headers.get("X-EchoGate-Cache")
        or headers.get("X-Cache-Control")
    )
    if cache_header:
        c_val = str(cache_header).strip().lower()
        if c_val in ("false", "0", "off", "no", "disabled", "bypass", "no-cache"):
            request.cache_enabled = False
        elif c_val in ("true", "1", "on", "yes", "enabled"):
            request.cache_enabled = True

    ttl_header = headers.get(EchoGateHeaders.CACHE_TTL) or headers.get(
        "X-EchoGate-Cache-TTL"
    )
    if ttl_header:
        try:
            parsed_ttl = int(str(ttl_header).strip())
            if parsed_ttl >= 0:
                request.cache_ttl = parsed_ttl
        except (ValueError, TypeError):
            pass

    retries_header = headers.get(EchoGateHeaders.RETRIES) or headers.get(
        "X-EchoGate-Retries"
    )
    if retries_header:
        try:
            parsed_retries = int(str(retries_header).strip())
            if 0 <= parsed_retries <= 10:
                request.retries = parsed_retries
        except (ValueError, TypeError):
            pass

    pacing_header = headers.get(EchoGateHeaders.STREAM_PACING) or headers.get(
        "X-EchoGate-Stream-Pacing"
    )
    if pacing_header:
        p_val = str(pacing_header).strip().lower()
        if p_val in ("false", "0", "off", "no", "disabled", "disable", "none"):
            request.stream_pacing = False
            request.stream_pacing_delay_ms = 0.0
        elif p_val in ("true", "1", "on", "yes", "enabled", "enable"):
            request.stream_pacing = True
        else:
            try:
                # Handle possible trailing ms: e.g. "15ms"
                if p_val.endswith("ms"):
                    p_val = p_val[:-2].strip()
                parsed_delay = float(p_val)
                if 0.0 <= parsed_delay <= 1000.0:
                    request.stream_pacing = True
                    request.stream_pacing_delay_ms = parsed_delay
            except (ValueError, TypeError):
                pass
    elif getattr(request, "stream_pacing", None) is False:
        request.stream_pacing_delay_ms = 0.0

    disable_log_header = headers.get(EchoGateHeaders.DISABLE_LOG) or headers.get(
        "X-EchoGate-Disable-Log"
    )
    if disable_log_header:
        d_val = str(disable_log_header).strip().lower()
        if d_val in ("true", "1", "on", "yes", "enabled"):
            request.disable_log = True
        elif (
            d_val in ("false", "0", "off", "no", "disabled")
            and getattr(request, "disable_log", None) is None
        ):
            request.disable_log = False

    redact_pii_header = headers.get(EchoGateHeaders.REDACT_PII) or headers.get(
        "X-EchoGate-Redact-PII"
    )
    if redact_pii_header:
        r_val = str(redact_pii_header).strip().lower()
        if r_val in ("true", "1", "on", "yes", "enabled"):
            request.redact_pii = True
        elif (
            r_val in ("false", "0", "off", "no", "disabled")
            and getattr(request, "redact_pii", None) is None
        ):
            request.redact_pii = False

    guardrails_header = headers.get(EchoGateHeaders.GUARDRAILS) or headers.get(
        "X-EchoGate-Guardrails"
    )
    if guardrails_header:
        g_val = str(guardrails_header).strip().lower()
        current_g = getattr(request, "guardrails", None)
        if g_val in ("off", "false", "0", "no", "disabled") and current_g is None:
            request.guardrails = "off"
        elif g_val in ("block", "inject"):
            if isinstance(current_g, GuardrailsConfig):
                current_g.enabled = True
                current_g.mode = g_val  # type: ignore[assignment]
            else:
                request.guardrails = g_val
        elif g_val in ("true", "1", "on", "yes", "enabled") and current_g is None:
            request.guardrails = True

    guardrails_inst_header = headers.get(
        EchoGateHeaders.GUARDRAILS_INSTRUCTION
    ) or headers.get("X-EchoGate-Guardrails-Instruction")
    if guardrails_inst_header:
        cleaned_inst = str(guardrails_inst_header).strip()
        if cleaned_inst:
            current_g = getattr(request, "guardrails", None)
            if isinstance(current_g, GuardrailsConfig):
                if not current_g.instruction:
                    current_g.instruction = cleaned_inst
            elif current_g not in (False, "off"):
                mode_override = (
                    current_g if current_g in ("block", "inject") else "inject"
                )
                request.guardrails = GuardrailsConfig(
                    enabled=True,
                    mode=mode_override,  # type: ignore[arg-type]
                    instruction=cleaned_inst,
                )
