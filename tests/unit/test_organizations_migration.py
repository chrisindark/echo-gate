"""Hermetic checks for the organizations migration RLS directives.

The actual Postgres RLS enforcement test lives in
``tests/integration/test_rls.py`` and runs when a migrated Postgres is
available. This test guards the SQL directives in between.
"""

from pathlib import Path

MIGRATION = Path("alembic/versions/d7e8f9a0b1c2_add_organizations.py").read_text()


def test_migration_enables_rls_on_both_organization_tables():
    assert "ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;" in MIGRATION
    assert "ALTER TABLE organization_members ENABLE ROW LEVEL SECURITY;" in MIGRATION


def test_migration_grants_and_policies_target_application_role():
    for table in ("organizations", "organization_members"):
        assert f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table}" in MIGRATION
        assert f"CREATE POLICY {table}_app_policy ON {table}" in MIGRATION
        assert 'TO "{_ROLE}"' in MIGRATION
    assert "op.get_bind()" not in MIGRATION
    assert "DROP POLICY IF EXISTS organizations_app_policy" in MIGRATION
    assert "DROP POLICY IF EXISTS organization_members_app_policy" in MIGRATION


def test_migration_does_not_modify_existing_tables():
    upgrade = MIGRATION.split("def downgrade()", 1)[0]
    assert "op.alter_column" not in upgrade
    assert "op.add_column" not in upgrade
    assert "op.drop_column" not in upgrade
    assert "op.drop_table" not in upgrade
