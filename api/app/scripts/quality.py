"""Developer quality tasks exposed as console scripts.

Poetry script entries must point at importable callables (``module:function``),
not shell command strings, so these thin wrappers delegate to the project's
pinned ruff (and compileall for syntax verification).
"""

from __future__ import annotations

import subprocess
import sys

TARGETS = ("api/app", "tests")


def _run(*commands: list[str]) -> int:
    for command in commands:
        result = subprocess.run(
            [sys.executable, "-m", "ruff", *command],
            check=False,
        )
        if result.returncode != 0:
            return result.returncode
    return 0


def format_code() -> None:
    """Auto-fix lint issues and format Python sources."""
    raise SystemExit(_run(["check", "--fix", *TARGETS], ["format", *TARGETS]))


def lint() -> None:
    """Report lint and formatting issues without modifying files."""
    raise SystemExit(_run(["check", *TARGETS], ["format", "--check", *TARGETS]))


def check() -> None:
    """Run lint, format check, and bytecode compilation."""
    code = _run(["check", *TARGETS], ["format", "--check", *TARGETS])
    if code != 0:
        raise SystemExit(code)
    compile_result = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", *TARGETS],
        check=False,
    )
    raise SystemExit(compile_result.returncode)
