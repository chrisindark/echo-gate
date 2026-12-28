"""Echo Gate API package.

Load ``.env.<PYTHON_ENV>`` before any application submodule imports so module
level constants and the config singleton see the same development environment file
that the app (and containers) use.
"""

import os

if os.getenv("PYTHON_ENV", "development").strip().lower() != "test":
    from app.core.env import load_app_env

    load_app_env(os.getenv("PYTHON_ENV", "development"))
