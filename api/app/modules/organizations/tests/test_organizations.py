"""Unit tests for organisations, multi-member management, and scoped access."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import identity as identity_mod
from app.core.config import config
from app.core.constants import EchoGateHeaders
from app.core.dependencies import get_llm_router_service, get_redis_service
from app.core.guards import (
    UserSessionIdentity,
    api_key_auth_optional_guard,
    require_org_scope,
    require_user_scope,
    user_auth_guard,
)
from app.core.identity import Identity, SupabaseJwtIdentityProvider
from app.core.middlewares import TenantContextMiddleware
from app.core.rls import get_rls_context, rls_context
from app.core.supabase_jwt import SupabaseClaims
from app.modules.api_keys.api_keys_model import ApiKey
from app.modules.api_keys.api_keys_schema import ApiKeyCreate
from app.modules.api_keys.api_keys_service import ApiKeyService
from app.modules.gateway_requests.gateway_requests_model import GatewayRequestLog
from app.modules.llm_quota.llm_quota_model import LlmQuotaRule
from app.modules.organizations.organizations_controller import orgs_api_v1_router
from app.modules.organizations.organizations_model import (
    Organization,
    OrganizationMember,
)
from app.modules.organizations.organizations_schema import (
    OrganizationCreate,
    OrganizationMemberCreate,
    OrganizationMemberUpdate,
)
from app.modules.organizations.organizations_service import (
    InvalidOrgScopeError,
    InvalidOrgSlugError,
    LastOrgAdminError,
    OrganizationConflictError,
    OrganizationService,
    OrgScopeForbiddenError,
    get_organization_service,
    normalize_org_scopes,
    scopes_include,
)
from app.modules.provider_credentials.provider_credentials_model import (
    ProviderCredential,
)
from app.modules.retention.retention_service import TENANT_SCOPED_TABLES
from app.modules.tenant_policy.tenant_model_allowlist_model import TenantModelAllowlist

_OWNER_SCOPES = frozenset({"org:*"})


@pytest.fixture()
def org_env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Organization.__table__.create(bind=engine)
    OrganizationMember.__table__.create(bind=engine)
    ApiKey.__table__.create(bind=engine)
    TenantModelAllowlist.__table__.create(bind=engine, checkfirst=True)
    for _table_name, model, _tenant_col in TENANT_SCOPED_TABLES:
        model.__table__.create(bind=engine, checkfirst=True)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return (
        OrganizationService(session_factory=factory),
        ApiKeyService(session_factory=factory),
        factory,
    )


@pytest.fixture()
def org_service(org_env):
    return org_env[0]


def _make_user(user_id: str, email: str | None = None) -> UserSessionIdentity:
    return UserSessionIdentity(
        user_id=user_id,
        tenant_id=f"usr_{user_id}",
        email=email or f"{user_id}@example.com",
        role="authenticated",
    )


def _make_client(
    service: OrganizationService, current_user: dict[str, UserSessionIdentity]
):
    app = FastAPI()
    app.include_router(orgs_api_v1_router)
    app.dependency_overrides[get_organization_service] = lambda: service
    app.dependency_overrides[user_auth_guard] = lambda: current_user["user"]
    app.dependency_overrides[get_llm_router_service] = lambda: MagicMock(
        llm_cache_service=None
    )
    app.dependency_overrides[get_redis_service] = lambda: None
    return TestClient(app)


class TestOrgScopeNormalization:
    def test_valid_scopes_deduped_and_ordered(self):
        assert normalize_org_scopes(["keys:read", "usage:read", "keys:read"]) == [
            "keys:read",
            "usage:read",
        ]

    def test_wildcard_stands_alone(self):
        assert normalize_org_scopes(["keys:read", "org:*"]) == ["org:*"]

    def test_rejects_cross_tenant_admin_scopes(self):
        with pytest.raises(InvalidOrgScopeError):
            normalize_org_scopes(["admin:*"])
        with pytest.raises(InvalidOrgScopeError):
            normalize_org_scopes(["byok:admin"])
        with pytest.raises(InvalidOrgScopeError):
            normalize_org_scopes(["retention:write"])

    def test_write_implies_read(self):
        assert scopes_include(frozenset({"keys:write"}), "keys:read") is True
        assert scopes_include(frozenset({"keys:read"}), "keys:write") is False
        assert scopes_include(frozenset({"org:*"}), "members:write") is True

    def test_gateway_data_plane_scopes_are_valid_and_write_implies_read(self):
        assert normalize_org_scopes(["gateway:write"]) == ["gateway:write"]
        assert normalize_org_scopes(["gateway:read"]) == ["gateway:read"]
        assert scopes_include(frozenset({"gateway:write"}), "gateway:read") is True
        assert scopes_include(frozenset({"gateway:read"}), "gateway:write") is False


class TestOrgSchemaValidation:
    def test_rejects_whitespace_only_name_and_user_id(self):
        with pytest.raises(ValidationError):
            OrganizationCreate(name="   ")
        with pytest.raises(ValidationError):
            OrganizationMemberCreate(user_id="   ", scopes=["keys:read"])


class TestOrganizationService:
    def test_create_org_adds_creator_as_wildcard_owner(self, org_service):
        org, owner = org_service.create_organization(
            "alice",
            OrganizationCreate(name="Acme AI", slug="acme-ai"),
            creator_email="alice@example.com",
        )
        assert org.tenant_id.startswith("org_")
        assert org.slug == "acme-ai"
        assert owner.user_id == "alice"
        assert owner.scopes == "org:*"
        assert owner.status == "active"

    def test_invalid_numeric_and_duplicate_slug(self, org_service):
        with pytest.raises(InvalidOrgSlugError):
            org_service.create_organization(
                "alice", OrganizationCreate(name="Bad", slug="Bad Slug!")
            )
        with pytest.raises(InvalidOrgSlugError):
            org_service.create_organization(
                "alice", OrganizationCreate(name="Numeric", slug="12345")
            )

        org_service.create_organization(
            "alice", OrganizationCreate(name="One", slug="team-one")
        )
        with pytest.raises(OrganizationConflictError):
            org_service.create_organization(
                "bob", OrganizationCreate(name="Two", slug="team-one")
            )

    def test_user_can_own_org_and_join_another(self, org_service):
        acme, _ = org_service.create_organization(
            "alice", OrganizationCreate(name="Acme")
        )
        beta, _ = org_service.create_organization(
            "bob", OrganizationCreate(name="Beta")
        )

        org_service.add_member(
            beta.id,
            OrganizationMemberCreate(
                user_id="alice", scopes=["keys:read", "usage:read"]
            ),
            invited_by_user_id="bob",
            actor_scopes=_OWNER_SCOPES,
        )

        alice_orgs = [
            org.id for org, _ in org_service.list_organizations_for_user("alice")
        ]
        assert set(alice_orgs) == {acme.id, beta.id}

        ctx = org_service.resolve_member_context(beta.tenant_id, "alice")
        assert ctx is not None
        assert ctx.tenant_id == beta.tenant_id
        assert ctx.has_scope("keys:read") is True
        assert ctx.has_scope("keys:write") is False

    def test_members_write_cannot_escalate_or_touch_higher_scoped_member(
        self, org_service
    ):
        org, owner = org_service.create_organization(
            "alice", OrganizationCreate(name="Acme")
        )
        limited_admin = org_service.add_member(
            org.id,
            OrganizationMemberCreate(
                user_id="bob", scopes=["members:write", "keys:read"]
            ),
            invited_by_user_id="alice",
            actor_scopes=_OWNER_SCOPES,
        )
        bob_scopes = frozenset({"members:write", "keys:read"})

        # Cannot grant org:* or keys:write to a new member
        with pytest.raises(OrgScopeForbiddenError):
            org_service.add_member(
                org.id,
                OrganizationMemberCreate(user_id="carol", scopes=["org:*"]),
                invited_by_user_id="bob",
                actor_scopes=bob_scopes,
            )
        with pytest.raises(OrgScopeForbiddenError):
            org_service.add_member(
                org.id,
                OrganizationMemberCreate(user_id="carol", scopes=["keys:write"]),
                invited_by_user_id="bob",
                actor_scopes=bob_scopes,
            )

        # Cannot self-elevate
        with pytest.raises(OrgScopeForbiddenError):
            org_service.update_member(
                org.id,
                limited_admin.id,
                OrganizationMemberUpdate(scopes=["org:*"]),
                actor_scopes=bob_scopes,
                actor_user_id="bob",
            )

        # Cannot modify or remove higher-scoped owner
        with pytest.raises(OrgScopeForbiddenError):
            org_service.update_member(
                org.id,
                owner.id,
                OrganizationMemberUpdate(scopes=["keys:read"]),
                actor_scopes=bob_scopes,
                actor_user_id="bob",
            )
        with pytest.raises(OrgScopeForbiddenError):
            org_service.remove_member(
                org.id,
                owner.id,
                actor_scopes=bob_scopes,
                actor_user_id="bob",
            )

    def test_last_active_admin_cannot_be_removed_or_downgraded(self, org_service):
        org, owner = org_service.create_organization(
            "alice", OrganizationCreate(name="Solo")
        )

        with pytest.raises(LastOrgAdminError):
            org_service.remove_member(
                org.id, owner.id, actor_scopes=_OWNER_SCOPES, actor_user_id="alice"
            )

        with pytest.raises(LastOrgAdminError):
            org_service.update_member(
                org.id,
                owner.id,
                OrganizationMemberUpdate(scopes=["keys:read"]),
                actor_scopes=_OWNER_SCOPES,
                actor_user_id="alice",
            )

        with pytest.raises(LastOrgAdminError):
            org_service.update_member(
                org.id,
                owner.id,
                OrganizationMemberUpdate(status="suspended"),
                actor_scopes=_OWNER_SCOPES,
                actor_user_id="alice",
            )

        # Adding a second admin unlocks removing the first
        org_service.add_member(
            org.id,
            OrganizationMemberCreate(
                user_id="bob", scopes=["members:write", "org:read"]
            ),
            invited_by_user_id="alice",
            actor_scopes=_OWNER_SCOPES,
        )
        assert (
            org_service.remove_member(
                org.id, owner.id, actor_scopes=_OWNER_SCOPES, actor_user_id="alice"
            )
            is True
        )

    def test_suspended_member_cannot_resolve_context_and_revokes_keys(self, org_env):
        org_service, key_service, factory = org_env
        org, _ = org_service.create_organization(
            "alice", OrganizationCreate(name="Acme")
        )
        bob = org_service.add_member(
            org.id,
            OrganizationMemberCreate(user_id="bob", scopes=["keys:read"]),
            invited_by_user_id="alice",
            actor_scopes=_OWNER_SCOPES,
        )
        _, bob_key = key_service.create_api_key(
            ApiKeyCreate(name="bob-key", tenant_id=org.tenant_id, user_id="bob")
        )
        assert key_service.resolve_api_key(bob_key) is not None
        assert org_service.resolve_member_context(org.id, "bob") is not None

        with patch(
            "app.modules.api_keys.api_keys_service.api_key_service", key_service
        ):
            org_service.update_member(
                org.id,
                bob.id,
                OrganizationMemberUpdate(status="suspended"),
                actor_scopes=_OWNER_SCOPES,
                actor_user_id="alice",
            )

        assert org_service.resolve_member_context(org.id, "bob") is None
        with factory() as session:
            row = session.scalars(
                select(ApiKey).where(ApiKey.tenant_id == org.tenant_id)
            ).one()
            assert row.is_active is False

    def test_delete_org_revokes_org_keys(self, org_env):
        org_service, key_service, factory = org_env
        org, _ = org_service.create_organization(
            "alice", OrganizationCreate(name="Acme")
        )
        _, org_key = key_service.create_api_key(
            ApiKeyCreate(name="org-key", tenant_id=org.tenant_id, user_id="alice")
        )
        assert key_service.resolve_api_key(org_key) is not None

        with patch(
            "app.modules.organizations.organizations_service.api_key_service",
            key_service,
        ):
            assert (
                org_service.delete_organization(org.id, actor_user_id="alice") is True
            )

        # Key row is deleted and cache invalidated so the old key no longer resolves.
        assert key_service.resolve_api_key(org_key) is None
        with factory() as session:
            rows = session.scalars(
                select(ApiKey).where(ApiKey.tenant_id == org.tenant_id)
            ).all()
            assert rows == []

    def test_delete_org_purges_all_tenant_scoped_data_only(self, org_env):
        org_service, _key_service, factory = org_env
        doomed, _ = org_service.create_organization(
            "alice", OrganizationCreate(name="Doomed")
        )
        survivor, _ = org_service.create_organization(
            "bob", OrganizationCreate(name="Survivor")
        )
        with factory() as session:
            for org in (doomed, survivor):
                session.add(
                    ProviderCredential(
                        tenant_id=org.tenant_id,
                        provider="openai",
                        label="byok",
                        key_suffix="1234",
                        fingerprint=f"fp-{org.id}",
                        ciphertext=b"cipher",
                        nonce=b"nonce",
                        key_version=1,
                    )
                )
                session.add(
                    GatewayRequestLog(
                        tenant_id=org.tenant_id,
                        query_text=f"q-{org.id}",
                        routing_decision="LLM",
                    )
                )
                session.add(
                    LlmQuotaRule(
                        tenant_id=org.tenant_id,
                        provider="openai",
                        model="gpt-4o-mini",
                        max_rpm=60,
                    )
                )
                session.add(
                    TenantModelAllowlist(
                        tenant_id=org.tenant_id,
                        service="openai",
                        model="gpt-4o-mini",
                    )
                )
            session.commit()

        assert org_service.delete_organization(doomed.id, actor_user_id="alice") is True

        with factory() as session:
            for model in (
                ProviderCredential,
                GatewayRequestLog,
                LlmQuotaRule,
                TenantModelAllowlist,
            ):
                tenant_col = model.tenant_id
                assert (
                    session.query(model).filter(tenant_col == doomed.tenant_id).count()
                    == 0
                )
                assert (
                    session.query(model)
                    .filter(tenant_col == survivor.tenant_id)
                    .count()
                    == 1
                )


class TestOrganizationsApi:
    def test_full_org_lifecycle_and_scope_enforcement(self, org_service):
        current = {"user": _make_user("alice")}
        client = _make_client(org_service, current)

        # Create org
        resp = client.post("/api/v1/orgs", json={"name": "Acme", "slug": "acme"})
        assert resp.status_code == 201
        org = resp.json()["response"]
        org_id = org["id"]
        assert org["tenant_id"].startswith("org_")
        assert org["scopes"] == ["org:*"]

        # Add bob with read-only keys scope (invited) and accept
        resp = client.post(
            f"/api/v1/orgs/{org_id}/members",
            json={
                "user_id": "bob",
                "email": "bob@example.com",
                "scopes": ["keys:read"],
                "status": "invited",
            },
        )
        assert resp.status_code == 201
        bob_member = resp.json()["response"]
        assert bob_member["status"] == "invited"

        # Reject invalid cross-tenant scope
        resp = client.post(
            f"/api/v1/orgs/{org_id}/members",
            json={"user_id": "carol", "scopes": ["admin:*"]},
        )
        assert resp.status_code == 422

        # Switch to bob: accept invitation
        current["user"] = _make_user("bob")
        resp = client.post(f"/api/v1/orgs/{org_id}/members/{bob_member['id']}/accept")
        assert resp.status_code == 200
        assert resp.json()["response"]["status"] == "active"

        # Add carol as invited and accept via org-level endpoint (no member_id needed)
        current["user"] = _make_user("alice")
        assert (
            client.post(
                f"/api/v1/orgs/{org_id}/members",
                json={
                    "user_id": "carol",
                    "email": "carol@example.com",
                    "scopes": ["keys:read"],
                    "status": "invited",
                },
            ).status_code
            == 201
        )
        current["user"] = _make_user("carol")
        resp = client.post(f"/api/v1/orgs/{org_id}/accept")
        assert resp.status_code == 200
        assert resp.json()["response"]["status"] == "active"
        assert client.post(f"/api/v1/orgs/{org_id}/accept").status_code == 409
        current["user"] = _make_user("bob")

        # Bob cannot list members, add members, or delete org
        assert client.get(f"/api/v1/orgs/{org_id}/members").status_code == 403
        assert (
            client.post(
                f"/api/v1/orgs/{org_id}/members",
                json={"user_id": "carol", "scopes": ["keys:read"]},
            ).status_code
            == 403
        )
        assert client.delete(f"/api/v1/orgs/{org_id}").status_code == 403

        # Switch to outsider: org appears as 404 (no existence leak)
        current["user"] = _make_user("outsider")
        assert client.get(f"/api/v1/orgs/{org_id}").status_code == 404

        # Switch back to alice: update bob and remove bob
        current["user"] = _make_user("alice")
        resp = client.patch(
            f"/api/v1/orgs/{org_id}/members/{bob_member['id']}",
            json={"scopes": ["keys:write", "members:read"]},
        )
        assert resp.status_code == 200
        assert resp.json()["response"]["scopes"] == ["keys:write", "members:read"]

        with patch(
            "app.modules.organizations.organizations_controller.RetentionService"
        ) as mock_retention:
            mock_retention.return_value.erase_tenant_cache = AsyncMock(
                return_value=None
            )
            assert (
                client.delete(
                    f"/api/v1/orgs/{org_id}/members/{bob_member['id']}"
                ).status_code
                == 200
            )
            assert client.delete(f"/api/v1/orgs/{org_id}").status_code == 200


class TestUserAuthGuardOrgContext:
    async def test_guard_switches_rls_context_and_enforces_scope(self, org_service):
        org, _ = org_service.create_organization(
            "alice", OrganizationCreate(name="Acme")
        )
        org_service.add_member(
            org.id,
            OrganizationMemberCreate(user_id="bob", scopes=["keys:read"]),
            invited_by_user_id="alice",
            actor_scopes=_OWNER_SCOPES,
        )

        class _FakeState:
            pass

        class _FakeRequest:
            def __init__(self):
                self.state = _FakeState()

        claims = SupabaseClaims(
            user_id="bob",
            tenant_id="usr_bob",
            email="bob@example.com",
            role="authenticated",
        )

        with (
            patch("app.core.guards.decode_supabase_jwt", return_value={"sub": "bob"}),
            patch("app.core.guards.extract_supabase_claims", return_value=claims),
            patch(
                "app.modules.organizations.organizations_service.organization_service",
                org_service,
            ),
        ):
            # Personal tenant (no header): full access, personal RLS context
            req = _FakeRequest()
            with rls_context(tenant_id=None):
                identity = await require_user_scope("keys:write")(
                    req, authorization="Bearer tok", x_organization_id=None
                )
                assert identity.tenant_id == "usr_bob"
                assert identity.org_id is None
                assert get_rls_context().tenant_id == "usr_bob"

            # Blank header fails closed with 400
            req = _FakeRequest()
            with pytest.raises(Exception) as exc_info:
                await require_user_scope("keys:read")(
                    req, authorization="Bearer tok", x_organization_id="   "
                )
            assert exc_info.value.status_code == 400

            # Org context with keys:read passes keys:read and binds org tenant_id
            req = _FakeRequest()
            with rls_context(tenant_id=None):
                identity = await require_user_scope("keys:read")(
                    req,
                    authorization="Bearer tok",
                    x_organization_id=str(org.id),
                )
                assert identity.tenant_id == org.tenant_id
                assert identity.org_id == org.id
                assert get_rls_context().tenant_id == org.tenant_id

            # Org context with keys:read is rejected on keys:write
            req = _FakeRequest()
            with pytest.raises(Exception) as exc_info:
                await require_user_scope("keys:write")(
                    req,
                    authorization="Bearer tok",
                    x_organization_id=str(org.id),
                )
            assert exc_info.value.status_code == 403
            assert EchoGateHeaders.ORGANIZATION_ID == "X-Organization-ID"


class TestSupabaseJwtOrgContext:
    @pytest.mark.asyncio
    async def test_provider_org_header_requires_active_member(self, org_service):
        org, _ = org_service.create_organization(
            "alice", OrganizationCreate(name="Acme")
        )
        org_service.add_member(
            org.id,
            OrganizationMemberCreate(
                user_id="bob", scopes=["keys:read", "gateway:write"]
            ),
            invited_by_user_id="alice",
            actor_scopes=_OWNER_SCOPES,
        )
        current = {"user": "bob", "claims": None}

        def _claims(payload):
            user = current["user"]
            return SupabaseClaims(
                user_id=user,
                tenant_id=f"usr_{user}",
                email=f"{user}@example.com",
                role="authenticated",
            )

        provider = SupabaseJwtIdentityProvider()
        with (
            patch.object(config, "SUPABASE_AUTH_ENABLED", True),
            patch(
                "app.core.supabase_jwt.resolve_supabase_jwks_url",
                return_value="https://example.supabase.co/.well-known/jwks.json",
            ),
            patch("app.core.supabase_jwt.decode_supabase_jwt", return_value={}),
            patch(
                "app.core.supabase_jwt.extract_supabase_claims",
                side_effect=_claims,
            ),
            patch(
                "app.modules.organizations.organizations_service.organization_service",
                org_service,
            ),
        ):
            headers = {
                "authorization": "Bearer header.payload.signature",
                "x-organization-id": str(org.id),
            }

            identity = provider.resolve(headers)
            assert identity is not None
            assert identity.tenant_id == org.tenant_id
            assert identity.user_id == "bob"
            assert identity.org_id == org.id
            assert identity.org_scopes == frozenset({"keys:read", "gateway:write"})

            # Outsider presenting a valid org id is rejected.
            current["user"] = "outsider"
            assert provider.resolve(headers) is None

            # Blank org header fails closed rather than falling back to personal.
            current["user"] = "bob"
            assert (
                provider.resolve(
                    {
                        "authorization": "Bearer header.payload.signature",
                        "x-organization-id": "   ",
                    }
                )
                is None
            )

            # No header => personal tenant with no org-scope restriction.
            personal = provider.resolve(
                {"authorization": "Bearer header.payload.signature"}
            )
            assert personal is not None
            assert personal.tenant_id == "usr_bob"
            assert personal.org_id is None
            assert personal.org_scopes is None


class TestOrgDataPlaneScope:
    def test_middleware_enforces_org_scope_and_api_keys_bypass_scopes(
        self, org_service, monkeypatch
    ):
        org, _ = org_service.create_organization(
            "alice", OrganizationCreate(name="Acme")
        )

        class _FakeProvider:
            def resolve(self, headers):
                if headers.get("x-api-key") == "eg_key":
                    return Identity(tenant_id="tenant-key", user_id=None)
                org_header = headers.get("x-organization-id")
                if org_header == str(org.id):
                    scopes = (
                        frozenset({"gateway:read"})
                        if headers.get("authorization") == "Bearer read"
                        else frozenset({"gateway:write"})
                    )
                    return Identity(
                        tenant_id=org.tenant_id,
                        user_id="bob",
                        org_id=org.id,
                        org_scopes=scopes,
                    )
                if headers.get("authorization") == "Bearer personal":
                    return Identity(tenant_id="usr_bob", user_id="bob")
                return None

        monkeypatch.setattr(identity_mod, "default_provider", lambda: _FakeProvider())

        app = FastAPI()
        app.add_middleware(TenantContextMiddleware)

        @app.get(
            "/gateway",
            dependencies=[
                Depends(api_key_auth_optional_guard),
                Depends(require_org_scope("gateway:write")),
            ],
        )
        def gateway(request: Request):
            return {
                "tenant_id": request.state.tenant_id,
                "org_scopes": sorted(request.state.org_scopes or []),
            }

        client = TestClient(app)

        # Read-only org member is denied data-plane write.
        denied = client.get(
            "/gateway",
            headers={
                "authorization": "Bearer read",
                "x-organization-id": str(org.id),
            },
        )
        assert denied.status_code == 403
        assert "gateway:write" in denied.json()["detail"]

        # Org member with gateway:write resolves to the org tenant.
        allowed = client.get(
            "/gateway",
            headers={
                "authorization": "Bearer write",
                "x-organization-id": str(org.id),
            },
        )
        assert allowed.status_code == 200
        assert allowed.json() == {
            "tenant_id": org.tenant_id,
            "org_scopes": ["gateway:write"],
        }

        # Personal JWT (no org context) retains personal-tenant full access.
        personal = client.get("/gateway", headers={"authorization": "Bearer personal"})
        assert personal.status_code == 200
        assert personal.json() == {"tenant_id": "usr_bob", "org_scopes": []}

        # API keys are tenant-bound and do not carry org scope restrictions.
        keyed = client.get("/gateway", headers={"x-api-key": "eg_key"})
        assert keyed.status_code == 200
        assert keyed.json() == {"tenant_id": "tenant-key", "org_scopes": []}
