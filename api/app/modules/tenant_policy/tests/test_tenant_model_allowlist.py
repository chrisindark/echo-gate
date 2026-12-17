"""Unit tests for the per-tenant model allowlist service (Phase 8.3)."""

from __future__ import annotations

import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.tenant_policy.tenant_model_allowlist_schema import (
    TenantModelAllowlistCreate,
    TenantModelAllowlistUpdate,
)
from app.modules.tenant_policy.tenant_model_allowlist_service import (
    tenant_model_allowlist_service,
)


class TestTenantModelAllowlistServiceUnit(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.service = tenant_model_allowlist_service.__class__(
            session_factory=self.Session,
            session_factory_read=self.Session,
        )
        self.admin = AdminKeyIdentity(
            key_id=1, name="ops-admin", scopes=frozenset({"admin:*"})
        )

    def tearDown(self):
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def test_requires_admin_identity(self):
        with self.assertRaises(ValueError):
            self.service.list_allowlist(admin=None)  # type: ignore[arg-type]

    def test_crud_lifecycle(self):
        # Empty initially
        items, total = self.service.list_allowlist(self.admin)
        self.assertEqual(total, 0)

        # Create
        created = self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="openai", model="gpt-4o"
            ),
            self.admin,
        )
        self.assertEqual(created.tenant_id, "acme")
        self.assertEqual(created.service, "openai")
        self.assertEqual(created.model, "gpt-4o")
        self.assertTrue(created.is_active)

        # Duplicate create reactivates instead of erroring
        recreated = self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="openai", model="gpt-4o"
            ),
            self.admin,
        )
        self.assertEqual(recreated.id, created.id)
        self.assertTrue(recreated.is_active)

        # List
        items, total = self.service.list_allowlist(self.admin)
        self.assertEqual(total, 1)

        # Get
        entry = self.service.get_allowlist_entry("acme", "openai", "gpt-4o", self.admin)
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertTrue(entry.is_active)

        # Update (deactivate)
        updated = self.service.update_allowlist_entry(
            "acme",
            "openai",
            "gpt-4o",
            TenantModelAllowlistUpdate(is_active=False),
            self.admin,
        )
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertFalse(updated.is_active)

        # Delete
        self.assertTrue(
            self.service.delete_allowlist_entry("acme", "openai", "gpt-4o", self.admin)
        )
        items, total = self.service.list_allowlist(self.admin)
        self.assertEqual(total, 0)

    def test_get_effective_model_set_global_fallback(self):
        # No tenant rows -> falls back to global registry
        effective = self.service.get_effective_model_set("acme")
        self.assertEqual(effective.tenant_id, "acme")
        self.assertEqual(effective.source, "global")
        # Global registry has openai models
        self.assertIn("openai", effective.allowed_models)
        self.assertIn("gpt-4o-mini", effective.allowed_models.get("openai", []))

    def test_get_effective_model_set_tenant_restriction(self):
        # Add allowlist rows for acme
        self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="openai", model="gpt-4o-mini"
            ),
            self.admin,
        )
        self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="openai", model="gpt-4o"
            ),
            self.admin,
        )
        self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="claude", model="claude-3-haiku-20240307"
            ),
            self.admin,
        )

        effective = self.service.get_effective_model_set("acme")
        self.assertEqual(effective.source, "tenant")
        # Only the allowlisted models remain (intersected with global)
        self.assertEqual(
            effective.allowed_models.get("openai", []),
            ["gpt-4o", "gpt-4o-mini"],
        )
        self.assertEqual(
            effective.allowed_models.get("claude", []),
            ["claude-3-haiku-20240307"],
        )

    def test_is_model_allowed(self):
        self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="openai", model="gpt-4o-mini"
            ),
            self.admin,
        )

        self.assertTrue(self.service.is_model_allowed("acme", "openai", "gpt-4o-mini"))
        self.assertFalse(self.service.is_model_allowed("acme", "openai", "gpt-4o"))
        self.assertFalse(
            self.service.is_model_allowed("acme", "claude", "claude-haiku-3")
        )

        # No tenant rows -> global registry applies
        self.assertTrue(self.service.is_model_allowed("other", "openai", "gpt-4o-mini"))

    def test_is_alias_usable(self):
        # No tenant rows -> global aliases usable
        self.assertTrue(self.service.is_alias_usable(None, "fast"))

        # Restrict acme to only groq (which hosts the first 'fast' target)
        self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="groq", model="openai/gpt-oss-20b"
            ),
            self.admin,
        )
        # 'fast' alias targets: groq/gpt-oss-20b (allowed), google-genai/gemini-3.1-flash-lite (not allowed), openai/gpt-4o-mini (not allowed)
        # At least one target is allowed -> usable
        self.assertTrue(self.service.is_alias_usable("acme", "fast"))

        # Restrict acme to a model not in any 'fast' target
        self.service.create_allowlist_entry(
            TenantModelAllowlistCreate(
                tenant_id="acme", service="openai", model="gpt-4o"
            ),
            self.admin,
        )
        # Now acme has openai/gpt-4o AND groq/gpt-oss-20b. 'fast' still usable via groq target.
        self.assertTrue(self.service.is_alias_usable("acme", "fast"))

    def test_invalidate_cache(self):
        self.service.get_effective_model_set("acme")  # populate cache
        self.service.invalidate_cache("acme")
        # Should still work after invalidation (re-resolves)
        effective = self.service.get_effective_model_set("acme")
        self.assertEqual(effective.tenant_id, "acme")


if __name__ == "__main__":
    unittest.main()
