"""Idempotency for completion endpoints (Phase 7.6).

Stores the first successful JSON response for an owner + idempotency key +
request hash. Replays the stored body on retries; rejects same key with a
different body. Streaming is rejected up front (bounded replay is a follow-up).

Redis is the fast path. When Redis is absent and a session factory is
configured, the same store is backed by the Postgres ``idempotency_keys`` table
so retries still dedupe on the free/single-instance profile (no Redis).

Fail-open: when neither store is available (or the Postgres call raises),
requests proceed normally (no idempotency guarantee).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app.core.config import config
from app.core.constants import EchoGateHeaders
from app.core.error_envelopes import surface_for_path

logger = logging.getLogger(__name__)

STATE_IN_PROGRESS = "in_progress"
STATE_COMPLETED = "completed"

_TARGET_PATHS = frozenset(
    {"/api/v1/chat/completions", "/api/v1/messages", "/v1/messages"}
)


@dataclass
class IdempotencyRecord:
    state: str
    request_hash: str
    status_code: int | None = None
    body: dict[str, Any] | None = None


def idempotency_key_from_header(value: str | None) -> str | None:
    if value is None:
        return None
    key = value.strip()
    if not key:
        return None
    if len(key) > config.IDEMPOTENCY_MAX_KEY_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": f"Idempotency-Key exceeds {config.IDEMPOTENCY_MAX_KEY_LENGTH} characters.",
                "error_code": "idempotency_key_too_long",
                "param": "Idempotency-Key",
            },
        )
    return key


def canonical_json_payload(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def build_request_hash(
    payload: Any,
    *,
    endpoint: str,
    owner: str | None = None,
    tenant_id: str | None = None,
) -> str:
    resolved_owner = owner or tenant_id or "anonymous"
    canonical = {"endpoint": endpoint, "owner": resolved_owner, "payload": payload}
    return hashlib.sha256(canonical_json_payload(canonical).encode("utf-8")).hexdigest()


def build_request_hash_from_body_bytes(
    body: bytes, *, endpoint: str, owner: str
) -> str:
    """Hash raw JSON body for pre-route replay checks."""
    try:
        payload = json.loads(body.decode("utf-8")) if body else {}
    except Exception:
        payload = {"__raw__": body.decode("utf-8", errors="replace")}
    return build_request_hash(payload, endpoint=endpoint, owner=owner)


def _redis_key(owner: str, idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
    owner_digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:24]
    return f"idempotency:{owner_digest}:{digest}"


def _owner_hash(owner: str) -> str:
    return hashlib.sha256(owner.encode("utf-8")).hexdigest()


def _key_hash(idempotency_key: str) -> str:
    return hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()


# Postgres fallback statements. ``expires_at > now()`` ignores expired rows on
# lookup; the claim upsert atomically re-claims an expired row in one statement
# while leaving a live row untouched (``WHERE`` false -> no RETURNING row).
_PG_PEEK_SQL = text(
    """
    SELECT state, request_hash, status_code, body
    FROM idempotency_keys
    WHERE owner_hash = :owner_hash
      AND key_hash = :key_hash
      AND expires_at > now()
    """
)

_PG_CLAIM_SQL = text(
    """
    INSERT INTO idempotency_keys
        (owner_hash, key_hash, request_hash, state, status_code, body,
         created_at, updated_at, expires_at)
    VALUES
        (
            :owner_hash,
            :key_hash,
            :request_hash,
            'in_progress',
            NULL,
            NULL,
            now(),
            now(),
            now() + (CAST(:ttl_seconds AS integer) * INTERVAL '1 second')
        )
    ON CONFLICT (owner_hash, key_hash) DO UPDATE SET
        request_hash = EXCLUDED.request_hash,
        state = 'in_progress',
        status_code = NULL,
        body = NULL,
        created_at = now(),
        updated_at = now(),
        expires_at = EXCLUDED.expires_at
    WHERE idempotency_keys.expires_at <= now()
    RETURNING owner_hash
    """
)

_PG_COMPLETE_SQL = text(
    """
    UPDATE idempotency_keys
    SET state = 'completed',
        request_hash = :request_hash,
        status_code = :status_code,
        body = CAST(:body AS json),
        updated_at = now(),
        expires_at = now() + (CAST(:ttl_seconds AS integer) * INTERVAL '1 second')
    WHERE owner_hash = :owner_hash
      AND key_hash = :key_hash
    """
)

_PG_CLEAR_SQL = text(
    """
    DELETE FROM idempotency_keys
    WHERE owner_hash = :owner_hash
      AND key_hash = :key_hash
      AND state = 'in_progress'
      AND request_hash = :request_hash
    """
)


def _safe_rollback(session: Any) -> None:
    rollback = getattr(session, "rollback", None)
    if callable(rollback):
        try:
            rollback()
        except Exception:
            pass


def _safe_close(session: Any) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


@contextmanager
def _session_scope(session_factory: Any):
    """Yield a SQLAlchemy session from a factory or an already-open session."""
    if isinstance(session_factory, Session) or (
        not callable(session_factory) and hasattr(session_factory, "execute")
    ):
        session = session_factory
        try:
            yield session
        except Exception:
            _safe_rollback(session)
            raise
        return

    candidate = session_factory()
    if not hasattr(candidate, "__enter__"):
        try:
            yield candidate
        except Exception:
            _safe_rollback(candidate)
            raise
        finally:
            _safe_close(candidate)
        return

    with candidate as session:
        try:
            yield session
        except Exception:
            _safe_rollback(session)
            raise


def _pg_load_row(session_factory: Any, owner_hash: str, key_hash: str) -> Any:
    with _session_scope(session_factory) as session:
        result = session.execute(
            _PG_PEEK_SQL,
            {"owner_hash": owner_hash, "key_hash": key_hash},
        )
        return result.mappings().first()


def _pg_claim(
    session_factory: Any,
    *,
    owner_hash: str,
    key_hash: str,
    request_hash: str,
    ttl_seconds: int,
) -> bool:
    with _session_scope(session_factory) as session:
        result = session.execute(
            _PG_CLAIM_SQL,
            {
                "owner_hash": owner_hash,
                "key_hash": key_hash,
                "request_hash": request_hash,
                "ttl_seconds": int(ttl_seconds),
            },
        )
        row = result.mappings().first()
        session.commit()
        return row is not None


def _pg_complete(
    session_factory: Any,
    *,
    owner_hash: str,
    key_hash: str,
    request_hash: str,
    status_code: int,
    body: dict[str, Any],
    ttl_seconds: int,
) -> None:
    with _session_scope(session_factory) as session:
        session.execute(
            _PG_COMPLETE_SQL,
            {
                "owner_hash": owner_hash,
                "key_hash": key_hash,
                "request_hash": request_hash,
                "status_code": int(status_code),
                "body": json.dumps(body, default=str),
                "ttl_seconds": int(ttl_seconds),
            },
        )
        session.commit()


def _pg_clear(
    session_factory: Any,
    *,
    owner_hash: str,
    key_hash: str,
    request_hash: str,
) -> None:
    with _session_scope(session_factory) as session:
        session.execute(
            _PG_CLEAR_SQL,
            {
                "owner_hash": owner_hash,
                "key_hash": key_hash,
                "request_hash": request_hash,
            },
        )
        session.commit()


def _decode_body(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return None
    return value


def _resolve_session_factory(scope: dict[str, Any]) -> Any:
    app = scope.get("app")
    state = getattr(app, "state", None)
    override = getattr(state, "idempotency_session_factory", None)
    if override is not None:
        return override
    try:
        from app.core.database import SessionLocal

        return SessionLocal
    except Exception:
        return None


def owner_from_request(request: Request) -> str:
    """Owner namespace for idempotency keys.

    Authenticated callers are scoped by tenant. Anonymous callers are scoped by
    the same stable per-caller bucket used for quota/rate limiting so one
    anonymous caller cannot replay another anonymous caller's response.
    """
    api_key_state = getattr(request.state, "api_key", None)
    if api_key_state:
        return str(getattr(request.state, "tenant_id", None) or "authenticated")

    bucket_id = getattr(request.state, "bucket_id", None)
    if bucket_id:
        return str(bucket_id)

    from app.core.guards import get_anonymous_bucket_id

    return str(get_anonymous_bucket_id(request))


def owner_from_scope(scope: dict[str, Any]) -> str:
    state = scope.get("state") or {}
    if state.get("api_key"):
        return str(state.get("tenant_id") or "authenticated")
    bucket_id = state.get("bucket_id")
    if bucket_id:
        return str(bucket_id)
    # Anonymous pre-quota fallback: derive from headers/client directly.
    headers = {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in scope.get("headers", [])
    }
    client = scope.get("client")
    client_ip = (
        (headers.get("x-forwarded-for", "").split(",")[0].strip())
        or ((client[0]) if client else None)
        or "unknown"
    )
    session_id = headers.get("x-session-id")
    fingerprint = f"{client_ip}:{session_id}" if session_id else client_ip
    return f"anon:{hashlib.sha256(fingerprint.encode()).hexdigest()[:16]}"


async def _load_record(redis: Any, key: str) -> dict[str, Any] | None:
    raw = await redis.get(key)
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except Exception:
        logger.warning("Idempotency payload invalid (fail-open)")
        return None
    return value if isinstance(value, dict) else None


async def _peek_postgres(
    session_factory: Any,
    *,
    owner: str,
    idempotency_key: str,
    request_hash: str,
) -> IdempotencyRecord | None:
    owner_hash = _owner_hash(owner)
    key_hash = _key_hash(idempotency_key)
    try:
        row = await asyncio.to_thread(
            _pg_load_row, session_factory, owner_hash, key_hash
        )
    except Exception:
        logger.warning("Idempotency Postgres read failed (fail-open)", exc_info=True)
        return None
    if row is None:
        return None
    try:
        if not isinstance(row, Mapping):
            raise ValueError("Unexpected idempotency row")
        existing_hash = row.get("request_hash")
        state = row.get("state")
        body = _decode_body(row.get("body"))
        raw_status = row.get("status_code")
        status_code = int(raw_status) if raw_status is not None else 200
    except Exception:
        logger.warning("Idempotency Postgres row invalid (fail-open)", exc_info=True)
        return None
    if existing_hash != request_hash:
        raise _conflict(
            "Idempotency-Key was already used with a different request body.",
            "idempotency_key_conflict",
        )
    if state == STATE_COMPLETED and isinstance(body, dict):
        return IdempotencyRecord(
            state=STATE_COMPLETED,
            request_hash=request_hash,
            status_code=status_code,
            body=body,
        )
    return IdempotencyRecord(state=STATE_IN_PROGRESS, request_hash=request_hash)


async def peek_idempotent_request(
    redis_service: Any,
    *,
    owner: str,
    idempotency_key: str,
    request_hash: str,
    session_factory: Any = None,
) -> IdempotencyRecord | None:
    """Read existing record. No mutation. Fails open when store unavailable."""
    if not config.IDEMPOTENCY_ENABLED:
        return None
    redis = getattr(redis_service, "redis", None) if redis_service is not None else None
    if redis is None:
        if session_factory is None:
            return None
        return await _peek_postgres(
            session_factory,
            owner=owner,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
    key = _redis_key(owner, idempotency_key)
    try:
        existing = await _load_record(redis, key)
    except Exception:
        logger.warning("Idempotency read failed (fail-open)", exc_info=True)
        return None
    if not existing:
        return None
    if existing.get("request_hash") != request_hash:
        raise _conflict(
            "Idempotency-Key was already used with a different request body.",
            "idempotency_key_conflict",
        )
    if existing.get("state") == STATE_COMPLETED and isinstance(
        existing.get("body"), dict
    ):
        return IdempotencyRecord(
            state=STATE_COMPLETED,
            request_hash=request_hash,
            status_code=int(existing.get("status_code") or 200),
            body=existing["body"],
        )
    return IdempotencyRecord(state=STATE_IN_PROGRESS, request_hash=request_hash)


async def claim_idempotent_request(
    redis_service: Any,
    *,
    owner: str,
    idempotency_key: str,
    request_hash: str,
    session_factory: Any = None,
) -> bool:
    """Claim the key for in-progress execution. Returns True if claimed."""
    if not config.IDEMPOTENCY_ENABLED:
        return False
    redis = getattr(redis_service, "redis", None) if redis_service is not None else None
    if redis is None:
        if session_factory is None:
            return False
        ttl = max(1, int(config.IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS))
        try:
            return await asyncio.to_thread(
                _pg_claim,
                session_factory,
                owner_hash=_owner_hash(owner),
                key_hash=_key_hash(idempotency_key),
                request_hash=request_hash,
                ttl_seconds=ttl,
            )
        except Exception:
            logger.warning(
                "Idempotency Postgres claim failed (fail-open)", exc_info=True
            )
            return False
    key = _redis_key(owner, idempotency_key)
    record = {"state": STATE_IN_PROGRESS, "request_hash": request_hash}
    try:
        created = await redis.set(
            key,
            json.dumps(record),
            ex=max(1, int(config.IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS)),
            nx=True,
        )
        return bool(created)
    except Exception:
        logger.warning("Idempotency claim failed (fail-open)", exc_info=True)
        return False


async def begin_idempotent_request(
    redis_service: Any,
    *,
    tenant_id: str | None = None,
    owner: str | None = None,
    idempotency_key: str,
    request_hash: str,
    session_factory: Any = None,
) -> IdempotencyRecord | None:
    """Back-compat wrapper: peek then claim."""
    resolved_owner = owner or tenant_id or "anonymous"
    existing = await peek_idempotent_request(
        redis_service,
        owner=resolved_owner,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        session_factory=session_factory,
    )
    if existing is not None:
        if existing.state == STATE_IN_PROGRESS:
            raise _conflict(
                "A request with this Idempotency-Key is already in progress.",
                "idempotency_key_in_progress",
            )
        return existing
    claimed = await claim_idempotent_request(
        redis_service,
        owner=resolved_owner,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        session_factory=session_factory,
    )
    if claimed:
        return None
    existing = await peek_idempotent_request(
        redis_service,
        owner=resolved_owner,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        session_factory=session_factory,
    )
    if existing is None:
        return None
    if existing.state == STATE_IN_PROGRESS:
        raise _conflict(
            "A request with this Idempotency-Key is already in progress.",
            "idempotency_key_in_progress",
        )
    return existing


async def complete_idempotent_request(
    redis_service: Any,
    *,
    tenant_id: str | None = None,
    owner: str | None = None,
    idempotency_key: str,
    request_hash: str,
    status_code: int,
    body: dict[str, Any],
    session_factory: Any = None,
) -> None:
    if not config.IDEMPOTENCY_ENABLED:
        return
    redis = getattr(redis_service, "redis", None) if redis_service is not None else None
    resolved_owner = owner or tenant_id or "anonymous"
    if redis is None:
        if session_factory is None:
            return
        ttl = max(1, int(config.IDEMPOTENCY_TTL_SECONDS))
        try:
            await asyncio.to_thread(
                _pg_complete,
                session_factory,
                owner_hash=_owner_hash(resolved_owner),
                key_hash=_key_hash(idempotency_key),
                request_hash=request_hash,
                status_code=int(status_code),
                body=body,
                ttl_seconds=ttl,
            )
        except Exception:
            logger.warning("Idempotency Postgres store failed (ignored)", exc_info=True)
        return
    key = _redis_key(resolved_owner, idempotency_key)
    record = {
        "state": STATE_COMPLETED,
        "request_hash": request_hash,
        "status_code": status_code,
        "body": body,
    }
    try:
        await redis.set(
            key,
            json.dumps(record, default=str),
            ex=max(1, int(config.IDEMPOTENCY_TTL_SECONDS)),
        )
    except Exception:
        logger.warning("Idempotency store failed (ignored)", exc_info=True)


async def clear_in_progress_idempotent_request(
    redis_service: Any,
    *,
    tenant_id: str | None = None,
    owner: str | None = None,
    idempotency_key: str,
    request_hash: str,
    session_factory: Any = None,
) -> None:
    """Allow retry after a failed in-progress attempt."""
    if not config.IDEMPOTENCY_ENABLED:
        return
    redis = getattr(redis_service, "redis", None) if redis_service is not None else None
    resolved_owner = owner or tenant_id or "anonymous"
    if redis is None:
        if session_factory is None:
            return
        try:
            await asyncio.to_thread(
                _pg_clear,
                session_factory,
                owner_hash=_owner_hash(resolved_owner),
                key_hash=_key_hash(idempotency_key),
                request_hash=request_hash,
            )
        except Exception:
            logger.warning("Idempotency Postgres clear failed (ignored)", exc_info=True)
        return
    key = _redis_key(resolved_owner, idempotency_key)
    try:
        existing = await _load_record(redis, key)
        if not existing:
            return
        if (
            existing.get("state") == STATE_IN_PROGRESS
            and existing.get("request_hash") == request_hash
        ):
            await redis.delete(key)
    except Exception:
        logger.warning("Idempotency clear failed (ignored)", exc_info=True)


def _conflict(message: str, code: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"message": message, "error_code": code},
    )


def _error_body(
    path: str, status_code: int, message: str, *, code: str, param: str | None = None
) -> dict[str, Any]:
    surface = surface_for_path(path)
    if surface == "anthropic":
        err_type = "invalid_request_error" if status_code < 500 else "api_error"
        return {"type": "error", "error": {"type": err_type, "message": message}}
    # OpenAI/default
    err_type = "invalid_request_error"
    if status_code == 409:
        err_type = "invalid_request_error"
    body: dict[str, Any] = {
        "error": {
            "message": message,
            "type": err_type,
            "param": param,
            "code": code,
        }
    }
    return body


def error_response(
    path: str, status_code: int, message: str, *, code: str, param: str | None = None
) -> JSONResponse:
    headers = {
        EchoGateHeaders.ERROR_CODE: code,
        EchoGateHeaders.GATEWAY_DEGRADATION: "none",
    }
    return JSONResponse(
        status_code=status_code,
        content=_error_body(path, status_code, message, code=code, param=param),
        headers=headers,
    )


def replay_response(path: str, record: IdempotencyRecord) -> JSONResponse:
    headers = {EchoGateHeaders.IDEMPOTENCY_REPLAY: "true"}
    if surface_for_path(path) == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
    return JSONResponse(
        status_code=record.status_code or 200,
        content=record.body or {},
        headers=headers,
    )


class IdempotencyMiddleware:
    """Pre-quota idempotency for non-streaming completion endpoints.

    Runs after tenant context is established and before route dependencies
    (quota/billing). Replays stored successful responses and rejects
    conflicting/in-progress duplicates without consuming quota or calling
    providers.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "GET").upper()
        path = (scope.get("path") or "").rstrip("/") or "/"
        if method != "POST" or path not in _TARGET_PATHS:
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        raw_key = headers.get("idempotency-key")
        if raw_key is None:
            await self.app(scope, receive, send)
            return

        try:
            idem_key = idempotency_key_from_header(raw_key)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            response = error_response(
                path,
                exc.status_code,
                str(detail.get("message") or "Invalid Idempotency-Key."),
                code=str(detail.get("error_code") or "invalid_idempotency_key"),
                param=str(detail.get("param") or "Idempotency-Key"),
            )
            await response(scope, receive, send)
            return

        if not idem_key or not config.IDEMPOTENCY_ENABLED:
            await self.app(scope, receive, send)
            return

        body = b""
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] != "http.request":
                continue
            body += message.get("body", b"")
            more_body = message.get("more_body", False)

        async def receive_replay():
            nonlocal body
            if body is None:
                return {"type": "http.request", "body": b"", "more_body": False}
            msg = {"type": "http.request", "body": body, "more_body": False}
            body = None
            return msg

        # Parse stream flag; reject idempotency+stream before quota/provider.
        is_stream = False
        parsed_body: Any = None
        try:
            parsed_body = json.loads(body.decode("utf-8")) if body else {}
            if isinstance(parsed_body, dict):
                is_stream = bool(parsed_body.get("stream"))
        except Exception:
            parsed_body = None

        if is_stream:
            response = error_response(
                path,
                status.HTTP_400_BAD_REQUEST,
                "Idempotency-Key is not supported for streaming requests; retry without stream or omit Idempotency-Key.",
                code="idempotency_stream_not_supported",
                param="stream",
            )
            await response(scope, receive_replay, send)
            return

        try:
            from app.core.dependencies import DependencyContainer, get_redis_service

            app = scope.get("app")
            override = getattr(app, "dependency_overrides", {}).get(get_redis_service)
            if override is not None:
                redis_service = override()
                if asyncio.iscoroutine(redis_service):
                    redis_service = await redis_service
            else:
                redis_service = await DependencyContainer.get_redis_service(ping=False)
        except Exception:
            redis_service = None

        session_factory = _resolve_session_factory(scope)

        owner = owner_from_scope(scope)
        request_hash = build_request_hash_from_body_bytes(
            body, endpoint=path, owner=owner
        )

        try:
            existing = await peek_idempotent_request(
                redis_service,
                owner=owner,
                idempotency_key=idem_key,
                request_hash=request_hash,
                session_factory=session_factory,
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            response = error_response(
                path,
                exc.status_code,
                str(detail.get("message") or "Idempotency conflict."),
                code=str(detail.get("error_code") or "idempotency_conflict"),
            )
            await response(scope, receive_replay, send)
            return

        if existing is not None and existing.state == STATE_COMPLETED:
            response = replay_response(path, existing)
            await response(scope, receive_replay, send)
            return
        if existing is not None and existing.state == STATE_IN_PROGRESS:
            response = error_response(
                path,
                status.HTTP_409_CONFLICT,
                "A request with this Idempotency-Key is already in progress.",
                code="idempotency_key_in_progress",
            )
            await response(scope, receive_replay, send)
            return

        claimed = await claim_idempotent_request(
            redis_service,
            owner=owner,
            idempotency_key=idem_key,
            request_hash=request_hash,
            session_factory=session_factory,
        )
        has_store = (
            redis_service is not None
            and getattr(redis_service, "redis", None) is not None
        ) or session_factory is not None
        if not claimed and has_store:
            # Race or existing record appeared after peek.
            try:
                raced = await peek_idempotent_request(
                    redis_service,
                    owner=owner,
                    idempotency_key=idem_key,
                    request_hash=request_hash,
                    session_factory=session_factory,
                )
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {}
                response = error_response(
                    path,
                    exc.status_code,
                    str(detail.get("message") or "Idempotency conflict."),
                    code=str(detail.get("error_code") or "idempotency_conflict"),
                )
                await response(scope, receive_replay, send)
                return
            if raced is not None and raced.state == STATE_COMPLETED:
                await replay_response(path, raced)(scope, receive_replay, send)
                return
            if raced is not None and raced.state == STATE_IN_PROGRESS:
                await error_response(
                    path,
                    status.HTTP_409_CONFLICT,
                    "A request with this Idempotency-Key is already in progress.",
                    code="idempotency_key_in_progress",
                )(scope, receive_replay, send)
                return
            # fail-open: could not claim/read coherently

        state = scope.setdefault("state", {})
        state["idempotency_key"] = idem_key
        state["idempotency_owner"] = owner
        state["idempotency_hash"] = request_hash
        state["idempotency_claimed"] = bool(claimed)

        status_code: int | None = None
        resp_headers: list[tuple[bytes, bytes]] = []
        body_parts: list[bytes] = []

        async def send_capture(message):
            nonlocal status_code, resp_headers
            if message["type"] == "http.response.start":
                status_code = message.get("status")
                resp_headers = list(message.get("headers") or [])
                await send(message)
                return
            if message["type"] == "http.response.body":
                if status_code == 200 and claimed:
                    body_parts.append(message.get("body", b""))
                    if not message.get("more_body", False):
                        try:
                            full = b"".join(body_parts)
                            payload = json.loads(full.decode("utf-8")) if full else None
                            if isinstance(payload, dict):
                                await complete_idempotent_request(
                                    redis_service,
                                    owner=owner,
                                    idempotency_key=idem_key,
                                    request_hash=request_hash,
                                    status_code=200,
                                    body=payload,
                                    session_factory=session_factory,
                                )
                        except Exception:
                            logger.warning(
                                "Idempotency completion capture failed (clearing in-progress)",
                                exc_info=True,
                            )
                            await clear_in_progress_idempotent_request(
                                redis_service,
                                owner=owner,
                                idempotency_key=idem_key,
                                request_hash=request_hash,
                                session_factory=session_factory,
                            )
                elif claimed and status_code is not None and status_code >= 400:
                    # Let failed attempts retry.
                    await clear_in_progress_idempotent_request(
                        redis_service,
                        owner=owner,
                        idempotency_key=idem_key,
                        request_hash=request_hash,
                        session_factory=session_factory,
                    )
                await send(message)
                return
            await send(message)

        try:
            await self.app(scope, receive_replay, send_capture)
        except Exception:
            if claimed:
                await clear_in_progress_idempotent_request(
                    redis_service,
                    owner=owner,
                    idempotency_key=idem_key,
                    request_hash=request_hash,
                    session_factory=session_factory,
                )
            raise
