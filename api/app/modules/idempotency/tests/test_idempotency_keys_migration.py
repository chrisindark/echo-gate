"""Hermetic checks for the idempotency_keys migration directives.

The real Postgres RLS/privilege checks run in
``test_idempotency_postgres_store.py`` when a migrated Postgres is available.
"""

from pathlib import Path

MIGRATION_PATH = Path("alembic/versions/e9f0a1b2c3d4_add_idempotency_keys.py")
MIGRATION = MIGRATION_PATH.read_text()


def test_migration_revision_follows_base_revision():
    assert 'revision: str = "e9f0a1b2c3d4"' in MIGRATION
    assert 'down_revision: str | None = "d7e8f9a0b1c2"' in MIGRATION


def test_migration_creates_idempotency_keys_with_unique_constraint():
    assert 'op.create_table(\n        "idempotency_keys"' in MIGRATION
    assert 'UniqueConstraint(\n            "owner_hash", "key_hash"' in MIGRATION
    assert 'name="uq_idempotency_keys_owner_key"' in MIGRATION
    assert 'op.create_index(\n        "ix_idempotency_keys_expires_at"' in MIGRATION


def test_migration_creates_idempotency_keys_with_rls_enabled_and_forced():
    assert "ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;" in MIGRATION
    assert "ALTER TABLE idempotency_keys FORCE ROW LEVEL SECURITY;" in MIGRATION


def test_migration_grants_and_permissive_app_role_policy():
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys" in MIGRATION
    assert "CREATE POLICY idempotency_keys_app_policy ON idempotency_keys" in MIGRATION
    assert 'TO "{_APP_ROLE}"' in MIGRATION
    assert "USING (true)" in MIGRATION
    assert "WITH CHECK (true)" in MIGRATION


def test_migration_downgrade_reverses_cleanly():
    downgrade = MIGRATION.split("def downgrade()", 1)[1]
    assert (
        '"DROP POLICY IF EXISTS idempotency_keys_app_policy ON idempotency_keys;"'
        in downgrade
    )
    assert (
        'op.drop_index("ix_idempotency_keys_expires_at", table_name="idempotency_keys")'
        in downgrade
    )
    assert 'op.drop_table("idempotency_keys")' in downgrade
