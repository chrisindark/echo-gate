"""Schemas for the admin webhook dead-letter inspection surface."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class WebhookDeadLetterResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    delivery_id: str
    event_type: str
    event: dict[str, Any]
    payload: dict[str, Any]
    webhook_url: str | None
    attempts: int
    last_status_code: int | None
    last_error: str | None
    created_at: datetime | None
    failed_at: datetime | None


class WebhookDeadLetterListResponse(BaseModel):
    items: list[WebhookDeadLetterResponse]
    total: int
    skip: int
    limit: int
