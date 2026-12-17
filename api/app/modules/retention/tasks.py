"""Celery task for scheduled retention sweeps (Phase 7.2)."""

from __future__ import annotations

import logging

from app.core.config import config
from app.modules.retention.retention_service import RetentionService
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


def execute_retention_sweep_job(*, dry_run: bool = False) -> dict:
    if not config.RETENTION_ENABLED:
        logger.info("Retention sweep skipped (RETENTION_ENABLED=false)")
        return {"skipped": True, "reason": "RETENTION_ENABLED=false"}
    result = RetentionService().run_retention_sweep(dry_run=dry_run)
    return result.model_dump()


@celery_app.task(name="run_retention_sweep")
def run_retention_sweep():
    return execute_retention_sweep_job(dry_run=False)
