"""Hermetic checks for the llm_quota_counters migration directives.

The real Postgres RLS/privilege checks run in
``test_llm_quota_postgres_fallback.py`` when a migrated Postgres is available.
"""

from pathlib import Path

MIGRATION_PATH = Path("alembic/versions/c4d5e6f7a8b9_add_llm_quota_counters.py")
MIGRATION = MIGRATION_PATH.read_text()


def test_migration_revision_follows_current_head():
    assert 'revision: str = "c4d5e6f7a8b9"' in MIGRATION
    assert 'down_revision: str | None = "d7e8f9a0b1c2"' in MIGRATION


def test_migration_creates_llm_quota_counters_with_rls_enabled_and_forced():
    assert 'op.create_table(\n        "llm_quota_counters"' in MIGRATION
    assert "ALTER TABLE llm_quota_counters ENABLE ROW LEVEL SECURITY;" in MIGRATION
    assert "ALTER TABLE llm_quota_counters FORCE ROW LEVEL SECURITY;" in MIGRATION


def test_migration_grants_and_permissive_app_role_policy():
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON llm_quota_counters" in MIGRATION
    assert (
        "CREATE POLICY llm_quota_counters_app_policy ON llm_quota_counters" in MIGRATION
    )
    assert 'TO "{_APP_ROLE}"' in MIGRATION
    assert "USING (true)" in MIGRATION
    assert "WITH CHECK (true)" in MIGRATION


def test_migration_downgrade_reverses_cleanly():
    downgrade = MIGRATION.split("def downgrade()", 1)[1]
    assert (
        "DROP POLICY IF EXISTS llm_quota_counters_app_policy ON llm_quota_counters;"
        in downgrade
    )
    assert 'op.drop_index("ix_llm_quota_counters_expires_at"' in downgrade
    assert 'op.drop_table("llm_quota_counters")' in downgrade
