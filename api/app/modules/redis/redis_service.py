import logging

from redis import asyncio as aioredis

from app.core.config import config
from app.core.degradation import mark_cache_degraded
from app.core.logger import log_latency

logger = logging.getLogger(__name__)


class RedisService:
    def __init__(self, redis_url: str | None = None):
        resolved_url = (redis_url if redis_url is not None else config.REDIS_URL) or ""
        self.redis_url = resolved_url.strip()
        self.ttl = int(config.REDIS_TTL)
        if not self.redis_url:
            self.redis = None
            logger.info("REDIS_URL is empty; Redis client disabled (fail-open mode).")
            return
        self.redis = aioredis.from_url(
            self.redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        logger.info(f"Connecting to Redis at {self.redis_url}")

    async def ping(self):
        if self.redis is None:
            return
        try:
            if await self.redis.ping():
                logger.info("Redis connection is successful")
        except Exception as e:
            logger.error(f"Error in Redis connection: {e}")

    @log_latency()
    async def get(self, key: str) -> str | None:
        """Retrieve an exact match from Redis cache."""
        if self.redis is None:
            return None
        try:
            cached_data = await self.redis.get(key)
            if cached_data:
                logger.info("Redis exact cache hit!")
                return cached_data
        except Exception as e:
            logger.error(f"Failed to get data from Redis: {e}")
            mark_cache_degraded("redis_read_failed")

        return None

    @log_latency()
    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        """Cache the exact response for a prompt in Redis."""
        if self.redis is None:
            return None
        try:
            expire_time = ttl if ttl is not None else self.ttl
            logger.info("Successfully saved exact match to Redis")
            response = await self.redis.set(key, value, ex=expire_time)
            return response
        except Exception as e:
            logger.error(f"Failed to save data to Redis: {e}")

        return None

    @log_latency()
    async def delete(self, key: str) -> None:
        """Delete a key from Redis cache."""
        if self.redis is None:
            return None
        try:
            return await self.redis.delete(key)
        except Exception as e:
            logger.error(f"Failed to delete key from Redis: {e}")
            return None

    async def scan_keys(
        self,
        *,
        match: str = "*",
        count: int = 500,
        max_keys: int = 10_000,
    ) -> list[str]:
        """Return up to ``max_keys`` keys matching ``match`` for maintenance sweeps."""
        if self.redis is None:
            return []
        if max_keys <= 0:
            return []
        try:
            keys: list[str] = []
            async for key in self.redis.scan_iter(match=match, count=count):
                keys.append(key)
                if len(keys) >= max_keys:
                    logger.warning(
                        "Redis scan_keys hit max_keys=%s; continuing later sweep",
                        max_keys,
                    )
                    break
            return keys
        except Exception as e:
            logger.error(f"Failed to scan Redis keys: {e}")
            mark_cache_degraded("redis_scan_failed")
            return []

    async def close(self):
        """Close Redis connection."""
        if self.redis is None:
            return
        if hasattr(self.redis, "aclose"):
            await self.redis.aclose()
        else:
            await self.redis.close()

    async def expire(self, key: str, seconds: int):
        if self.redis is None:
            return None
        try:
            return await self.redis.expire(key, seconds)
        except Exception as e:
            logger.error(f"Failed to expire key in Redis: {e}")

        return None

    async def incr(self, key: str):
        if self.redis is None:
            return None
        try:
            return await self.redis.incr(key)
        except Exception as e:
            logger.error(f"Failed to increment key in Redis: {e}")

        return None

    async def remaining_ttl(self, key: str) -> int | None:
        """Remaining TTL in seconds (-2 missing key, -1 no expiry), or None on error.

        Named `remaining_ttl`, not `ttl`: the instance already carries a `ttl`
        attribute (the default cache TTL), which would shadow a method of that name.
        """
        if self.redis is None:
            return None
        try:
            return await self.redis.ttl(key)
        except Exception as e:
            logger.error(f"Failed to read TTL for {key} from Redis: {e}")

        return None

    async def incr_with_ttl(self, key: str, ttl: int) -> int | None:
        """
        Increment a counter and guarantee the key always has a TTL.

        INCR and EXPIRE (NX) are sent in a single pipeline so a counter can never
        be left permanent (which would otherwise lock out a rate-limited key
        forever) if the process dies between the two commands.
        """
        if self.redis is None:
            return None
        try:
            pipe = self.redis.pipeline()
            pipe.incr(key)
            pipe.expire(key, ttl, nx=True)
            results = await pipe.execute()
            return results[0]
        except Exception as e:
            logger.error(f"Failed to increment {key} with TTL in Redis: {e}")

        return None

    async def incrby(self, key: str, amount: int):
        if self.redis is None:
            return None
        try:
            return await self.redis.incrby(key, amount)
        except Exception as e:
            logger.error(f"Failed to increment key in Redis: {e}")

        return None

    async def incrby_with_ttl(self, key: str, amount: int, ttl: int) -> int | None:
        """Increment a counter by ``amount`` and guarantee the key has a TTL."""
        if self.redis is None:
            return None
        try:
            pipe = self.redis.pipeline()
            pipe.incrby(key, amount)
            pipe.expire(key, ttl, nx=True)
            results = await pipe.execute()
            return results[0]
        except Exception as e:
            logger.error(
                f"Failed to increment {key} by {amount} with TTL in Redis: {e}"
            )

        return None

    async def decr(self, key: str):
        if self.redis is None:
            return None
        try:
            return await self.redis.decr(key)
        except Exception as e:
            logger.error(f"Failed to decrement key in Redis: {e}")

        return None

    async def decrby(self, key: str, amount: int):
        if self.redis is None:
            return None
        try:
            return await self.redis.decrby(key, amount)
        except Exception as e:
            logger.error(f"Failed to decrement key in Redis: {e}")

        return None
