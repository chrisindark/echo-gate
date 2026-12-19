import unittest

from app.core.bulkhead import BulkheadLimitExceededException, BulkheadManager


class TestBulkhead(unittest.IsolatedAsyncioTestCase):
    async def test_bulkhead_allows_within_limits(self):
        manager = BulkheadManager(global_max_concurrency=2, provider_max_concurrency=2)
        async with manager.acquire("openai"):
            self.assertEqual(manager.active_global_count, 1)
            self.assertEqual(manager.active_provider_count("openai"), 1)
        self.assertEqual(manager.active_global_count, 0)
        self.assertEqual(manager.active_provider_count("openai"), 0)

    async def test_global_concurrency_limit_sheds_load(self):
        manager = BulkheadManager(global_max_concurrency=1, provider_max_concurrency=5)
        async with manager.acquire("openai"):
            # Second concurrent request exceeds global limit
            with self.assertRaises(BulkheadLimitExceededException) as ctx:
                async with manager.acquire("groq"):
                    pass
            self.assertEqual(ctx.exception.status_code, 429)
            self.assertIn("Global", ctx.exception.detail)

    async def test_provider_concurrency_limit_sheds_load_for_that_provider(self):
        manager = BulkheadManager(global_max_concurrency=10, provider_max_concurrency=1)
        async with manager.acquire("openai"):
            # Same provider exceeds provider limit
            with self.assertRaises(BulkheadLimitExceededException) as ctx:
                async with manager.acquire("openai"):
                    pass
            self.assertEqual(ctx.exception.status_code, 429)
            self.assertIn("openai", ctx.exception.detail)

            # Different provider can still acquire permit!
            async with manager.acquire("gemini"):
                self.assertEqual(manager.active_provider_count("gemini"), 1)

    async def test_global_semaphore_tracks_its_configured_limit(self):
        from unittest.mock import patch

        from app.core.config import config

        manager = BulkheadManager()
        with patch.object(config, "GLOBAL_MAX_CONCURRENCY", 7):
            first = manager._ensure_global_semaphore()
            self.assertIs(manager._ensure_global_semaphore(), first)
            self.assertEqual(manager._global_limit, 7)

        with patch.object(config, "GLOBAL_MAX_CONCURRENCY", 9):
            second = manager._ensure_global_semaphore()
            self.assertIsNot(second, first)
            self.assertEqual(manager._global_limit, 9)

    async def test_tenant_concurrency_limit_sheds_load(self):
        manager = BulkheadManager(
            global_max_concurrency=10, provider_max_concurrency=10
        )
        # Tenant cap of 1: first request acquires, second is shed with 429
        async with manager.acquire("openai", tenant_id="tenant-a", max_concurrency=1):
            self.assertEqual(manager.active_tenant_count("tenant-a"), 1)
            with self.assertRaises(BulkheadLimitExceededException) as ctx:
                async with manager.acquire(
                    "groq", tenant_id="tenant-a", max_concurrency=1
                ):
                    pass
            self.assertEqual(ctx.exception.status_code, 429)
            self.assertIn("tenant-a", ctx.exception.detail)
        # Released after exit
        self.assertEqual(manager.active_tenant_count("tenant-a"), 0)

    async def test_tenant_concurrency_isolation(self):
        manager = BulkheadManager(
            global_max_concurrency=10, provider_max_concurrency=10
        )
        # Tenant-a at cap, tenant-b can still acquire
        async with manager.acquire("openai", tenant_id="tenant-a", max_concurrency=1):
            async with manager.acquire("groq", tenant_id="tenant-b", max_concurrency=1):
                self.assertEqual(manager.active_tenant_count("tenant-a"), 1)
                self.assertEqual(manager.active_tenant_count("tenant-b"), 1)

    async def test_tenant_without_cap_not_tracked(self):
        manager = BulkheadManager(
            global_max_concurrency=10, provider_max_concurrency=10
        )
        async with manager.acquire("openai"):
            self.assertEqual(manager.active_tenant_count("tenant-a"), 0)


if __name__ == "__main__":
    unittest.main()
