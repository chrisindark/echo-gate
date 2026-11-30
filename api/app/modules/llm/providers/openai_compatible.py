"""Shared OpenAI-compatible streaming implementation.

Extracted verbatim from the former single-file `LlmProviderService`. The methods
still operate on the dispatcher instance (``self``), which owns every provider
credential and client; only the owning class changed.
"""

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import HTTPException

from app.core.config import config
from app.modules.chat.chat_schema import (
    ChatCompletionChunk,
)
from app.modules.llm.providers.common import (
    extract_http_error_detail as _extract_http_error_detail,
)
from app.modules.llm.providers.common import redact_secret

logger = logging.getLogger(__name__)


def _credential_from_headers(headers: dict[str, str]) -> str | None:
    auth = headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:]
    return headers.get("x-api-key")


class OpenAICompatibleProvider:
    async def _stream_openai_compatible(
        self,
        url: str,
        headers: dict[str, str],
        payload_data: dict[str, Any],
        service_label: str,
    ) -> AsyncIterator[ChatCompletionChunk]:
        try:
            async with httpx.AsyncClient() as client:
                logger.info(f"Forwarding stream request to {service_label}...")
                async with client.stream(
                    "POST",
                    url,
                    json=payload_data,
                    headers=headers,
                    timeout=config.HTTP_CLIENT_TIMEOUT_SECONDS,
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        credential = _credential_from_headers(headers)
                        detail = _extract_http_error_detail(
                            response, f"{service_label} error", credential
                        )
                        logger.error(
                            f"{service_label} returned HTTP error: {response.status_code} - "
                            f"{redact_secret(response.text, credential)}"
                        )
                        raise HTTPException(
                            status_code=response.status_code, detail=detail
                        )

                    async for line in response.aiter_lines():
                        line = line.strip()
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("data:"):
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk_data = json.loads(data_str)
                            except Exception as e:
                                logger.warning(
                                    f"Failed to parse chunk from {service_label}: {e} - line: {line}"
                                )
                                continue
                            if isinstance(chunk_data, dict):
                                if chunk_data.get("error"):
                                    err = chunk_data["error"]
                                    err_msg = (
                                        err.get("message", str(err))
                                        if isinstance(err, dict)
                                        else str(err)
                                    )
                                    err_code = (
                                        err.get("code")
                                        if isinstance(err, dict)
                                        else None
                                    )
                                    err_status = (
                                        err_code
                                        if isinstance(err_code, int)
                                        and 400 <= err_code < 600
                                        else 502
                                    )
                                    safe_msg = redact_secret(
                                        err_msg, _credential_from_headers(headers)
                                    )
                                    raise HTTPException(
                                        status_code=err_status,
                                        detail=f"{service_label} stream error: {safe_msg}",
                                    )
                                chunk_data.setdefault(
                                    "id", f"chatcmpl-{uuid.uuid4().hex}"
                                )
                                chunk_data.setdefault("created", int(time.time()))
                                chunk_data.setdefault(
                                    "model",
                                    payload_data.get("model", "unknown"),
                                )
                                chunk_data.setdefault("choices", [])
                                try:
                                    yield ChatCompletionChunk.model_validate(chunk_data)
                                except Exception as e:
                                    logger.warning(
                                        f"Failed to validate chunk from {service_label}: {e} - line: {line}"
                                    )
        except HTTPException:
            raise
        except httpx.HTTPStatusError as e:
            detail = _extract_http_error_detail(e.response, f"{service_label} error")
            logger.error(
                f"{service_label} returned HTTP error: {e.response.status_code}"
            )
            raise HTTPException(status_code=e.response.status_code, detail=detail)
        except Exception as e:
            logger.error(f"Failed to stream from {service_label}: {e}")
            raise HTTPException(status_code=502, detail=f"Bad Gateway: {e}")
