"""User-facing endpoints for creating organisations and managing members."""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.dependencies import get_llm_router_service, get_redis_service
from app.core.guards import UserSessionIdentity, user_auth_guard
from app.core.responses import BaseAPIResponse
from app.modules.organizations.organizations_model import (
    Organization,
    OrganizationMember,
)
from app.modules.organizations.organizations_schema import (
    OrganizationCreate,
    OrganizationMemberCreate,
    OrganizationMemberResponse,
    OrganizationMemberUpdate,
    OrganizationResponse,
    OrganizationUpdate,
    OrganizationWithMembershipResponse,
)
from app.modules.organizations.organizations_service import (
    ORG_KNOWN_SCOPES,
    ORG_WILDCARD_SCOPE,
    InvalidOrgScopeError,
    InvalidOrgSlugError,
    LastOrgAdminError,
    OrganizationConflictError,
    OrganizationInvitationError,
    OrganizationService,
    OrgMemberContext,
    OrgScopeForbiddenError,
    get_organization_service,
    parse_scopes,
)
from app.modules.retention.retention_service import RetentionService

logger = logging.getLogger(__name__)

orgs_api_v1_router = APIRouter(prefix="/api/v1/orgs", tags=["Organizations"])


def _member_to_response(member: OrganizationMember) -> OrganizationMemberResponse:
    return OrganizationMemberResponse(
        id=member.id,
        org_id=member.org_id,
        user_id=member.user_id,
        email=member.email,
        scopes=parse_scopes(member.scopes),
        status=member.status,
        invited_by_user_id=member.invited_by_user_id,
        created_at=member.created_at,
        updated_at=member.updated_at,
    )


def _org_with_membership(
    org: Organization, member: OrganizationMember
) -> OrganizationWithMembershipResponse:
    return OrganizationWithMembershipResponse(
        id=org.id,
        tenant_id=org.tenant_id,
        name=org.name,
        slug=org.slug,
        created_by_user_id=org.created_by_user_id,
        created_at=org.created_at,
        updated_at=org.updated_at,
        scopes=parse_scopes(member.scopes),
        status=member.status,
    )


def _require_org_access(
    org_id: int,
    user: UserSessionIdentity,
    service: OrganizationService,
    required_scope: str,
) -> OrgMemberContext:
    ctx = service.resolve_member_context(org_id, user.user_id)
    if ctx is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Organisation with ID {org_id} not found.",
        )
    if not ctx.has_scope(required_scope):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Organisation membership lacks the '{required_scope}' scope. "
                f"Granted: {', '.join(sorted(ctx.scopes)) or 'none'}."
            ),
        )
    return ctx


async def _purge_tenant_cache(
    tenant_id: str, router: object, redis_service: object
) -> None:
    """Best-effort cache purge after org deletion; never fail the request."""
    try:
        cache_service = getattr(router, "llm_cache_service", None)
        await RetentionService().erase_tenant_cache(
            tenant_id=tenant_id,
            dry_run=False,
            llm_cache_service=cache_service,
            redis_service=redis_service,
        )
    except Exception:
        logger.warning(
            "Organization cache purge failed for tenant_id=%s", tenant_id, exc_info=True
        )


@orgs_api_v1_router.get(
    "/scopes",
    response_model=BaseAPIResponse[list[str]],
    summary="List valid organisation member scopes",
)
def list_org_scopes(
    user: UserSessionIdentity = Depends(user_auth_guard),
):
    del user
    return BaseAPIResponse.success_response(
        [ORG_WILDCARD_SCOPE, *sorted(ORG_KNOWN_SCOPES)]
    )


