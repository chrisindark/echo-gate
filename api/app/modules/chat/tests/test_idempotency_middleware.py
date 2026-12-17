import unittest
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from starlette.testclient import TestClient

from app.core.dependencies import (
    get_llm_quota_service,
    get_llm_router_service,
    get_redis_service,
)
from app.core.idempotency import IdempotencyMiddleware
from app.core.middlewares import TenantContextMiddleware, UserMiddleware
from app.modules.chat.chat_controller import api_v1_router
from app.modules.chat.chat_schema import (
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    Usage,
)


class FakeRedis:
    def __init__(self):
        self.store = {}

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def get(self, key):
        return self.store.get(key)

    async def delete(self, key):
        return 1 if self.store.pop(key, None) is not None else 0


class FakeRedisService:
    def __init__(self):
        self.redis = FakeRedis()


def _response():
    return ChatCompletionResponse(
        id="chatcmpl-1",
        created=1,
        model="gpt-4o-mini",
        choices=[
            Choice(
                index=0,
                message=ChatMessage(role="assistant", content="ok"),
                finish_reason="stop",
            )
        ],
        usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


class TestIdempotencyMiddleware(unittest.TestCase):
    def _app(self, redis_service):
        app = FastAPI()
        app.add_middleware(UserMiddleware)
        app.add_middleware(IdempotencyMiddleware)
        app.add_middleware(TenantContextMiddleware)
        app.include_router(api_v1_router)
        app.dependency_overrides[get_redis_service] = lambda: redis_service
        quota = MagicMock()
        quota.check_quota = AsyncMock(return_value=None)
        app.dependency_overrides[get_llm_quota_service] = lambda: quota
        router = MagicMock()
        router.generate_completion = AsyncMock(return_value=_response())
        app.dependency_overrides[get_llm_router_service] = lambda: router
        return app, router

    def test_replays_same_key_same_body(self):
        redis_service = FakeRedisService()
        app, router = self._app(redis_service)
        payload = {
            "service_name": "openai",
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
        }
        headers = {"Idempotency-Key": "k1"}
        with TestClient(app) as client:
            r1 = client.post("/api/v1/chat/completions", json=payload, headers=headers)
            r2 = client.post("/api/v1/chat/completions", json=payload, headers=headers)

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json()["id"], r2.json()["id"])
        self.assertEqual(r2.headers.get("x-echogate-idempotency-replay"), "true")
        self.assertEqual(router.generate_completion.await_count, 1)

    def test_same_key_different_body_conflicts(self):
        redis_service = FakeRedisService()
        app, _router = self._app(redis_service)
        headers = {"Idempotency-Key": "k2"}
        with TestClient(app) as client:
            r1 = client.post(
                "/api/v1/chat/completions",
                json={
                    "service_name": "openai",
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "a"}],
                },
                headers=headers,
            )
            r2 = client.post(
                "/api/v1/chat/completions",
                json={
                    "service_name": "openai",
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "b"}],
                },
                headers=headers,
            )

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(r2.json()["error"]["code"], "idempotency_key_conflict")

    def test_streaming_with_idempotency_key_rejected(self):
        redis_service = FakeRedisService()
        app, router = self._app(redis_service)
        payload = {
            "service_name": "openai",
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        }
        with TestClient(app) as client:
            r = client.post(
                "/api/v1/chat/completions",
                json=payload,
                headers={"Idempotency-Key": "k3"},
            )

        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["code"], "idempotency_stream_not_supported")
        router.generate_completion.assert_not_called()


if __name__ == "__main__":
    unittest.main()
