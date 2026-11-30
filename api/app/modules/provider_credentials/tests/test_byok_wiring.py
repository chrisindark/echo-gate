"""Tenant-aware availability and quota-skip wiring for BYOK."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import config
from app.core.guards import LlmQuotaGuard
from app.modules.llm.llm_provider_service import LlmProviderService


def test_byok_credential_makes_provider_available_in_model_catalog():
    provider = LlmProviderService()
    provider.openai_api_key = None
    assert provider.service_availability()["openai"] is False

    byok = MagicMock()
    byok.has_active_for_call.return_value = True
    availability = provider.service_availability(
        tenant_id="tenant-a", byok_service=byok
    )
    assert availability["openai"] is True
    byok.has_active_for_call.assert_any_call("tenant-a", "openai")


@pytest.mark.asyncio
async def test_quota_guard_skips_platform_quota_when_byok_is_active(monkeypatch):
    from app.core.rls import rls_context

    monkeypatch.setattr(config, "BYOK_ENABLED", True)

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/chat/completions",
            "headers": [],
            "client": ("test", 1),
        }
    )
    request._body = b'{"service_name":"openai","model":"gpt-4o-mini"}'
    quota = MagicMock()
    quota.check_quota = AsyncMock()
    byok = MagicMock()
    byok.has_active_for_call.return_value = True

    with rls_context("tenant-a"):
        request.state.tenant_id = "tenant-a"
        await LlmQuotaGuard()(
            request,
            Response(),
            llm_quota_service=quota,
            provider_credential_service=byok,
        )

    quota.check_quota.assert_not_awaited()
    byok.has_active_for_call.assert_called_once_with("tenant-a", "openai")


@pytest.mark.asyncio
async def test_user_auth_guard_binds_verified_tenant_to_rls(monkeypatch):
    from types import SimpleNamespace

    from starlette.requests import Request

    from app.core import guards
    from app.core.rls import get_rls_context, rls_context

    monkeypatch.setattr(guards, "decode_supabase_jwt", lambda token: {})
    monkeypatch.setattr(
        guards,
        "extract_supabase_claims",
        lambda payload: SimpleNamespace(
            user_id="user-1", tenant_id="tenant-jwt", email=None, role=None
        ),
    )
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/user/provider-credentials",
            "headers": [(b"authorization", b"Bearer jwt-token")],
            "client": ("test", 1),
        }
    )

    with rls_context("anonymous"):
        identity = await guards.UserAuthGuard()(
            request, authorization="Bearer jwt-token"
        )
        assert identity.tenant_id == "tenant-jwt"
        assert get_rls_context().tenant_id == "tenant-jwt"


@pytest.mark.asyncio
async def test_quota_guard_still_checks_without_byok(monkeypatch):
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/chat/completions",
            "headers": [],
            "client": ("test", 1),
        }
    )
    request._body = b'{"service_name":"openai","model":"gpt-4o-mini"}'
    monkeypatch.setattr(config, "BYOK_ENABLED", False)
    quota = MagicMock()
    quota.check_quota = AsyncMock(return_value=MagicMock(to_headers=lambda: {}))
    byok = MagicMock()

    await LlmQuotaGuard()(
        request,
        Response(),
        llm_quota_service=quota,
        provider_credential_service=byok,
    )

    quota.check_quota.assert_awaited_once()
    byok.has_active_for_call.assert_not_called()
