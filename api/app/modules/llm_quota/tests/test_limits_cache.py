"""Hot-path quota rules are cached and invalidated on admin writes."""

from unittest.mock import MagicMock, patch

import pytest

from app.modules.llm_quota.llm_quota_rule_service import LlmQuotaRuleService
from app.modules.llm_quota.llm_quota_service import LlmQuotaService


@pytest.mark.asyncio
async def test_limits_are_cached_until_invalidated():
    LlmQuotaService.clear_limits_cache()
    service = LlmQuotaService(redis_service=MagicMock(), session_factory=MagicMock())
    try:
        with patch.object(
            service, "_query_applicable_limits", return_value=(10, 1000)
        ) as query:
            assert await service.get_applicable_limits(provider="openai") == (10, 1000)
            assert await service.get_applicable_limits(provider="openai") == (10, 1000)
            assert query.call_count == 1

            LlmQuotaRuleService._invalidate_hot_cache()
            assert await service.get_applicable_limits(provider="openai") == (10, 1000)
            assert query.call_count == 2
    finally:
        LlmQuotaService.clear_limits_cache()
