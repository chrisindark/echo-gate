"""Keep the process-wide hot-path limits cache out of test state."""

import pytest

from app.modules.llm_quota.llm_quota_service import LlmQuotaService


@pytest.fixture(autouse=True)
def clear_limits_cache():
    LlmQuotaService.clear_limits_cache()
    yield
    LlmQuotaService.clear_limits_cache()
