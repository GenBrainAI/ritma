"""The README's `ritma validate|build|resolve <file>` commands name files the repo ships."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMMAND = re.compile(r"\britma (validate|build|resolve) ([^\s`]+)")


def manifest_files(text: str) -> list[tuple[str, str]]:
    """Each (command, file) a text shows; options and placeholders (`<file>`, `...`) are not files."""
    return [(m[1], m[2]) for m in COMMAND.finditer(text) if not m[2].startswith(("-", "<", "."))]


def test_readme_commands_name_shipped_files():
    found = manifest_files((ROOT / "README.md").read_text(encoding="utf-8"))
    assert {command for command, _ in found} == {"validate", "build", "resolve"}
    missing = [f"ritma {command} {name}" for command, name in found if not (ROOT / name).is_file()]
    assert missing == []


def test_a_file_the_repo_does_not_ship_is_found():
    # Control: the scan sees the README's old example, and skips placeholders and options.
    text = "`ritma build harness.yaml --base codex`, `ritma validate <file>`, `ritma build --base x`, `ritma build ... -o y`"
    assert manifest_files(text) == [("build", "harness.yaml")]
    assert not (ROOT / "harness.yaml").exists()


def test_readme_version_line_is_the_pyproject_version():
    import tomllib

    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    shown = re.findall(r"ritma --version\s+# prints: (.+)", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert shown == [f"ritma {version}"]
