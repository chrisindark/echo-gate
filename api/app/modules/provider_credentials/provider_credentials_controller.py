"""Tenant self-service routes for BYOK provider credentials.

Authentication is the Supabase user session; the tenant is taken from the
verified identity, never from a header or query parameter. Responses contain
metadata only — the secret is encrypted at rest and is never read back.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.dependencies import get_provider_credential_service
from app.core.guards import UserSessionIdentity, user_auth_guard
from app.core.responses import BaseAPIResponse
from app.modules.provider_credentials.provider_credentials_schema import (
    ProviderCredentialCreate,
    ProviderCredentialResponse,
)
from app.modules.provider_credentials.provider_credentials_service import (
    DuplicateProviderCredentialError,
    ProviderCredentialError,
    ProviderCredentialService,
)

logger = logging.getLogger(__name__)

user_api_v1_router = APIRouter(
    prefix="/api/v1/user/provider-credentials", tags=["Provider Credentials"]
)


def _as_response(record: object) -> ProviderCredentialResponse:
    return ProviderCredentialResponse.model_validate(record)


@user_api_v1_router.get(
    "",
    response_model=BaseAPIResponse[list[ProviderCredentialResponse]],
    summary="List BYOK provider credentials for current tenant",
)
def list_provider_credentials(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: ProviderCredentialService = Depends(get_provider_credential_service),
):
    records = service.list_metadata(user.tenant_id, skip=skip, limit=limit)
    return BaseAPIResponse.success_response([_as_response(r) for r in records])


@user_api_v1_router.post(
    "",
    response_model=BaseAPIResponse[ProviderCredentialResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Store a BYOK provider credential for current tenant",
)
def create_provider_credential(
    data: ProviderCredentialCreate,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: ProviderCredentialService = Depends(get_provider_credential_service),
):
    """Encrypt and store a provider key. Only metadata is returned."""
    try:
        record = service.create(
            tenant_id=user.tenant_id,
            provider=data.provider,
            label=data.label,
            secret=data.api_key,
        )
    except DuplicateProviderCredentialError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except ProviderCredentialError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return BaseAPIResponse.success_response(_as_response(record))


@user_api_v1_router.delete(
    "/{credential_id}",
    response_model=BaseAPIResponse[None],
    summary="Revoke a BYOK provider credential for current tenant",
)
def revoke_provider_credential(
    credential_id: int,
    user: UserSessionIdentity = Depends(user_auth_guard),
    service: ProviderCredentialService = Depends(get_provider_credential_service),
):
    try:
        revoked = service.revoke(credential_id, user.tenant_id)
    except ProviderCredentialError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    if not revoked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provider credential {credential_id} not found.",
        )
    return BaseAPIResponse.success_response(None)
