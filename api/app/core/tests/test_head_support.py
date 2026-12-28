"""HEAD support for uptime monitors.

FastAPI/Starlette does not auto-map HEAD onto GET routes, which made uptime
probes receive 405. The outer HEAD middleware must preserve GET status/headers
while sending no body.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.parametrize(
    "path",
    ["/", "/live", "/api/v1/health", "/api/v1/health/deps", "/health/deps"],
)
def test_head_mirrors_get_status_headers_and_empty_body(path):
    client = TestClient(app, raise_server_exceptions=False)
    get_resp = client.get(path)
    head_resp = client.head(path)

    assert head_resp.status_code == get_resp.status_code
    assert head_resp.status_code != 405
    assert head_resp.content == b""
    assert head_resp.headers.get("content-type") == get_resp.headers.get("content-type")
    assert head_resp.headers.get("content-length") == get_resp.headers.get(
        "content-length"
    )
    assert head_resp.headers.get("x-request-id")


def test_head_missing_path_returns_404_without_body():
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.head("/does-not-exist")
    assert resp.status_code == 404
    assert resp.content == b""


def test_head_does_not_turn_post_only_endpoint_into_get():
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.head("/api/v1/chat/completions")
    assert resp.status_code == 405
    assert resp.content == b""


def test_head_metrics_is_empty_body():
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.head("/metrics")
    assert resp.status_code == 200
    assert resp.content == b""
    assert "text/plain" in resp.headers["content-type"]