@orgs_api_v1_router.get(
    "",
    response_model=BaseAPIResponse[list[OrganizationWithMembershipResponse]],
    summary="List organisations the current user belongs to",
)
def list_my_organizations(
    include_inactive: bool = Query(False),
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    rows = service.list_organizations_for_user(
        user.user_id, include_inactive=include_inactive
    )
    return BaseAPIResponse.success_response(
        [_org_with_membership(org, member) for org, member in rows]
    )


@orgs_api_v1_router.post(
    "",
    response_model=BaseAPIResponse[OrganizationWithMembershipResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create a new organisation",
)
def create_organization(
    data: OrganizationCreate,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    try:
        org, member = service.create_organization(
            creator_user_id=user.user_id,
            data=data,
            creator_email=user.email,
        )
    except InvalidOrgSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except OrganizationConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    return BaseAPIResponse.success_response(_org_with_membership(org, member))


@orgs_api_v1_router.get(
    "/{org_id}",
    response_model=BaseAPIResponse[OrganizationWithMembershipResponse],
    summary="Get organisation details",
)
def get_organization(
    org_id: int,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    ctx = _require_org_access(org_id, user, service, "org:read")
    org = service.get_organization(org_id)
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Organisation with ID {org_id} not found.",
        )
    return BaseAPIResponse.success_response(
        OrganizationWithMembershipResponse(
            id=org.id,
            tenant_id=org.tenant_id,
            name=org.name,
            slug=org.slug,
            created_by_user_id=org.created_by_user_id,
            created_at=org.created_at,
            updated_at=org.updated_at,
            scopes=sorted(ctx.scopes),
            status=ctx.status,
        )
    )


@orgs_api_v1_router.patch(
    "/{org_id}",
    response_model=BaseAPIResponse[OrganizationResponse],
    summary="Update organisation metadata",
)
def update_organization(
    org_id: int,
    data: OrganizationUpdate,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    _require_org_access(org_id, user, service, "org:write")
    try:
        org = service.update_organization(org_id, data, actor_user_id=user.user_id)
    except InvalidOrgSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except OrganizationConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Organisation with ID {org_id} not found.",
        )
    return BaseAPIResponse.success_response(OrganizationResponse.model_validate(org))


@orgs_api_v1_router.delete(
    "/{org_id}",
    response_model=BaseAPIResponse[None],
    summary="Delete an organisation",
)
async def delete_organization(
    org_id: int,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
    router=Depends(get_llm_router_service),
    redis_service=Depends(get_redis_service),
):
    """Delete the organisation and purge its tenant data and cached entries."""
    ctx = _require_org_access(org_id, user, service, "org:*")
    deleted = await asyncio.to_thread(
        service.delete_organization, org_id, actor_user_id=user.user_id
    )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Organisation with ID {org_id} not found.",
        )
    await _purge_tenant_cache(ctx.tenant_id, router, redis_service)
    return BaseAPIResponse.success_response(None)


@orgs_api_v1_router.get(
    "/{org_id}/members",
    response_model=BaseAPIResponse[list[OrganizationMemberResponse]],
    summary="List organisation members",
)
def list_members(
    org_id: int,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    _require_org_access(org_id, user, service, "members:read")
    members = service.list_members(org_id)
    return BaseAPIResponse.success_response([_member_to_response(m) for m in members])


@orgs_api_v1_router.post(
    "/{org_id}/members",
    response_model=BaseAPIResponse[OrganizationMemberResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Add a member to an organisation with org scopes",
)
def add_member(
    org_id: int,
    data: OrganizationMemberCreate,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    ctx = _require_org_access(org_id, user, service, "members:write")
    try:
        member = service.add_member(
            org_id=org_id,
            data=data,
            invited_by_user_id=user.user_id,
            actor_scopes=ctx.scopes,
        )
    except OrgScopeForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except InvalidOrgScopeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except OrganizationConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    return BaseAPIResponse.success_response(_member_to_response(member))


@orgs_api_v1_router.patch(
    "/{org_id}/members/{member_id}",
    response_model=BaseAPIResponse[OrganizationMemberResponse],
    summary="Update a member's scopes or status",
)
def update_member(
    org_id: int,
    member_id: int,
    data: OrganizationMemberUpdate,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    ctx = _require_org_access(org_id, user, service, "members:write")
    try:
        member = service.update_member(
            org_id=org_id,
            member_id=member_id,
            data=data,
            actor_scopes=ctx.scopes,
            actor_user_id=user.user_id,
        )
    except OrgScopeForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except InvalidOrgScopeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except LastOrgAdminError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Member with ID {member_id} not found.",
        )
    return BaseAPIResponse.success_response(_member_to_response(member))


@orgs_api_v1_router.delete(
    "/{org_id}/members/{member_id}",
    response_model=BaseAPIResponse[None],
    summary="Remove a member from an organisation",
)
def remove_member(
    org_id: int,
    member_id: int,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    ctx = _require_org_access(org_id, user, service, "members:write")
    try:
        removed = service.remove_member(
            org_id=org_id,
            member_id=member_id,
            actor_scopes=ctx.scopes,
            actor_user_id=user.user_id,
        )
    except OrgScopeForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except LastOrgAdminError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Member with ID {member_id} not found.",
        )
    return BaseAPIResponse.success_response(None)


@orgs_api_v1_router.post(
    "/{org_id}/accept",
    response_model=BaseAPIResponse[OrganizationMemberResponse],
    summary="Accept the current user's pending organisation invitation",
)
def accept_my_invitation(
    org_id: int,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    """Activate the caller's own invited membership for ``org_id``."""
    try:
        member = service.accept_invitation(
            org_id=org_id, member_id=None, user_id=user.user_id
        )
    except OrganizationInvitationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Invitation for organisation ID {org_id} not found.",
        )
    return BaseAPIResponse.success_response(_member_to_response(member))


@orgs_api_v1_router.post(
    "/{org_id}/members/{member_id}/accept",
    response_model=BaseAPIResponse[OrganizationMemberResponse],
    summary="Accept a pending organisation invitation",
)
def accept_invitation(
    org_id: int,
    member_id: int,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: OrganizationService = Depends(get_organization_service),
):
    """Activate the caller's own invited membership."""
    try:
        member = service.accept_invitation(
            org_id=org_id, member_id=member_id, user_id=user.user_id
        )
    except OrganizationInvitationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Invitation with ID {member_id} not found.",
        )
    return BaseAPIResponse.success_response(_member_to_response(member))
