"""Startup advisory checks for mounted API surfaces and their dependencies.

``ENABLED_SURFACES`` decides which routers are mounted, but a mounted surface
can still depend on a profile switch that is off (the cache, the inference
engine, BYOK). That mismatch is not fatal: the gateway is fail-open and still
starts. This module only warns at startup so an operator notices a surface that
will degrade before traffic reaches it.

Everything here is advisory and failure-tolerant: a broken check must never
raise or block startup.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.core.config import config

logger = logging.getLogger(__name__)


#: How each backing dependency is detected in a config/profile. Each check
#: receives the config object so callers (and tests) can evaluate a stub
#: without mutating the process-global config.
DEPENDENCY_CHECKS = {
    "cache": lambda cfg: bool(cfg.cache_enabled),
    "inference": lambda cfg: bool(getattr(cfg, "INFERENCE_ENABLED", False)),
    "byok": lambda cfg: bool(getattr(cfg, "BYOK_ENABLED", False)),
}

#: Surfaces registered in ``app/main.py`` whose endpoints need a backing
#: profile dependency. Surfaces that work regardless of profile switches
#: (``health``, ``chat``, ``models``, ...) are intentionally absent and never
#: warn.
SURFACE_REQUIREMENTS: Mapping[str, tuple[str, ...]] = {
    "cache_admin": ("cache",),
    "shadow": ("cache",),
    "data_plane": ("inference",),
    "verifier": ("inference",),
    "provider_credentials": ("byok",),
}


def missing_surface_dependencies(cfg: Any = None) -> dict[str, list[str]]:
    """Return ``{surface: [missing_dependency, ...]}`` for mounted surfaces.

    Only surfaces enabled by ``cfg.surface_enabled`` are inspected; an
    unmounted surface never reports its disabled dependency. Dependency check
    failures are treated as missing so the caller can still surface an
    advisory instead of crashing startup.
    """
    target = config if cfg is None else cfg
    missing: dict[str, list[str]] = {}
    for surface, dependencies in SURFACE_REQUIREMENTS.items():
        try:
            if not target.surface_enabled(surface):
                continue
        except Exception:
            # Unknown/unreadable surface state is not something we can advise
            # on; skip it rather than taking down startup.
            continue
        absent: list[str] = []
        for dependency in dependencies:
            check = DEPENDENCY_CHECKS.get(dependency)
            try:
                enabled = bool(check(target)) if check is not None else False
            except Exception:
                enabled = False
            if not enabled:
                absent.append(dependency)
        if absent:
            missing[surface] = absent
    return missing


def warn_missing_surface_dependencies(cfg: Any = None) -> None:
    """Log one advisory warning per mounted surface missing a dependency.

    Warn-only and fail-open: this function never raises and never blocks
    startup. A fully configured profile logs nothing.
    """
    try:
        for surface, dependencies in missing_surface_dependencies(cfg).items():
            logger.warning(
                "Mounted API surface '%s' is missing disabled backing "
                "dependency: %s. The surface is enabled via ENABLED_SURFACES "
                "but its dependency is off; related endpoints may fail or "
                "degrade.",
                surface,
                ", ".join(dependencies),
            )
    except Exception:
        # An advisory must never be the reason startup fails.
        try:
            logger.debug(
                "Surface dependency advisory check failed; ignoring",
                exc_info=True,
            )
        except Exception:
            pass
