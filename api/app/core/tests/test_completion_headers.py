"""One definition of cache-hit status for headers and degradation reporting."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.core.completion_headers import (
    completion_headers,
    is_cache_hit,
    parse_timeout_budget,
)
from app.core.config import config
from app.core.constants import EchoGateHeaders


@pytest.mark.parametrize(
    ("cache_info", "expected"),
    [
        ({"cache_hit": True, "matched": True}, True),
        ({"cache_hit": False, "matched": True}, True),
        ({"cache_hit": True}, True),
        ({"matched": True}, True),
        ({"cache_hit": False, "matched": False}, False),
        ({}, False),
        (None, False),
        ("not-a-dict", False),
    ],
)
def test_is_cache_hit(cache_info, expected):
    assert is_cache_hit(cache_info) is expected


def test_completion_headers_report_hit_for_either_cache_key():
    request = SimpleNamespace(cache_bypassed=False, disable_log=False)
    response = SimpleNamespace(cache_info={"matched": True})
    assert (
        completion_headers(request=request, response=response)[EchoGateHeaders.CACHE]
        == "HIT"
    )


def test_completion_headers_report_bypass_over_hit():
    request = SimpleNamespace(cache_bypassed=True, disable_log=False)
    response = SimpleNamespace(cache_info={"cache_hit": True})
    assert (
        completion_headers(request=request, response=response)[EchoGateHeaders.CACHE]
        == "BYPASS"
    )


def test_timeout_budget_header_takes_precedence_over_default():
    request = SimpleNamespace(headers={EchoGateHeaders.TIMEOUT_BUDGET_MS: "1234"})
    with patch.object(config, "DEFAULT_TIMEOUT_BUDGET_MS", 55000):
        assert parse_timeout_budget(request) == 1234.0


def test_timeout_budget_uses_server_default_when_header_is_absent():
    with patch.object(config, "DEFAULT_TIMEOUT_BUDGET_MS", 55000):
        assert parse_timeout_budget(SimpleNamespace(headers={})) == 55000.0


def test_timeout_budget_default_is_opt_in():
    with patch.object(config, "DEFAULT_TIMEOUT_BUDGET_MS", 0):
        assert parse_timeout_budget(SimpleNamespace(headers={})) is None
