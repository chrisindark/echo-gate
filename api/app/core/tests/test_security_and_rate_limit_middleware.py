"""Security headers, request body limits, and generic IP rate limiting."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.core.constants import EchoGateHeaders, ErrorCode
from app.core.middlewares import (
    RequestBodyLimitMiddleware,
    RequestRateLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.main import app


def _limited_app(max_requests=2, window_seconds=60):
    test_app = FastAPI()
    test_app.add_middleware(
        RequestRateLimitMiddleware,
        enabled=True,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )
    test_app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://client.example"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @test_app.get("/limited")
    def limited():
        return {"ok": True}

    @test_app.get("/api/v1/health")
    def health():
        return {"status": "healthy"}

    @test_app.post("/api/v1/chat/completions")
    def completion():
        return {"ok": True}

    return test_app


def test_security_headers_are_applied_to_api_responses():
    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in response.headers["permissions-policy"]
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["strict-transport-security"] == "max-age=31536000"


def test_security_headers_allow_swagger_ui_assets():
    test_app = FastAPI()
    test_app.add_middleware(SecurityHeadersMiddleware, enabled=True)

    @test_app.get("/docs")
    def docs():
        return {"ok": True}

    response = TestClient(test_app).get("/docs")
    assert response.status_code == 200
    assert "cdn.jsdelivr.net" in response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_generic_rate_limit_returns_429_with_headers_and_cors():
    client = TestClient(_limited_app(max_requests=2))
    first = client.get("/limited")
    second = client.get("/limited")
    third = client.get("/limited", headers={"Origin": "https://client.example"})

    assert first.status_code == 200
    assert first.headers["x-ratelimit-limit"] == "2"
    assert first.headers["x-ratelimit-remaining"] == "1"
    assert second.status_code == 200
    assert second.headers["x-ratelimit-remaining"] == "0"

    assert third.status_code == 429
    assert third.headers["x-ratelimit-remaining"] == "0"
    assert int(third.headers["retry-after"]) >= 1
    assert third.headers[EchoGateHeaders.ERROR_CODE] == ErrorCode.REQUEST_RATE_LIMITED
    assert third.headers["access-control-allow-origin"] == "https://client.example"
    assert "rate limit" in third.json()["detail"].lower()


def test_generic_rate_limit_uses_provider_error_envelope_for_completions():
    client = TestClient(_limited_app(max_requests=1))
    assert client.post("/api/v1/chat/completions", json={}).status_code == 200
    blocked = client.post("/api/v1/chat/completions", json={})
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["error"]["type"] == "rate_limit_error"
    assert body["error"]["code"] == ErrorCode.REQUEST_RATE_LIMITED


def test_generic_rate_limit_exempts_health_endpoints():
    client = TestClient(_limited_app(max_requests=1))
    for _ in range(4):
        assert client.get("/api/v1/health").status_code == 200


def test_rate_limit_is_scoped_by_client_ip():
    app_a = _limited_app(max_requests=1)
    test_client = TestClient(app_a)
    assert test_client.get("/limited").status_code == 200
    assert test_client.get("/limited").status_code == 429
    forwarded = test_client.get("/limited", headers={"X-Forwarded-For": "203.0.113.9"})
    assert forwarded.status_code == 200


def test_request_body_limit_rejects_oversized_payloads():
    test_app = FastAPI()
    test_app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=16)

    @test_app.post("/limited")
    def limited():
        return {"ok": True}

    @test_app.post("/api/v1/chat/completions")
    def completion():
        return {"ok": True}

    client = TestClient(test_app)
    ok = client.post("/limited", content=b"small")
    assert ok.status_code == 200
    rejected = client.post("/limited", content=b"x" * 32)
    assert rejected.status_code == 413
    assert rejected.headers[EchoGateHeaders.ERROR_CODE] == (
        ErrorCode.REQUEST_BODY_TOO_LARGE
    )
    completion_rejected = client.post("/api/v1/chat/completions", content=b"x" * 32)
    assert completion_rejected.status_code == 413
    assert completion_rejected.json()["error"]["code"] == (
        ErrorCode.REQUEST_BODY_TOO_LARGE
    )


def test_request_body_limit_counts_chunked_body_without_content_length():
    test_app = FastAPI()
    test_app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=8)

    @test_app.post("/limited")
    def limited():
        return {"ok": True}

    def chunks():
        yield b"1234"
        yield b"56789"

    client = TestClient(test_app)
    response = client.post("/limited", content=chunks())
    assert response.status_code == 413
