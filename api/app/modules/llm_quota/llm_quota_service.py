import asyncio
import logging
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import or_, text
from sqlalchemy.orm import Session

from app.core.constants import EchoGateHeaders
from app.core.database import SessionFactory, SessionLocal
from app.core.events import emit_quota_exceeded
from app.core.metrics import record_quota_rejection
from app.modules.llm_quota.llm_quota_model import LlmQuotaRule
from app.modules.redis.redis_service import RedisService

logger = logging.getLogger(__name__)

#: Counter window used by the RPM/TPM Redis keys. Advertised in reset headers.
QUOTA_WINDOW_SECONDS = 60

_MISSING = object()

# The Postgres fallback increments with one atomic statement so concurrent
# requests sharing a bucket cannot lose increments via read-then-write. The
# CASE clauses reset the counter when its 60-second window has expired.
_PG_UPSERT_COUNTER_SQL = text(
    """
    INSERT INTO llm_quota_counters
        (counter_key, window_start, expires_at, count, updated_at)
    VALUES
        (
            :counter_key,
            now(),
            now() + (CAST(:window_seconds AS integer) * INTERVAL '1 second'),
            :amount,
            now()
        )
    ON CONFLICT (counter_key) DO UPDATE SET
        count = CASE
            WHEN llm_quota_counters.expires_at <= now() THEN :amount
            ELSE llm_quota_counters.count + :amount
        END,
        window_start = CASE
            WHEN llm_quota_counters.expires_at <= now() THEN now()
            ELSE llm_quota_counters.window_start
        END,
        expires_at = CASE
            WHEN llm_quota_counters.expires_at <= now()
                THEN now() + (CAST(:window_seconds AS integer) * INTERVAL '1 second')
            ELSE llm_quota_counters.expires_at
        END,
        updated_at = now()
    RETURNING
        count,
        GREATEST(
            1,
            LEAST(
                CAST(:window_seconds AS integer),
                CEIL(EXTRACT(EPOCH FROM (expires_at - now())))::int
            )
        ) AS reset_seconds
    """
)

_PG_READ_COUNTER_SQL = text(
    """
    SELECT
        count,
        GREATEST(
            1,
            LEAST(
                CAST(:window_seconds AS integer),
                CEIL(EXTRACT(EPOCH FROM (expires_at - now())))::int
            )
        ) AS reset_seconds
    FROM llm_quota_counters
    WHERE counter_key = :counter_key AND expires_at > now()
    """
)


@dataclass(frozen=True)
class QuotaStatus:
    """Per-request view of the caller's rate-limit budget.

    Returned by :meth:`LlmQuotaService.check_quota` so the guard can advertise
    the remaining budget to downstream clients instead of only failing them.
    ``remaining_*`` already accounts for the request being served.
    """

    limit_requests: int
    remaining_requests: int
    reset_requests_seconds: int
    limit_tokens: int
    remaining_tokens: int
    reset_tokens_seconds: int

    def to_headers(self) -> dict[str, str]:
        return {
            EchoGateHeaders.RATE_LIMIT_LIMIT_REQUESTS: str(self.limit_requests),
            EchoGateHeaders.RATE_LIMIT_REMAINING_REQUESTS: str(self.remaining_requests),
            EchoGateHeaders.RATE_LIMIT_RESET_REQUESTS: str(self.reset_requests_seconds),
            EchoGateHeaders.RATE_LIMIT_LIMIT_TOKENS: str(self.limit_tokens),
            EchoGateHeaders.RATE_LIMIT_REMAINING_TOKENS: str(self.remaining_tokens),
            EchoGateHeaders.RATE_LIMIT_RESET_TOKENS: str(self.reset_tokens_seconds),
        }

    def retry_after(self, *, tokens: bool = False) -> int:
        """Seconds a throttled client should wait before retrying."""
        reset = self.reset_tokens_seconds if tokens else self.reset_requests_seconds
        return max(int(reset), 1)


@dataclass(frozen=True)
class QuotaSnapshot:
    """Read-only caller quota view for preflight/UI display."""

    status: QuotaStatus
    uses_defaults: bool
    available: bool


