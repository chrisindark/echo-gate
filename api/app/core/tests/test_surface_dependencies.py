"""Tests for the startup surface-dependency advisory check."""

from __future__ import annotations

import unittest

from app.core.surface_dependencies import (
    DEPENDENCY_CHECKS,
    SURFACE_REQUIREMENTS,
    missing_surface_dependencies,
    warn_missing_surface_dependencies,
)


class _StubConfig:
    """Minimal config surface used by the advisory check."""

    def __init__(
        self,
        *,
        surfaces: tuple[str, ...] = ("all",),
        cache_enabled: bool = False,
        inference_enabled: bool = False,
        byok_enabled: bool = False,
    ) -> None:
        self.ENABLED_SURFACES = set(surfaces)
        self.cache_enabled = cache_enabled
        self.INFERENCE_ENABLED = inference_enabled
        self.BYOK_ENABLED = byok_enabled

    def surface_enabled(self, name: str) -> bool:
        return "all" in self.ENABLED_SURFACES or name in self.ENABLED_SURFACES


class _BrokenConfig(_StubConfig):
    def surface_enabled(self, name: str) -> bool:
        raise RuntimeError("boom")


class TestSurfaceDependencies(unittest.TestCase):
    def test_every_requirement_names_a_known_dependency(self):
        self.assertIn("cache", DEPENDENCY_CHECKS)
        self.assertIn("inference", DEPENDENCY_CHECKS)
        self.assertIn("byok", DEPENDENCY_CHECKS)
        for surface, dependencies in SURFACE_REQUIREMENTS.items():
            self.assertTrue(dependencies, f"{surface} has no requirements")
            for dependency in dependencies:
                self.assertIn(dependency, DEPENDENCY_CHECKS)

    def test_missing_dependency_reported_for_mounted_surface(self):
        cfg = _StubConfig(surfaces=("cache_admin",))
        missing = missing_surface_dependencies(cfg)
        self.assertEqual(missing, {"cache_admin": ["cache"]})

    def test_present_dependency_not_reported(self):
        cfg = _StubConfig(surfaces=("cache_admin",), cache_enabled=True)
        self.assertEqual(missing_surface_dependencies(cfg), {})

    def test_unmounted_surface_not_reported(self):
        cfg = _StubConfig(
            surfaces=("chat", "health"),
            cache_enabled=False,
            inference_enabled=False,
            byok_enabled=False,
        )
        self.assertEqual(missing_surface_dependencies(cfg), {})

    def test_mix_of_present_and_missing_dependencies(self):
        cfg = _StubConfig(
            surfaces=("cache_admin", "verifier", "provider_credentials"),
            cache_enabled=True,
            inference_enabled=False,
            byok_enabled=False,
        )
        missing = missing_surface_dependencies(cfg)
        self.assertEqual(
            missing,
            {
                "verifier": ["inference"],
                "provider_credentials": ["byok"],
            },
        )

    def test_all_enabled_profile_reports_nothing(self):
        cfg = _StubConfig(
            surfaces=("all",),
            cache_enabled=True,
            inference_enabled=True,
            byok_enabled=True,
        )
        self.assertEqual(missing_surface_dependencies(cfg), {})

    def test_warning_logged_once_naming_surface_and_dependency(self):
        cfg = _StubConfig(surfaces=("cache_admin",), cache_enabled=False)
        with self.assertLogs(
            "app.core.surface_dependencies", level="WARNING"
        ) as captured:
            warn_missing_surface_dependencies(cfg)
        self.assertEqual(len(captured.records), 1)
        message = captured.records[0].getMessage()
        self.assertIn("cache_admin", message)
        self.assertIn("cache", message)

    def test_no_warning_for_fully_configured_profile(self):
        cfg = _StubConfig(
            surfaces=("all",),
            cache_enabled=True,
            inference_enabled=True,
            byok_enabled=True,
        )
        with self.assertNoLogs("app.core.surface_dependencies", level="WARNING"):
            warn_missing_surface_dependencies(cfg)

    def test_warn_never_raises_on_broken_config(self):
        # Advisory-only: a failing check must be swallowed, not block startup.
        self.assertIsNone(warn_missing_surface_dependencies(_BrokenConfig()))

    def test_warn_never_raises_on_failing_dependency_check(self):
        original = DEPENDENCY_CHECKS["cache"]
        DEPENDENCY_CHECKS["cache"] = lambda cfg: (_ for _ in ()).throw(
            RuntimeError("check failed")
        )
        try:
            cfg = _StubConfig(surfaces=("cache_admin",))
            missing = missing_surface_dependencies(cfg)
            self.assertEqual(missing, {"cache_admin": ["cache"]})
            self.assertIsNone(warn_missing_surface_dependencies(cfg))
        finally:
            DEPENDENCY_CHECKS["cache"] = original

    def test_default_config_reference_is_supported(self):
        self.assertIsInstance(missing_surface_dependencies(), dict)


if __name__ == "__main__":
    unittest.main()
