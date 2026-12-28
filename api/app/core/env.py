"""Environment loading and synchronization utilities.

Ensures that `.env.<PYTHON_ENV>` (or `.env`) is safely loaded into `os.environ`,
re-synchronizing `config` and `database` when invoked by operational CLIs or app startup.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)


def load_app_env(python_env: str | None = None) -> Path | None:
    """Load the environment file for ``python_env`` into os.environ and reload config.

    Resolution is one-file-per-environment:

    1. ``api/app/.env.<python_env>`` (or repo-root ``.env.<python_env>``).
    2. For non-test environments only, fall back to ``api/app/.env`` (then repo
       root ``.env``) when no specific file exists.
    3. ``test`` never falls back to a developer's ``.env`` file. Tests define
       their environment in the root ``conftest.py`` so local configuration
       cannot change pipeline behaviour underneath them.

    When a specific ``.env.<env>`` file is found it is the sole env file
    loaded; the generic ``.env`` is *not* consulted, so local development
    (``PYTHON_ENV=development`` -> ``api/app/.env.development``) and containers mounting
    that same file do not silently inherit values from another environment.
    Returns the Path of the env file loaded, or None.
    """
    base_dir = Path(__file__).resolve().parent.parent  # api/app
    repo_root = base_dir.parent.parent  # repository root
    env_name = (
        python_env or os.getenv("PYTHON_ENV", "development")
    ).strip() or "development"
    env_file = base_dir / f".env.{env_name}"

    loaded_path: Path | None = None
    specific_candidates = [env_file, repo_root / f".env.{env_name}"]
    for candidate in specific_candidates:
        if candidate.exists() and candidate.is_file():
            load_dotenv(candidate)
            loaded_path = candidate
            logger.info("Loaded environment file: %s", candidate)
            break

    if loaded_path is None:
        if env_name == "test":
            logger.info("Test environment: using variables set by conftest.py.")
        else:
            # Fall back to base .env if no environment-specific file exists.
            for candidate in (base_dir / ".env", repo_root / ".env"):
                if candidate.exists() and candidate.is_file():
                    load_dotenv(candidate)
                    loaded_path = candidate
                    logger.info("Loaded environment file: %s", candidate)
                    break
            if loaded_path is None:
                logger.info(
                    "Environment file not found at %s; using system environment variables.",
                    env_file,
                )

    # Re-sync config if config was already imported
    if "app.core.config" in sys.modules:
        from app.core.config import config

        config.load()

    # Re-sync database if database was already imported
    if "app.core.database" in sys.modules:
        from app.core.database import reload_db_engine

        reload_db_engine()

    return loaded_path
