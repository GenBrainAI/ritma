"""A manifest is small data: its size and nesting depth are bounded before any construction.

Measured before the bounds, on a busy machine with 4 CPUs: nesting 500 crashed `ritma validate` with an uncaught
RecursionError, nesting 3000 (6 KB) took 56 s, and 5000 (10 KB) ran past 60 s. Each case here must
be refused by name, quickly, with exit 1 and no traceback.
"""
import subprocess
import sys
from pathlib import Path

import pytest

from ritma.loader import MAX_BYTES, MAX_DEPTH, load

ROOT = Path(__file__).resolve().parent.parent


def nested(n):
    return "name: probe\nbase: minimal\nprompt: {system: " + "[" * n + "]" * n + "}\n"


def validate(path):
    return subprocess.run([sys.executable, "-m", "ritma", "validate", str(path)], cwd=ROOT,
                          capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize("n", [600, 5000])
def test_deep_nesting_is_refused_by_name_quickly(tmp_path, n):
    path = tmp_path / "deep.yaml"
    path.write_text(nested(n))
    result = validate(path)  # a timeout here is the slow-input defect
    assert result.returncode == 1
    assert "Traceback" not in result.stderr and "RecursionError" not in result.stderr
    assert f"nesting deeper than {MAX_DEPTH} levels" in result.stderr
    assert result.stderr.startswith("prompt.system")


def test_depth_at_the_limit_is_still_data():
    data, errors = load("a: " + "[" * (MAX_DEPTH - 1) + "]" * (MAX_DEPTH - 1) + "\n")
    assert not errors and isinstance(data["a"], list)


def test_oversized_manifest_is_refused_before_parsing(tmp_path):
    path = tmp_path / "big.yaml"
    path.write_text("name: probe\nbase: minimal\nprompt: {system: '" + "x" * MAX_BYTES + "'}\n")
    result = validate(path)
    assert result.returncode == 1
    assert f"over the {MAX_BYTES}-byte limit" in result.stderr


def test_bounds_are_not_tight_for_real_manifests():
    for path in sorted((ROOT / "ritma" / "bases").glob("*.yaml")) + sorted((ROOT / "examples").glob("*.yaml")):
        assert path.stat().st_size * 10 < MAX_BYTES, path.name
        assert not load(path.read_text())[1], path.name
