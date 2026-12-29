#!/usr/bin/env python3
"""Verify ``api/requirements.txt`` stays in sync with ``pyproject.toml`` / ``poetry.lock``.

Vercel builds the API serverless function inside ``api/`` using
``api/requirements.txt`` rather than the root Poetry files. This script fails
CI when:

* a runtime dependency declared in ``[project].dependencies`` is missing from
  ``poetry.lock``;
* any reachable runtime package (direct or transitive, including marker-split
  lock entries and platform-conditional dependencies) is missing from
  ``api/requirements.txt`` or pinned to a different version;
* ``api/requirements.txt`` pins a version that disagrees with ``poetry.lock``;
* ``api/requirements.txt`` contains a stale package that is not in
  ``poetry.lock`` or only exists in non-runtime groups such as ``dev``.

Usage:
    python scripts/check_api_requirements.py

Exit 0 = in sync; exit 1 = drift detected.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT_PATH = ROOT / "pyproject.toml"
LOCK_PATH = ROOT / "poetry.lock"
REQUIREMENTS_PATH = ROOT / "api" / "requirements.txt"

_SPEC_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*(?:\[([^\]]+)\])?")
_REQ_PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;]+)")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _parse_name_extras(spec: str) -> tuple[str, list[str]] | None:
    match = _SPEC_RE.match(spec.strip())
    if not match:
        return None
    extras = (
        [_norm(extra.strip()) for extra in match.group(2).split(",") if extra.strip()]
        if match.group(2)
        else []
    )
    return _norm(match.group(1)), extras


def _parse_requirements(path: Path) -> dict[str, list[str]]:
    pins: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _REQ_PIN_RE.match(stripped)
        if match:
            versions = pins.setdefault(_norm(match.group(1)), [])
            if match.group(2) not in versions:
                versions.append(match.group(2))
    return pins


def _parse_direct_deps(pyproject: dict) -> list[tuple[str, list[str]]]:
    deps: list[tuple[str, list[str]]] = []
    for spec in pyproject.get("project", {}).get("dependencies", []):
        parsed = _parse_name_extras(spec)
        if parsed is not None:
            deps.append(parsed)
    return deps


def _is_optional_dep(dep_spec: object) -> bool:
    specs = dep_spec if isinstance(dep_spec, list) else [dep_spec]
    return bool(specs) and all(
        isinstance(item, dict) and bool(item.get("optional")) for item in specs
    )


def _index_lock(lock: dict) -> tuple[dict[str, list[dict]], dict[str, set[str]]]:
    main: dict[str, list[dict]] = {}
    groups_by_name: dict[str, set[str]] = {}
    for pkg in lock.get("package", []):
        name = _norm(pkg["name"])
        groups = set(pkg.get("groups") or ["main"])
        groups_by_name.setdefault(name, set()).update(groups)
        if "main" in groups:
            main.setdefault(name, []).append(pkg)
    return main, groups_by_name


def _collect_reachable(
    direct_deps: list[tuple[str, list[str]]],
    locked_main: dict[str, list[dict]],
) -> tuple[dict[str, list[dict]], list[str]]:
    errors: list[str] = []
    reachable: dict[str, list[dict]] = {}
    queue: list[tuple[str, list[str]]] = list(direct_deps)
    seen: set[tuple[str, tuple[str, ...]]] = set()

    while queue:
        name, extras = queue.pop(0)
        key = (name, tuple(sorted(extras)))
        if key in seen:
            continue
        seen.add(key)

        entries = locked_main.get(name)
        if not entries:
            errors.append(f"MISSING IN poetry.lock: {name}")
            continue

        reachable.setdefault(name, entries)

        for entry in entries:
            for dep_name, dep_spec in (entry.get("dependencies") or {}).items():
                if _is_optional_dep(dep_spec):
                    continue
                parsed_dep = _parse_name_extras(dep_name)
                if parsed_dep is not None:
                    queue.append(parsed_dep)

            extras_table = entry.get("extras") or {}
            for extra in extras:
                for extra_spec in extras_table.get(extra, []):
                    parsed_extra = _parse_name_extras(extra_spec)
                    if parsed_extra is not None:
                        queue.append(parsed_extra)

    return reachable, errors


def check_sync(
    pyproject_path: Path = PYPROJECT_PATH,
    lock_path: Path = LOCK_PATH,
    requirements_path: Path = REQUIREMENTS_PATH,
) -> tuple[list[str], dict[str, int]]:
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    req_pins = _parse_requirements(requirements_path)
    locked_main, locked_groups = _index_lock(lock)
    direct_deps = _parse_direct_deps(pyproject)

    reachable, errors = _collect_reachable(direct_deps, locked_main)

    mismatched: set[str] = set()
    for name, req_versions in sorted(req_pins.items()):
        if name not in locked_groups:
            errors.append(
                f"STALE IN api/requirements.txt: {name}=="
                f"{', '.join(sorted(req_versions))} (not in poetry.lock)"
            )
            continue
        if name not in locked_main:
            errors.append(
                f"STALE IN api/requirements.txt: {name}=="
                f"{', '.join(sorted(req_versions))} (lock groups: "
                f"{', '.join(sorted(locked_groups[name]))})"
            )
            continue
        locked_versions = {entry["version"] for entry in locked_main[name]}
        for version in sorted(req_versions):
            if version not in locked_versions:
                mismatched.add(name)
                errors.append(
                    f"VERSION MISMATCH for {name}: poetry.lock="
                    f"{', '.join(sorted(locked_versions))}, "
                    f"api/requirements.txt={version}"
                )

    for name, entries in sorted(reachable.items()):
        if name in mismatched:
            continue
        locked_versions = sorted({entry["version"] for entry in entries})
        req_versions = req_pins.get(name, [])
        if not req_versions:
            for version in locked_versions:
                errors.append(f"MISSING IN api/requirements.txt: {name}=={version}")
            continue
        for version in locked_versions:
            if version not in req_versions:
                errors.append(f"MISSING IN api/requirements.txt: {name}=={version}")

    stats = {
        "direct": len(direct_deps),
        "reachable": len(reachable),
        "pinned": len(req_pins),
    }
    return sorted(set(errors)), stats


def main() -> int:
    errors, stats = check_sync()
    if errors:
        print("api/requirements.txt is out of sync with pyproject.toml / poetry.lock:")
        for err in errors:
            print(f"  - {err}")
        print(
            "\nRegenerate from poetry.lock with:\n"
            "  poetry export --only main --format requirements.txt "
            "--without-hashes -o api/requirements.txt\n"
            "(requires poetry-plugin-export, installed in the Dockerfile build)"
        )
        return 1

    print(
        f"api/requirements.txt is in sync ({stats['direct']} direct, "
        f"{stats['reachable']} reachable runtime packages, "
        f"{stats['pinned']} unique pins verified)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
