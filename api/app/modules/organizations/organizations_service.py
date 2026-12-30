"""Organisation and multi-member management service.

Each organisation gets its own isolated ``tenant_id`` (``org_<uuid>``). Users
keep their personal Supabase ``usr_<sub>`` tenant while being able to create
organisations and join other users' organisations with scoped permissions.

Scopes deliberately use an org-safe subset rather than ``AdminApiKey`` scopes:
cross-tenant permissions like ``admin:*``, ``byok:admin``, ``retention:write``,
or ``audit:read`` are rejected here.
"""

import logging
import re
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import SessionFactory, SessionLocal
from app.core.rls import rls_context
from app.modules.api_keys.api_keys_model import ApiKey
from app.modules.api_keys.api_keys_service import api_key_service
from app.modules.organizations.organizations_model import (
    Organization,
    OrganizationMember,
)
from app.modules.organizations.organizations_schema import (
    OrganizationCreate,
    OrganizationMemberCreate,
    OrganizationMemberUpdate,
    OrganizationUpdate,
)
from app.modules.retention.retention_service import TENANT_SCOPED_TABLES
from app.modules.tenant_policy.tenant_model_allowlist_model import (
    TenantModelAllowlist,
)

logger = logging.getLogger(__name__)

ORG_TENANT_PREFIX = "org_"
ORG_WILDCARD_SCOPE = "org:*"

# Org-safe scopes mirroring the resource:action convention used by AdminApiKey.
# None of these grant cross-tenant access; they apply only to a single org's
# tenant_id after membership verification.
ORG_KNOWN_SCOPES: frozenset[str] = frozenset(
    {
        "org:read",
        "org:write",
        "members:read",
        "members:write",
        "keys:read",
        "keys:write",
        "policy:read",
        "policy:write",
        "quota:read",
        "usage:read",
        "gateway:read",
        "gateway:write",
        "cache:read",
        "byok:read",
        "byok:write",
    }
)

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,118}[a-z0-9])?$")


class InvalidOrgScopeError(ValueError):
    """Raised when one or more requested organisation scopes are invalid."""


class InvalidOrgSlugError(ValueError):
    """Raised when an organisation slug does not match the allowed format."""


class OrganizationConflictError(ValueError):
    """Raised on duplicate organisation slug or duplicate membership."""


class LastOrgAdminError(ValueError):
    """Raised when an operation would leave an organisation with no admin."""


class OrgScopeForbiddenError(ValueError):
    """Raised when a member attempts a mutation beyond their own scopes."""


class OrganizationInvitationError(ValueError):
    """Raised when an invitation cannot be accepted in its current state."""


