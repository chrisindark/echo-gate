import json
from pathlib import Path

from scripts.check_api_requirements import check_sync


def _toml_inline(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_toml_inline(item) for item in value) + "]"
    if isinstance(value, dict):
        items = ", ".join(f"{key} = {_toml_inline(val)}" for key, val in value.items())
        return "{ " + items + " }"
    raise TypeError(f"unsupported TOML value: {value!r}")


def _write_case(
    tmp_path: Path,
    *,
    deps: list[str],
    packages: list[dict],
    requirements: list[str],
) -> tuple[Path, Path, Path]:
    pyproject_path = tmp_path / "pyproject.toml"
    dep_lines = ",\n".join(f'    "{dep}"' for dep in deps)
    pyproject_path.write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = [\n'
        f"{dep_lines}\n]\n",
        encoding="utf-8",
    )

    lock_lines: list[str] = []
    for pkg in packages:
        lock_lines.append("[[package]]")
        lock_lines.append(f'name = "{pkg["name"]}"')
        lock_lines.append(f'version = "{pkg["version"]}"')
        groups = pkg.get("groups", ["main"])
        lock_lines.append(f"groups = {_toml_inline(groups)}")
        if pkg.get("dependencies"):
            lock_lines.append("[package.dependencies]")
            for dep_name, dep_spec in pkg["dependencies"].items():
                lock_lines.append(f"{dep_name} = {_toml_inline(dep_spec)}")
        if pkg.get("extras"):
            lock_lines.append("[package.extras]")
            for extra_name, extra_specs in pkg["extras"].items():
                lock_lines.append(f"{extra_name} = {_toml_inline(extra_specs)}")
        lock_lines.append("")
    lock_path = tmp_path / "poetry.lock"
    lock_path.write_text("\n".join(lock_lines), encoding="utf-8")

    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("\n".join(requirements) + "\n", encoding="utf-8")
    return pyproject_path, lock_path, requirements_path


def test_in_sync_handles_extras_markers_and_split_versions(tmp_path: Path) -> None:
    pyproject, lock, requirements = _write_case(
        tmp_path,
        deps=["foo[bar]>=1.0", "baz>=1.0"],
        packages=[
            {
                "name": "foo",
                "version": "1.0",
                "dependencies": {
                    "qux": ">=1.0",
                    "optional-child": {"version": ">=1.0", "optional": True},
                },
                "extras": {"bar": ["extra-pkg (>=1.0)"]},
            },
            {
                "name": "qux",
                "version": "2.0",
                "dependencies": {
                    "cond": {
                        "version": ">=1.0",
                        "markers": "sys_platform == 'win32'",
                    }
                },
            },
            {"name": "cond", "version": "0.5"},
            {"name": "extra-pkg", "version": "3.0"},
            {"name": "optional-child", "version": "9.0"},
            {
                "name": "baz",
                "version": "1.5",
                "dependencies": {
                    "split": [
                        {
                            "version": ">=1.0",
                            "markers": "python_version == '3.11'",
                        },
                        {
                            "version": ">=2.0",
                            "markers": "python_version >= '3.12'",
                        },
                    ]
                },
            },
            {"name": "split", "version": "1.0"},
            {"name": "split", "version": "2.0"},
        ],
        requirements=[
            "foo==1.0",
            "qux==2.0",
            "cond==0.5",
            "extra-pkg==3.0",
            "baz==1.5",
            "split==1.0 ; python_full_version < '3.12'",
            "split==2.0 ; python_full_version >= '3.12'",
        ],
    )

    errors, stats = check_sync(pyproject, lock, requirements)

    assert errors == []
    assert stats == {"direct": 2, "reachable": 6, "pinned": 6}


def test_missing_transitive_dependency_is_reported(tmp_path: Path) -> None:
    pyproject, lock, requirements = _write_case(
        tmp_path,
        deps=["foo>=1.0"],
        packages=[
            {"name": "foo", "version": "1.0", "dependencies": {"bar": ">=1.0"}},
            {"name": "bar", "version": "1.2"},
        ],
        requirements=["foo==1.0"],
    )

    errors, _ = check_sync(pyproject, lock, requirements)

    assert errors == ["MISSING IN api/requirements.txt: bar==1.2"]


def test_transitive_version_drift_is_reported(tmp_path: Path) -> None:
    pyproject, lock, requirements = _write_case(
        tmp_path,
        deps=["foo>=1.0"],
        packages=[
            {"name": "foo", "version": "1.0", "dependencies": {"regex": ">=1.0"}},
            {"name": "regex", "version": "1.0"},
        ],
        requirements=["foo==1.0", "regex==1.1"],
    )

    errors, _ = check_sync(pyproject, lock, requirements)

    assert errors == [
        "VERSION MISMATCH for regex: poetry.lock=1.0, api/requirements.txt=1.1"
    ]


def test_missing_split_version_is_reported(tmp_path: Path) -> None:
    pyproject, lock, requirements = _write_case(
        tmp_path,
        deps=["foo>=1.0"],
        packages=[
            {"name": "foo", "version": "1.0", "dependencies": {"numpy": ">=1.0"}},
            {"name": "numpy", "version": "2.4.6"},
            {"name": "numpy", "version": "2.5.5"},
        ],
        requirements=["foo==1.0", "numpy==2.4.6"],
    )

    errors, _ = check_sync(pyproject, lock, requirements)

    assert errors == ["MISSING IN api/requirements.txt: numpy==2.5.5"]


def test_stale_and_dev_only_pins_are_reported(tmp_path: Path) -> None:
    pyproject, lock, requirements = _write_case(
        tmp_path,
        deps=["foo>=1.0"],
        packages=[
            {"name": "foo", "version": "1.0"},
            {"name": "devtool", "version": "4.0", "groups": ["dev"]},
        ],
        requirements=["foo==1.0", "stale==1.0", "devtool==4.0"],
    )

    errors, _ = check_sync(pyproject, lock, requirements)

    assert errors == [
        "STALE IN api/requirements.txt: devtool==4.0 (lock groups: dev)",
        "STALE IN api/requirements.txt: stale==1.0 (not in poetry.lock)",
    ]


def test_missing_direct_dependency_in_lock_is_reported(tmp_path: Path) -> None:
    pyproject, lock, requirements = _write_case(
        tmp_path,
        deps=["ghost>=1.0"],
        packages=[],
        requirements=[],
    )

    errors, _ = check_sync(pyproject, lock, requirements)

    assert errors == ["MISSING IN poetry.lock: ghost"]
