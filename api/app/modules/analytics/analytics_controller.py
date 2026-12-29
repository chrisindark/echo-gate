import logging
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.guards import (
    api_key_auth_guard,
    enforce_tenant_query_scope,
    require_org_scope,
)
from app.core.responses import BaseAPIResponse
from app.modules.analytics.analytics_schema import (
    AnalyticsDashboardResponse,
    LatencyMetricsResponse,
    MetadataBreakdownResponse,
)
from app.modules.analytics.analytics_service import AnalyticsService

logger = logging.getLogger(__name__)

api_v1_router = APIRouter(prefix="/api/v1/analytics", tags=["Analytics"])


@api_v1_router.get(
    "/dashboard",
    response_model=BaseAPIResponse[AnalyticsDashboardResponse],
    dependencies=[
        Depends(api_key_auth_guard),
        Depends(require_org_scope("gateway:read")),
    ],
)
def get_dashboard_data(
    http_request: Request,
    time_range: str | None = Query(
        None,
        description="Time range shortcut: 1h, 3h, 6h, 12h, 1d, 3d, 7d, 14d, 30d",
    ),
    start_time: datetime | None = Query(
        None, description="Start time for analytics range"
    ),
    end_time: datetime | None = Query(None, description="End time for analytics range"),
    tenant_id: str | None = Query(None, description="Optional tenant ID filter"),
    group_by: Literal["app", "agent", "workflow", "customer_id"] = Query(
        "app",
        description=(
            "Bounded metadata tag to split spend and latency by "
            "(app, agent, workflow, customer_id)."
        ),
    ),
    db_read: Session = Depends(get_db),
):
    """
    Get aggregated analytics data for the dashboard (KPIs, time series, cache performance, model breakdown, and latency metrics).
    """
    tenant_id = enforce_tenant_query_scope(http_request, tenant_id)
    analytics_service = AnalyticsService(db_read)
    try:
        data = analytics_service.get_dashboard_data(
            time_range=time_range,
            start_time=start_time,
            end_time=end_time,
            tenant_id=tenant_id,
            group_by=group_by,
        )
        return BaseAPIResponse.success_response(data)
    except Exception:
        logger.exception("Failed to get analytics dashboard data")
        raise


@api_v1_router.get(
    "/latency",
    response_model=BaseAPIResponse[LatencyMetricsResponse],
    dependencies=[
        Depends(api_key_auth_guard),
        Depends(require_org_scope("gateway:read")),
    ],
)
def get_latency_metrics(
    http_request: Request,
    time_range: str | None = Query(
        None,
        description="Time range shortcut: 1h, 3h, 6h, 12h, 1d, 3d, 7d, 14d, 30d",
    ),
    start_time: datetime | None = Query(
        None, description="Start time for analytics range"
    ),
    end_time: datetime | None = Query(None, description="End time for analytics range"),
    tenant_id: str | None = Query(None, description="Optional tenant ID filter"),
    db_read: Session = Depends(get_db),
):
    """
    Get detailed latency metrics and pipeline breakdown across cache lookup, vector search, reranking, and provider calls.
    """
    tenant_id = enforce_tenant_query_scope(http_request, tenant_id)
    analytics_service = AnalyticsService(db_read)
    try:
        data = analytics_service.get_latency_metrics(
            time_range=time_range,
            start_time=start_time,
            end_time=end_time,
            tenant_id=tenant_id,
        )
        return BaseAPIResponse.success_response(data)
    except Exception:
        logger.exception("Failed to get latency metrics")
        raise


@api_v1_router.get(
    "/group-by",
    response_model=BaseAPIResponse[MetadataBreakdownResponse],
    dependencies=[
        Depends(api_key_auth_guard),
        Depends(require_org_scope("gateway:read")),
    ],
)
def get_metadata_group_by(
    http_request: Request,
    group_by: Literal["app", "agent", "workflow", "customer_id"] = Query(
        "app",
        description=(
            "Bounded metadata tag to split spend and latency by "
            "(app, agent, workflow, customer_id)."
        ),
    ),
    time_range: str | None = Query(
        None,
        description="Time range shortcut: 1h, 3h, 6h, 12h, 1d, 3d, 7d, 14d, 30d",
    ),
    start_time: datetime | None = Query(
        None, description="Start time for analytics range"
    ),
    end_time: datetime | None = Query(None, description="End time for analytics range"),
    tenant_id: str | None = Query(None, description="Optional tenant ID filter"),
    db_read: Session = Depends(get_db),
):
    """Group spend (llm_usage) and latency (gateway_requests) by a metadata tag."""
    tenant_id = enforce_tenant_query_scope(http_request, tenant_id)
    analytics_service = AnalyticsService(db_read)
    try:
        data = analytics_service.get_metadata_breakdown(
            group_by=group_by,
            time_range=time_range,
            start_time=start_time,
            end_time=end_time,
            tenant_id=tenant_id,
        )
        return BaseAPIResponse.success_response(data)
    except Exception:
        logger.exception("Failed to get analytics metadata group-by")
        raise
