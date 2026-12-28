import os

# Tests must never inherit a developer's .env.development / .env: it can enable
# guardrails, disable inference roles, or point at a live database. `test` is
# an explicit env mode: load_app_env() skips all file fallbacks for it, so the
# values below are the only environment the suite sees unless a test sets one
# explicitly or CI injects one.
os.environ["PYTHON_ENV"] = "test"

_DEFAULTS = {
    # Keep the test suite unrestricted: anonymous callers may use any
    # configured provider/model. Tests that exercise the allowlist set the env
    # var themselves and instantiate Config() directly.
    "ANONYMOUS_ALLOWED_PROVIDERS": "*",
    "ALLOW_ANONYMOUS": "true",
    "SECURITY_HEADERS_ENABLED": "true",
    # Middleware-level request throttling is exercised in dedicated tests with
    # a small limit; keeping it off here stops unrelated tests sharing a bucket.
    "REQUEST_RATE_LIMIT_ENABLED": "false",
    "ENABLED_SURFACES": "all",
    "CACHE_MODE": "disabled",
    "INFERENCE_BASE_URL": "",
    "EVENTS_ENABLED": "true",
    # The serving pipeline stays inert unless a test explicitly opts in.
    # Without these, a developer's .env.development could rewrite prompts through
    # guardrail injection and silently break optimization/cache tests.
    "GUARDRAILS_ENABLED": "false",
    "USE_RERANKER_MODEL": "true",
    "USE_RELEVANCE_MODEL": "true",
    "USE_NLI_MODEL": "true",
    "INFERENCE_EMBEDDING_DIM": "384",
    "SUPABASE_AUTH_ENABLED": "false",
    "DATABASE_URL": "postgresql+psycopg://echo_gate_app:echo_gate_app@localhost:5432/echo_gate",
    "DATABASE_URL_READ": "postgresql+psycopg://echo_gate_app:echo_gate_app@localhost:5432/echo_gate",
}
for _key, _value in _DEFAULTS.items():
    os.environ.setdefault(_key, _value)