def normalize_org_scopes(raw: str | list[str] | tuple[str, ...]) -> list[str]:
    """Validate and de-duplicate org scopes, preserving order."""
    parts = (
        [p.strip() for p in raw.split(",")]
        if isinstance(raw, str)
        else [str(p).strip() for p in raw]
    )
    parts = [p for p in parts if p]
    if not parts:
        raise InvalidOrgScopeError("At least one organisation scope is required.")

    unknown = [
        p for p in parts if p != ORG_WILDCARD_SCOPE and p not in ORG_KNOWN_SCOPES
    ]
    if unknown:
        raise InvalidOrgScopeError(
            f"Unknown organisation scope(s): {', '.join(sorted(unknown))}. "
            f"Valid scopes: {', '.join(sorted(ORG_KNOWN_SCOPES))}, or {ORG_WILDCARD_SCOPE}."
        )

    if ORG_WILDCARD_SCOPE in parts:
        return [ORG_WILDCARD_SCOPE]

    seen: set[str] = set()
    ordered: list[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
    return ordered


def parse_scopes(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]


def scopes_include(granted: frozenset[str] | set[str], required: str) -> bool:
    """Return True if ``granted`` satisfies ``required`` within an organisation.

    ``org:*`` satisfies every org scope, and ``<resource>:write`` satisfies
    ``<resource>:read``.
    """
    if ORG_WILDCARD_SCOPE in granted or required in granted:
        return True
    resource, sep, action = required.partition(":")
    if sep and action == "read" and f"{resource}:write" in granted:
        return True
    return False


def _has_member_admin_scope(scopes: list[str] | set[str] | frozenset[str]) -> bool:
    return scopes_include(set(scopes), "members:write")


def scopes_cover(
    granted: frozenset[str] | set[str],
    required_scopes: list[str] | set[str] | frozenset[str],
) -> bool:
    """Return True when ``granted`` satisfies every scope in ``required_scopes``."""
    return all(scopes_include(granted, scope) for scope in required_scopes)


def _normalize_slug(slug: str | None) -> str | None:
    if slug is None:
        return None
    normalized = slug.strip().lower()
    if not normalized:
        return None
    if not _SLUG_RE.match(normalized):
        raise InvalidOrgSlugError(
            "Slug must contain only lowercase letters, digits, and hyphens, "
            "and must start and end with a letter or digit."
        )
    if normalized.isdigit():
        raise InvalidOrgSlugError(
            "Slug cannot be all digits because it would be ambiguous with an "
            "organisation ID."
        )
    return normalized


@dataclass(frozen=True)
class OrgMemberContext:
    """Verified organisation membership resolved for a human user session."""

    org_id: int
    tenant_id: str
    name: str
    user_id: str
    scopes: frozenset[str]
    status: str

    def has_scope(self, required: str) -> bool:
        return scopes_include(self.scopes, required)


class OrganizationService:
    def __init__(self, session_factory: SessionFactory | Session | None = None) -> None:
        if isinstance(session_factory, Session):
            self._db_session: Session | None = session_factory
            self._session_factory: SessionFactory = SessionLocal
        else:
            self._db_session = None
            self._session_factory = session_factory or SessionLocal

    @contextmanager
    def _get_session(self) -> Generator[Session]:
        if self._db_session is not None:
            yield self._db_session
        else:
            with self._session_factory() as session:
                yield session

    @staticmethod
    def generate_tenant_id() -> str:
        return f"{ORG_TENANT_PREFIX}{uuid.uuid4().hex}"

    def create_organization(
        self,
        creator_user_id: str,
        data: OrganizationCreate,
        creator_email: str | None = None,
    ) -> tuple[Organization, OrganizationMember]:
        """Create a new organisation and add its creator with ``org:*``."""
        slug = _normalize_slug(data.slug)
        tenant_id = self.generate_tenant_id()
        with self._get_session() as session:
            org = Organization(
                tenant_id=tenant_id,
                name=data.name.strip(),
                slug=slug,
                created_by_user_id=creator_user_id,
            )
            session.add(org)
            try:
                session.flush()
            except IntegrityError as exc:
                session.rollback()
                raise OrganizationConflictError(
                    f"An organisation with slug '{slug}' already exists."
                ) from exc

            owner = OrganizationMember(
                org_id=org.id,
                user_id=creator_user_id,
                email=creator_email,
                scopes=ORG_WILDCARD_SCOPE,
                status="active",
                invited_by_user_id=creator_user_id,
            )
            session.add(owner)
            session.commit()
            session.refresh(org)
            session.refresh(owner)
            logger.info(
                "organization created org_id=%s tenant_id=%s actor_user_id=%s",
                org.id,
                org.tenant_id,
                creator_user_id,
            )
            return org, owner

    def list_organizations_for_user(
        self, user_id: str, *, include_inactive: bool = False
    ) -> list[tuple[Organization, OrganizationMember]]:
        with self._get_session() as session:
            stmt = (
                select(Organization, OrganizationMember)
                .join(OrganizationMember, OrganizationMember.org_id == Organization.id)
                .where(OrganizationMember.user_id == user_id)
                .order_by(Organization.created_at.desc(), Organization.id.desc())
            )
            if not include_inactive:
                stmt = stmt.where(OrganizationMember.status == "active")
            return list(session.execute(stmt).all())

    def resolve_member_context(
        self, org_identifier: str | int, user_id: str
    ) -> OrgMemberContext | None:
        """Look up an active membership by numeric org ID, tenant_id, or slug."""
        with self._get_session() as session:
            stmt = select(Organization, OrganizationMember).join(
                OrganizationMember, OrganizationMember.org_id == Organization.id
            )
            if isinstance(org_identifier, int) or (
                isinstance(org_identifier, str) and org_identifier.isdigit()
            ):
                stmt = stmt.where(Organization.id == int(org_identifier))
            else:
                ident = org_identifier.strip()
                stmt = stmt.where(
                    (Organization.tenant_id == ident) | (Organization.slug == ident)
                )

            stmt = stmt.where(
                OrganizationMember.user_id == user_id,
                OrganizationMember.status == "active",
            )
            row = session.execute(stmt).first()
            if row is None:
                return None
            org, member = row
            return OrgMemberContext(
                org_id=org.id,
                tenant_id=org.tenant_id,
                name=org.name,
                user_id=member.user_id,
                scopes=frozenset(parse_scopes(member.scopes)),
                status=member.status,
            )

    def get_organization(self, org_id: int) -> Organization | None:
        with self._get_session() as session:
            return session.get(Organization, org_id)

    def update_organization(
        self,
        org_id: int,
        data: OrganizationUpdate,
        *,
        actor_user_id: str | None = None,
    ) -> Organization | None:
        slug_provided = "slug" in data.model_fields_set
        normalized_slug = _normalize_slug(data.slug) if slug_provided else None
        with self._get_session() as session:
            org = session.scalar(
                select(Organization).where(Organization.id == org_id).with_for_update()
            )
            if org is None:
                return None
            if data.name is not None:
                org.name = data.name.strip()
            if slug_provided:
                org.slug = normalized_slug
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise OrganizationConflictError(
                    f"An organisation with slug '{normalized_slug}' already exists."
                ) from exc
            session.refresh(org)
            logger.info(
                "organization updated org_id=%s actor_user_id=%s name_changed=%s slug_changed=%s",
                org.id,
                actor_user_id,
                data.name is not None,
                slug_provided,
            )
            return org

    def delete_organization(
        self, org_id: int, *, actor_user_id: str | None = None
    ) -> bool:
        """Delete an organisation and purge all data owned by its tenant_id.

        Existing tenant-scoped tables have no FK to ``organizations``, so the
        cleanup is done explicitly before removing the organisation row. This
        revokes every org API key and removes BYOK credentials and stored
        tenant records. Callers should also purge tenant cache entries (see the
        controller) after this returns.
        """
        with self._get_session() as session:
            tenant_id = session.scalar(
                select(Organization.tenant_id).where(Organization.id == org_id)
            )
            if tenant_id is None:
                return False
            session.commit()
            with rls_context(tenant_id):
                org = session.scalar(
                    select(Organization)
                    .where(Organization.id == org_id)
                    .with_for_update()
                )
                if org is None:
                    return False
                for _table_name, model, tenant_col in TENANT_SCOPED_TABLES:
                    session.execute(delete(model).where(tenant_col == tenant_id))
                session.execute(
                    delete(TenantModelAllowlist).where(
                        TenantModelAllowlist.tenant_id == tenant_id
                    )
                )
                session.execute(
                    delete(OrganizationMember).where(
                        OrganizationMember.org_id == org_id
                    )
                )
                session.execute(delete(Organization).where(Organization.id == org_id))
                session.commit()
        api_key_service.invalidate_resolve_cache()
        logger.info(
            "organization deleted org_id=%s tenant_id=%s actor_user_id=%s",
            org_id,
            tenant_id,
            actor_user_id,
        )
        return True

    def list_members(self, org_id: int) -> list[OrganizationMember]:
        with self._get_session() as session:
            stmt = (
                select(OrganizationMember)
                .where(OrganizationMember.org_id == org_id)
                .order_by(
                    OrganizationMember.created_at.asc(), OrganizationMember.id.asc()
                )
            )
            return list(session.scalars(stmt).all())

    @staticmethod
    def _lock_organization(session: Session, org_id: int) -> Organization | None:
        return session.scalar(
            select(Organization).where(Organization.id == org_id).with_for_update()
        )

    @staticmethod
    def _deactivate_member_api_keys(
        session: Session, tenant_id: str, user_id: str
    ) -> bool:
        result = session.execute(
            update(ApiKey)
            .where(
                ApiKey.tenant_id == tenant_id,
                ApiKey.user_id == user_id,
                ApiKey.is_active.is_(True),
            )
            .values(is_active=False, updated_at=func.now())
        )
        return bool(result.rowcount)

    def add_member(
        self,
        org_id: int,
        data: OrganizationMemberCreate,
        invited_by_user_id: str,
        *,
        actor_scopes: frozenset[str] | set[str],
    ) -> OrganizationMember:
        normalized_scopes = normalize_org_scopes(data.scopes)
        if not scopes_cover(actor_scopes, normalized_scopes):
            raise OrgScopeForbiddenError(
                "Cannot grant organisation scopes that the inviting member does not hold."
            )
        with self._get_session() as session:
            if self._lock_organization(session, org_id) is None:
                raise OrganizationConflictError(
                    f"Organisation with ID {org_id} does not exist."
                )
            member = OrganizationMember(
                org_id=org_id,
                user_id=data.user_id.strip(),
                email=data.email.strip() if data.email else None,
                scopes=",".join(normalized_scopes),
                status=data.status,
                invited_by_user_id=invited_by_user_id,
            )
            session.add(member)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise OrganizationConflictError(
                    f"User '{data.user_id}' is already a member of this organisation."
                ) from exc
            session.refresh(member)
            logger.info(
                "organization member added org_id=%s member_id=%s user_id=%s "
                "status=%s scopes=%s actor_user_id=%s",
                org_id,
                member.id,
                member.user_id,
                member.status,
                member.scopes,
                invited_by_user_id,
            )
            return member

    def _count_other_active_admins(
        self, session: Session, org_id: int, exclude_member_id: int
    ) -> int:
        stmt = select(OrganizationMember).where(
            OrganizationMember.org_id == org_id,
            OrganizationMember.status == "active",
            OrganizationMember.id != exclude_member_id,
        )
        others = session.scalars(stmt).all()
        return sum(1 for m in others if _has_member_admin_scope(parse_scopes(m.scopes)))

    def count_members(self, org_id: int) -> int:
        with self._get_session() as session:
            stmt = select(func.count(OrganizationMember.id)).where(
                OrganizationMember.org_id == org_id
            )
            return int(session.scalar(stmt) or 0)

    def update_member(
        self,
        org_id: int,
        member_id: int,
        data: OrganizationMemberUpdate,
        *,
        actor_scopes: frozenset[str] | set[str],
        actor_user_id: str | None = None,
    ) -> OrganizationMember | None:
        normalized_scopes = (
            normalize_org_scopes(data.scopes) if data.scopes is not None else None
        )
        if normalized_scopes is not None and not scopes_cover(
            actor_scopes, normalized_scopes
        ):
            raise OrgScopeForbiddenError(
                "Cannot grant organisation scopes that the acting member does not hold."
            )
        with self._get_session() as session:
            org = self._lock_organization(session, org_id)
            if org is None:
                return None
            member = session.scalar(
                select(OrganizationMember)
                .where(
                    OrganizationMember.id == member_id,
                    OrganizationMember.org_id == org_id,
                )
                .with_for_update()
            )
            if member is None:
                return None

            current_scopes = parse_scopes(member.scopes)
            if not scopes_cover(actor_scopes, current_scopes):
                raise OrgScopeForbiddenError(
                    "Cannot modify a member whose scopes exceed the acting member's scopes."
                )

            current_is_admin = member.status == "active" and _has_member_admin_scope(
                current_scopes
            )
            next_status = data.status if data.status is not None else member.status
            next_scopes = (
                normalized_scopes if normalized_scopes is not None else current_scopes
            )
            next_is_admin = next_status == "active" and _has_member_admin_scope(
                next_scopes
            )

            if current_is_admin and not next_is_admin:
                if self._count_other_active_admins(session, org_id, member.id) == 0:
                    raise LastOrgAdminError(
                        "Cannot remove or downgrade the last active organisation admin."
                    )

            deactivated_keys = False
            if member.status == "active" and next_status != "active":
                deactivated_keys = self._deactivate_member_api_keys(
                    session, org.tenant_id, member.user_id
                )

            if normalized_scopes is not None:
                member.scopes = ",".join(normalized_scopes)
            if data.status is not None:
                member.status = data.status

            session.commit()
            session.refresh(member)
            if deactivated_keys:
                api_key_service.invalidate_resolve_cache()
            logger.info(
                "organization member updated org_id=%s member_id=%s user_id=%s "
                "status=%s scopes=%s keys_revoked=%s actor_user_id=%s",
                org_id,
                member.id,
                member.user_id,
                member.status,
                member.scopes,
                deactivated_keys,
                actor_user_id,
            )
            return member

    def remove_member(
        self,
        org_id: int,
        member_id: int,
        *,
        actor_scopes: frozenset[str] | set[str],
        actor_user_id: str | None = None,
    ) -> bool:
        with self._get_session() as session:
            org = self._lock_organization(session, org_id)
            if org is None:
                return False
            member = session.scalar(
                select(OrganizationMember)
                .where(
                    OrganizationMember.id == member_id,
                    OrganizationMember.org_id == org_id,
                )
                .with_for_update()
            )
            if member is None:
                return False

            member_scopes = parse_scopes(member.scopes)
            if not scopes_cover(actor_scopes, member_scopes):
                raise OrgScopeForbiddenError(
                    "Cannot remove a member whose scopes exceed the acting member's scopes."
                )

            if member.status == "active" and _has_member_admin_scope(member_scopes):
                if self._count_other_active_admins(session, org_id, member.id) == 0:
                    raise LastOrgAdminError(
                        "Cannot remove the last active organisation admin."
                    )

            deactivated_keys = self._deactivate_member_api_keys(
                session, org.tenant_id, member.user_id
            )
            member_user_id = member.user_id
            session.delete(member)
            session.commit()
            if deactivated_keys:
                api_key_service.invalidate_resolve_cache()
            logger.info(
                "organization member removed org_id=%s member_id=%s user_id=%s "
                "keys_revoked=%s actor_user_id=%s",
                org_id,
                member_id,
                member_user_id,
                deactivated_keys,
                actor_user_id,
            )
            return True

    def accept_invitation(
        self, org_id: int, member_id: int | None, user_id: str
    ) -> OrganizationMember | None:
        """Activate an invited membership belonging to ``user_id``."""
        with self._get_session() as session:
            if self._lock_organization(session, org_id) is None:
                return None
            filters = [
                OrganizationMember.org_id == org_id,
                OrganizationMember.user_id == user_id,
            ]
            if member_id is not None:
                filters.append(OrganizationMember.id == member_id)
            member = session.scalar(
                select(OrganizationMember).where(*filters).with_for_update()
            )
            if member is None:
                return None
            if member.status != "invited":
                raise OrganizationInvitationError(
                    f"Invitation is not pending (current status: '{member.status}')."
                )
            member.status = "active"
            session.commit()
            session.refresh(member)
            logger.info(
                "organization invitation accepted org_id=%s member_id=%s user_id=%s",
                org_id,
                member.id,
                member.user_id,
            )
            return member


organization_service = OrganizationService()


def get_organization_service() -> OrganizationService:
    return organization_service
