"""Configured guardrail rules are parsed once per distinct configuration."""

import json

from app.core.config import config
from app.modules.guardrails.guardrails_service import (
    _parse_configured_rules,
    _parse_rules_json,
)


def test_configured_rules_are_parsed_once():
    original = config.GUARDRAILS_RULES_JSON
    _parse_rules_json.cache_clear()
    config.GUARDRAILS_RULES_JSON = json.dumps(
        [{"id": "cache-test", "patterns": ["secret"]}]
    )
    try:
        first = _parse_configured_rules()
        second = _parse_configured_rules()
        assert first == second
        assert first[0].id == "cache-test"
        assert _parse_rules_json.cache_info().hits >= 1
    finally:
        config.GUARDRAILS_RULES_JSON = original
        _parse_rules_json.cache_clear()