class LlmQuotaService:
    redis_service: RedisService
    _session_factory: SessionFactory | None
    _db_session: Session | None

    # Rule lookups are shared across instances and cached briefly: the admin
    # surface invalidates them on every write, so the TTL only bounds staleness
    # from out-of-band database edits.
    _limits_cache: dict[
        tuple, tuple[float, tuple[int | None, int | None, int | None]]
    ] = {}
    _limits_cache_ttl_seconds = 15.0

    @classmethod
    def clear_limits_cache(cls) -> None:
        cls._limits_cache.clear()

    def __init__(
        self,
        redis_service: RedisService,
        session_factory: SessionFactory | Session | None = None,
        db_session: Session | None = None,
    ):
        self.redis_service = redis_service
        if isinstance(session_factory, Session):
            db_session = session_factory
            session_factory = None

        if session_factory is None and db_session is None:
            session_factory = SessionLocal

        self._session_factory = session_factory
        self._db_session = db_session

    @contextmanager
    def _get_session(self) -> Generator[Session, None, None]:
        if self._db_session is not None:
            yield self._db_session
        elif self._session_factory is not None:
            with self._session_factory() as s:
                yield s
        else:
            with SessionLocal() as s:
                yield s

    def _redis_client_disabled(self) -> bool:
        """True when Redis is explicitly disabled (no client configured)."""
        if self.redis_service is None:
            return True
        client = getattr(self.redis_service, "redis", _MISSING)
        return client is None

    @staticmethod
    def _parse_counter_row(row: object) -> tuple[int, int]:
        if not isinstance(row, Mapping):
            raise RuntimeError("Unexpected Postgres quota counter row")
        count = row["count"]
        reset_seconds = row["reset_seconds"]
        if isinstance(count, bool) or not isinstance(count, int):
            raise RuntimeError(f"Invalid Postgres quota counter count: {count!r}")
        if isinstance(reset_seconds, bool) or not isinstance(reset_seconds, int):
            raise RuntimeError(
                f"Invalid Postgres quota counter reset: {reset_seconds!r}"
            )
        return count, max(1, min(QUOTA_WINDOW_SECONDS, reset_seconds))

    def _pg_increment_counter(
        self, session: Session, counter_key: str, amount: int
    ) -> tuple[int, int]:
        result = session.execute(
            _PG_UPSERT_COUNTER_SQL,
            {
                "counter_key": counter_key,
                "amount": amount,
                "window_seconds": QUOTA_WINDOW_SECONDS,
            },
        )
        row = result.mappings().first()
        return self._parse_counter_row(row)

    def _pg_read_counter(self, session: Session, counter_key: str) -> tuple[int, int]:
        result = session.execute(
            _PG_READ_COUNTER_SQL,
            {
                "counter_key": counter_key,
                "window_seconds": QUOTA_WINDOW_SECONDS,
            },
        )
        row = result.mappings().first()
        if row is None:
            return 0, QUOTA_WINDOW_SECONDS
        return self._parse_counter_row(row)

    def _pg_check_quota(self, rpm_key: str, tpm_key: str) -> tuple[int, int, int, int]:
        with self._get_session() as session:
            rpm, reset_rpm = self._pg_increment_counter(session, rpm_key, 1)
            tpm, reset_tpm = self._pg_read_counter(session, tpm_key)
            session.commit()
        return rpm, tpm, reset_rpm, reset_tpm

    def _pg_read_quota(self, rpm_key: str, tpm_key: str) -> tuple[int, int, int, int]:
        with self._get_session() as session:
            rpm, reset_rpm = self._pg_read_counter(session, rpm_key)
            tpm, reset_tpm = self._pg_read_counter(session, tpm_key)
        return rpm, tpm, reset_rpm, reset_tpm

    def _pg_record_tokens(self, tpm_key: str, total_tokens: int) -> None:
        with self._get_session() as session:
            self._pg_increment_counter(session, tpm_key, int(total_tokens))
            session.commit()

    def _query_applicable_limits(
        self,
        provider: str | None = None,
        model: str | None = None,
        user: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[int | None, int | None, int | None]:
        with self._get_session() as session:
            query = session.query(LlmQuotaRule).filter(LlmQuotaRule.is_active.is_(True))

            if provider:
                query = query.filter(
                    or_(
                        LlmQuotaRule.provider.is_(None),
                        LlmQuotaRule.provider == provider,
                    )
                )
            if model:
                query = query.filter(
                    or_(LlmQuotaRule.model.is_(None), LlmQuotaRule.model == model)
                )
            if user:
                query = query.filter(
                    or_(LlmQuotaRule.user_id.is_(None), LlmQuotaRule.user_id == user)
                )
            if tenant_id:
                query = query.filter(
                    or_(
                        LlmQuotaRule.tenant_id.is_(None),
                        LlmQuotaRule.tenant_id == tenant_id,
                    )
                )

            rules = query.all()

            max_rpm: int | None = None
            max_tpm: int | None = None
            max_concurrency: int | None = None

            for rule in rules:
                rule_max_rpm = getattr(rule, "max_rpm", None)
                if rule_max_rpm is not None and (
                    max_rpm is None or rule_max_rpm < max_rpm
                ):
                    max_rpm = int(rule_max_rpm)
                rule_max_tpm = getattr(rule, "max_tpm", None)
                if rule_max_tpm is not None and (
                    max_tpm is None or rule_max_tpm < max_tpm
                ):
                    max_tpm = int(rule_max_tpm)
                rule_max_concurrency = getattr(rule, "max_concurrency", None)
                if rule_max_concurrency is not None and (
                    max_concurrency is None or rule_max_concurrency < max_concurrency
                ):
                    max_concurrency = int(rule_max_concurrency)

            return max_rpm, max_tpm, max_concurrency

    async def get_applicable_limits(
        self,
        provider: str | None = None,
        model: str | None = None,
        user: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[int | None, int | None, int | None]:
        key = (provider, model, user, tenant_id)
        cached = self._limits_cache.get(key)
        now = time.monotonic()
        if cached is not None and cached[0] > now:
            return cached[1]

        limits = await asyncio.to_thread(
            self._query_applicable_limits,
            provider,
            model,
            user,
            tenant_id,
        )
        self._limits_cache[key] = (now + self._limits_cache_ttl_seconds, limits)
        return limits

    async def check_quota(
        self,
        api_key: str | None,
        provider: str | None = None,
        model: str | None = None,
        user: str | None = None,
        tenant_id: str | None = None,
        bucket_id: str | None = None,
    ) -> QuotaStatus:
        """Enforce RPM/TPM/budget limits for one request.

        ``bucket_id`` selects who shares a rate-limit counter. A keyed caller
        passes its API key (or leaves ``bucket_id`` unset), so two requests
        holding the same key share a bucket. Anonymous calls must pass a
        per-caller ``bucket_id`` fingerprint; without one they would all land
        in the historical shared ``rpm:None:...`` bucket and a single keyless
        caller could exhaust the default 10 RPM for every anonymous caller.
        ``api_key`` remains the identity for the paid ``budget:`` counter.

        Returns the post-increment budget so callers can advertise it in
        ``X-RateLimit-*`` headers. Raises 429/402 with the same headers when the
        request is refused, so a throttled client is told what to wait for.
        """
        max_rpm, max_tpm, _max_concurrency = await self.get_applicable_limits(
            provider, model, user, tenant_id
        )
        if max_rpm is None:
            max_rpm = 10  # Default RPM limit # move to config

        if max_tpm is None:
            max_tpm = 20000  # Default TPM limit # move to config

        redis_suffix = (
            f"{bucket_id or api_key}:{provider or 'any'}:{model or 'any'}:"
            f"{user or 'any'}"
        )
        rpm_key = f"rpm:{redis_suffix}"
        tpm_key = f"tpm:{redis_suffix}"

        budget: object = None
        rpm: object = 0
        tpm: object = 0
        redis_unavailable = self._redis_client_disabled()

        if not redis_unavailable:
            try:
                budget, rpm, tpm = await asyncio.gather(
                    self.redis_service.get(f"budget:{api_key}"),
                    self.redis_service.incr_with_ttl(rpm_key, QUOTA_WINDOW_SECONDS),
                    self.redis_service.get(tpm_key),
                )
            except Exception as e:
                logger.error(f"Error in check_quota asyncio.gather: {e}")
                budget, rpm, tpm = None, None, None
                redis_unavailable = True
            else:
                if rpm is None:
                    # RedisService returns None when Redis is disabled or the
                    # increment failed; a healthy INCR always returns a number.
                    redis_unavailable = True

        reset_rpm_seconds = QUOTA_WINDOW_SECONDS
        reset_tpm_seconds = QUOTA_WINDOW_SECONDS
        used_tpm = 0

        if redis_unavailable:
            try:
                (
                    rpm,
                    used_tpm,
                    reset_rpm_seconds,
                    reset_tpm_seconds,
                ) = await asyncio.to_thread(self._pg_check_quota, rpm_key, tpm_key)
            except Exception as e:
                logger.error(
                    f"Postgres quota fallback failed in check_quota (failing open): {e}"
                )
                rpm, used_tpm = 0, 0
        else:
            if tpm is None:
                tpm = 0

            # The window resets when the Redis keys expire. Read the live TTLs
            # after the increment so the advertised reset matches what Redis
            # enforces; a failure here only costs precision, never the request.
            reset_rpm_seconds, reset_tpm_seconds = await self._read_window_resets(
                rpm_key, tpm_key
            )

            try:
                used_tpm = int(float(tpm))
            except (TypeError, ValueError):
                logger.error(f"Error in check_quota TPM and MAX_TPM: {tpm} | {max_tpm}")
                used_tpm = 0

        quota = QuotaStatus(
            limit_requests=int(max_rpm),
            remaining_requests=max(0, int(max_rpm) - int(rpm)),
            reset_requests_seconds=reset_rpm_seconds,
            limit_tokens=int(max_tpm),
            remaining_tokens=max(0, int(max_tpm) - used_tpm),
            reset_tokens_seconds=reset_tpm_seconds,
        )

        def _emit_exceeded(
            reason: str,
            limit: int | None = None,
            used: int | None = None,
            retry_after_seconds: int | None = None,
        ) -> None:
            # Event bus seam: background-only, fail-open, and a no-op unless the
            # operator configured a destination for `quota.exceeded`. The API key
            # is deliberately not part of the payload.
            emit_quota_exceeded(
                reason=reason,
                tenant_id=tenant_id,
                user_id=user,
                provider=provider,
                model=model,
                limit=limit,
                used=used,
                retry_after_seconds=retry_after_seconds,
            )

        if rpm > max_rpm:
            _emit_exceeded(
                "rate_limit",
                limit=int(max_rpm),
                used=int(rpm),
                retry_after_seconds=quota.retry_after(),
            )
            record_quota_rejection("rpm")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded (Limit: {max_rpm} RPM)",
                headers={
                    **quota.to_headers(),
                    EchoGateHeaders.QUOTA_REASON: "rpm",
                    "Retry-After": str(quota.retry_after()),
                },
            )

        if used_tpm > max_tpm:
            _emit_exceeded(
                "token_limit",
                limit=int(max_tpm),
                used=used_tpm,
                retry_after_seconds=quota.retry_after(tokens=True),
            )
            record_quota_rejection("tpm")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Token rate limit exceeded (Limit: {max_tpm} TPM)",
                headers={
                    **quota.to_headers(),
                    EchoGateHeaders.QUOTA_REASON: "tpm",
                    "Retry-After": str(quota.retry_after(tokens=True)),
                },
            )

        try:
            budget_val = float(budget or "0")
        except (TypeError, ValueError):
            budget_val = 0

        if budget is not None and budget_val <= 0:
            _emit_exceeded("budget_exhausted")
            record_quota_rejection("budget")
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail="Payment Required: Budget exhausted",
                headers={
                    **quota.to_headers(),
                    EchoGateHeaders.QUOTA_REASON: "budget",
                },
            )

        return quota

    async def peek_quota(
        self,
        api_key: str | None,
        provider: str | None = None,
        model: str | None = None,
        user: str | None = None,
        tenant_id: str | None = None,
        bucket_id: str | None = None,
    ) -> QuotaSnapshot:
        """Read the caller's current quota window without incrementing it.

        Uses the same bucket key as :meth:`check_quota` so the UI preview
        matches the limits the guard will enforce. Redis failures fail open to
        a full remaining budget with ``available=False`` so the caller can
        still see configured limits.
        """
        max_rpm, max_tpm, _max_concurrency = await self.get_applicable_limits(
            provider, model, user, tenant_id
        )
        uses_defaults = max_rpm is None and max_tpm is None
        if max_rpm is None:
            max_rpm = 10
        if max_tpm is None:
            max_tpm = 20000

        redis_suffix = (
            f"{bucket_id or api_key}:{provider or 'any'}:{model or 'any'}:"
            f"{user or 'any'}"
        )
        rpm_key = f"rpm:{redis_suffix}"
        tpm_key = f"tpm:{redis_suffix}"

        available = True
        used_rpm = 0
        used_tpm = 0
        reset_rpm_seconds = QUOTA_WINDOW_SECONDS
        reset_tpm_seconds = QUOTA_WINDOW_SECONDS
        redis_unavailable = self._redis_client_disabled()

        if not redis_unavailable:
            try:
                raw_rpm, raw_tpm = await asyncio.gather(
                    self.redis_service.get(rpm_key),
                    self.redis_service.get(tpm_key),
                )
                raw_rpm_ttl, raw_tpm_ttl = await self._read_raw_window_resets(
                    rpm_key, tpm_key
                )
                if (
                    raw_rpm is None
                    and raw_tpm is None
                    and raw_rpm_ttl is None
                    and raw_tpm_ttl is None
                ):
                    # Every read came back empty with no TTL: a disabled or
                    # silently failing client, not an empty quota window.
                    redis_unavailable = True
                else:
                    used_rpm = max(0, int(float(raw_rpm or 0)))
                    used_tpm = max(0, int(float(raw_tpm or 0)))
                    reset_rpm_seconds = self._clamp_window_reset(raw_rpm_ttl)
                    reset_tpm_seconds = self._clamp_window_reset(raw_tpm_ttl)
            except Exception as e:
                logger.error(f"Error in peek_quota reading counters: {e}")
                redis_unavailable = True

        if redis_unavailable:
            try:
                (
                    used_rpm,
                    used_tpm,
                    reset_rpm_seconds,
                    reset_tpm_seconds,
                ) = await asyncio.to_thread(self._pg_read_quota, rpm_key, tpm_key)
            except Exception as e:
                logger.error(f"Postgres quota fallback failed in peek_quota: {e}")
                used_rpm = 0
                used_tpm = 0
                reset_rpm_seconds = QUOTA_WINDOW_SECONDS
                reset_tpm_seconds = QUOTA_WINDOW_SECONDS
                available = False

        status = QuotaStatus(
            limit_requests=int(max_rpm),
            remaining_requests=max(0, int(max_rpm) - used_rpm),
            reset_requests_seconds=reset_rpm_seconds,
            limit_tokens=int(max_tpm),
            remaining_tokens=max(0, int(max_tpm) - used_tpm),
            reset_tokens_seconds=reset_tpm_seconds,
        )
        return QuotaSnapshot(
            status=status, uses_defaults=uses_defaults, available=available
        )

    async def _read_raw_window_resets(
        self, rpm_key: str, tpm_key: str
    ) -> tuple[object, object]:
        ttl_fn = getattr(self.redis_service, "remaining_ttl", None)
        if ttl_fn is None:
            return None, None
        try:
            rpm_ttl, tpm_ttl = await asyncio.gather(ttl_fn(rpm_key), ttl_fn(tpm_key))
        except Exception as e:
            logger.error(f"Error reading quota window TTLs: {e}")
            return None, None
        return rpm_ttl, tpm_ttl

    @staticmethod
    def _clamp_window_reset(value: object) -> int:
        # Redis returns -2 for a missing key and -1 for a key without a TTL;
        # both mean "the window is not counting down", i.e. a full window.
        try:
            seconds = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return QUOTA_WINDOW_SECONDS
        if seconds < 0:
            return QUOTA_WINDOW_SECONDS
        return min(seconds, QUOTA_WINDOW_SECONDS)

    async def _read_window_resets(self, rpm_key: str, tpm_key: str) -> tuple[int, int]:
        """Seconds until the RPM/TPM windows reset, defaulting to a full window."""
        rpm_ttl, tpm_ttl = await self._read_raw_window_resets(rpm_key, tpm_key)
        return (
            self._clamp_window_reset(rpm_ttl),
            self._clamp_window_reset(tpm_ttl),
        )

    async def record_tokens(
        self,
        api_key: str,
        total_tokens: int,
        provider: str | None = None,
        model: str | None = None,
        user_id: str | None = None,
    ) -> None:
        redis_suffix = (
            f"{api_key}:{provider or 'any'}:{model or 'any'}:{user_id or 'any'}"
        )
        tpm_key = f"tpm:{redis_suffix}"

        recorded = False
        if not self._redis_client_disabled():
            # INCRBY + EXPIRE (NX) are pipelined so the key can never be left
            # with no TTL, which would otherwise let the token window grow
            # unbounded forever.
            try:
                recorded = (
                    await self.redis_service.incrby_with_ttl(
                        tpm_key, total_tokens, QUOTA_WINDOW_SECONDS
                    )
                    is not None
                )
            except Exception as e:
                logger.error(f"Error in record_tokens Redis increment: {e}")

        if not recorded:
            try:
                await asyncio.to_thread(self._pg_record_tokens, tpm_key, total_tokens)
            except Exception as e:
                logger.error(f"Postgres quota fallback failed in record_tokens: {e}")
