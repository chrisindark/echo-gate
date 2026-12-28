"""Admin inspection surface for exhausted webhook deliveries (Phase 7.5)."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.guards import require_admin_scope
from app.core.responses import BaseAPIResponse
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.webhooks.webhook_dead_letter_schema import (
    WebhookDeadLetterListResponse,
    WebhookDeadLetterResponse,
)
from app.modules.webhooks.webhook_dead_letter_service import (
    WebhookDeadLetterService,
    get_webhook_dead_letter_service,
)

RequireWebhookRead = require_admin_scope("webhooks:read")

api_v1_router = APIRouter(
    prefix="/api/v1/admin/webhook-dead-letters",
    tags=["Webhook Dead Letters (Admin)"],
)


@api_v1_router.get(
    "/",
    response_model=BaseAPIResponse[WebhookDeadLetterListResponse],
)
def list_webhook_dead_letters(
    admin: AdminKeyIdentity = Depends(RequireWebhookRead),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    event_type: str | None = Query(None, description="Exact event type filter"),
    delivery_id: str | None = Query(None, description="Exact delivery id filter"),
    created_from: datetime | None = Query(None),
    created_to: datetime | None = Query(None),
    service: WebhookDeadLetterService = Depends(get_webhook_dead_letter_service),
):
    """List exhausted webhook deliveries newest-first."""
    rows, total = service.list_dead_letters(
        admin,
        skip=skip,
        limit=limit,
        event_type=event_type,
        delivery_id=delivery_id,
        created_from=created_from,
        created_to=created_to,
    )
    return BaseAPIResponse.success_response(
        WebhookDeadLetterListResponse(
            items=[WebhookDeadLetterResponse.model_validate(row) for row in rows],
            total=total,
            skip=skip,
            limit=limit,
        )
    )


@api_v1_router.get(
    "/{dead_letter_id}",
    response_model=BaseAPIResponse[WebhookDeadLetterResponse],
)
def get_webhook_dead_letter(
    dead_letter_id: int,
    admin: AdminKeyIdentity = Depends(RequireWebhookRead),
    service: WebhookDeadLetterService = Depends(get_webhook_dead_letter_service),
):
    """Fetch one dead-lettered webhook delivery by id."""
    row = service.get_dead_letter(admin, dead_letter_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Webhook dead letter not found")
    return BaseAPIResponse.success_response(
        WebhookDeadLetterResponse.model_validate(row)
    )
