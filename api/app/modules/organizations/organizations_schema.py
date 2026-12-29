from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MemberStatus = Literal["active", "invited", "suspended"]

OrgName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
OrgSlug = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
MemberUserId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class OrganizationCreate(BaseModel):
    name: OrgName
    slug: OrgSlug | None = None


class OrganizationUpdate(BaseModel):
    name: OrgName | None = None
    slug: OrgSlug | None = None


class OrganizationResponse(BaseModel):
    id: int
    tenant_id: str
    name: str
    slug: str | None = None
    created_by_user_id: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OrganizationWithMembershipResponse(OrganizationResponse):
    scopes: list[str]
    status: str


class OrganizationMemberCreate(BaseModel):
    user_id: MemberUserId
    email: str | None = Field(default=None, max_length=255)
    scopes: list[str] = Field(
        default_factory=lambda: ["keys:read", "usage:read", "quota:read"],
        min_length=1,
    )
    status: MemberStatus = "active"


class OrganizationMemberUpdate(BaseModel):
    scopes: list[str] | None = Field(default=None, min_length=1)
    status: MemberStatus | None = None


class OrganizationMemberResponse(BaseModel):
    id: int
    org_id: int
    user_id: str
    email: str | None = None
    scopes: list[str]
    status: str
    invited_by_user_id: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OrphanedOrgCacheCleanupRequest(BaseModel):
    dry_run: bool = True


class OrphanedOrgCacheTenantResult(BaseModel):
    tenant_id: str
    qdrant_matched: int = 0
    qdrant_deleted: int = 0
    redis_matched: int = 0
    redis_deleted: int = 0
    redis_errors: int = 0
    qdrant_error: str | None = None


class OrphanedOrgCacheCleanupResponse(BaseModel):
    dry_run: bool
    live_organizations: int
    orphaned_tenants: list[OrphanedOrgCacheTenantResult]
    vector_cache_error: str | None = None
    redis_scan_error: str | None = None
