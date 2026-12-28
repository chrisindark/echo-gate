"""OpenAI embeddings and Cohere/Jina-compatible rerank request/response models.

These surfaces are thin adapters over ``inference-platform/``: the gateway owns
auth, quota, metering, and traces, while the model server owns the weights.
Shapes follow the public SDK contracts so standard clients work unchanged, with
gateway-only ``metadata`` accepted for trace attribution.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

MAX_RERANK_DOCUMENTS = 256
MAX_METADATA_KEYS = 16
MAX_METADATA_KEY_CHARS = 64
MAX_METADATA_VALUE_CHARS = 256
MAX_METADATA_BYTES = 4096


def _validate_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    if metadata is None:
        return None
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be an object")
    if len(metadata) > MAX_METADATA_KEYS:
        raise ValueError(f"metadata may contain at most {MAX_METADATA_KEYS} keys")
    for key, value in metadata.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("metadata keys must be non-empty strings")
        if len(key) > MAX_METADATA_KEY_CHARS:
            raise ValueError(
                f"metadata keys must be <= {MAX_METADATA_KEY_CHARS} characters"
            )
        if not isinstance(value, (str, int, float, bool)) and value is not None:
            raise ValueError("metadata values must be string, number, boolean, or null")
        if isinstance(value, str) and len(value) > MAX_METADATA_VALUE_CHARS:
            raise ValueError(
                f"metadata string values must be <= {MAX_METADATA_VALUE_CHARS} characters"
            )
    try:
        serialized = json.dumps(metadata, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"metadata must be JSON-serializable: {exc}") from exc
    if len(serialized.encode("utf-8")) > MAX_METADATA_BYTES:
        raise ValueError("metadata exceeds the 4 KiB size limit")
    return metadata


class EmbeddingsRequest(BaseModel):
    """OpenAI-compatible ``POST /v1/embeddings`` body.

    ``model`` is accepted for SDK compatibility; when it names a known gateway
    alias or the configured model the request routes to the configured embed
    role, and an unknown model is passed through to the engine for validation.
    """

    model: str | None = Field(
        default=None,
        description=(
            "Embedding model id. The configured embed role serves known aliases; "
            "a custom id is forwarded to the inference engine."
        ),
    )
    input: str | list[str] = Field(
        description="Text to embed: one string or an array of strings."
    )
    encoding_format: Literal["float", "base64"] = Field(
        default="float",
        description="Return vectors as float arrays (default) or OpenAI-compatible base64.",
    )
    dimensions: int | None = Field(
        default=None,
        ge=1,
        description="Requested vector length; must match the served model's dimension.",
    )
    user: str | None = Field(
        default=None,
        description="OpenAI end-user field accepted for compatibility; not used for identity.",
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="Bounded gateway attribution metadata recorded on traces and usage.",
    )

    @model_validator(mode="after")
    def _validate_metadata_size(self) -> EmbeddingsRequest:
        _validate_metadata(self.metadata)
        return self


class EmbeddingData(BaseModel):
    object: Literal["embedding"] = "embedding"
    index: int
    embedding: list[float] | str


class EmbeddingUsage(BaseModel):
    prompt_tokens: int = 0
    total_tokens: int = 0


class EmbeddingsResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[EmbeddingData]
    model: str
    usage: EmbeddingUsage


class RerankRequest(BaseModel):
    """Cohere/Jina-compatible ``POST /v1/rerank`` body.

    ``documents`` is the standard field; ``texts`` is accepted as a Jina-style
    alias. Exactly one list with 1..256 non-empty strings is required.
    """

    model: str | None = Field(
        default=None,
        description=(
            "Rerank model id. The configured rerank role serves known aliases; "
            "a custom id is forwarded to the inference engine."
        ),
    )
    query: str = Field(min_length=1, description="Query to score documents against.")
    documents: list[str] | None = Field(
        default=None,
        description="Candidate documents to rank.",
    )
    texts: list[str] | None = Field(
        default=None,
        description="Alias for `documents` accepted by Jina-style clients.",
    )
    top_n: int | None = Field(
        default=None,
        ge=1,
        description="Return only the best N results after sorting.",
    )
    return_documents: bool = Field(
        default=False,
        description="Include each document's text in the result entries.",
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="Bounded gateway attribution metadata recorded on traces and usage.",
    )

    @model_validator(mode="after")
    def _normalize_documents(self) -> RerankRequest:
        _validate_metadata(self.metadata)
        if self.documents is not None and self.texts is not None:
            raise ValueError("provide either documents or texts, not both")
        documents = self.documents if self.documents is not None else self.texts
        if documents is None:
            raise ValueError("documents (or texts) is required")
        if not documents:
            raise ValueError("documents must contain at least one string")
        if len(documents) > MAX_RERANK_DOCUMENTS:
            raise ValueError(
                f"documents may contain at most {MAX_RERANK_DOCUMENTS} entries"
            )
        if any(not isinstance(doc, str) for doc in documents):
            raise ValueError("documents must be strings")
        self.documents = documents
        return self


class RerankDocument(BaseModel):
    text: str


class RerankResult(BaseModel):
    index: int
    relevance_score: float
    score: float | None = Field(
        default=None, description="Normalized engine score (same as relevance_score)."
    )
    score_raw: float | None = Field(
        default=None,
        description="Raw cross-encoder logit exposed by inference-platform.",
    )
    document: RerankDocument | None = None


class RerankUsage(BaseModel):
    total_tokens: int = 0
    prompt_tokens: int | None = None


class RerankResponse(BaseModel):
    id: str
    model: str
    results: list[RerankResult]
    meta: dict[str, Any]
    usage: RerankUsage
