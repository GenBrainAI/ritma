"""Review points on temp dirs that are left and on the walk through a tree.

1. A temp dir bench cannot remove is named with the last error, not always blamed on a writer (EACCES is not one).
2. A left dir is recorded in the task row as ``temp_left``, not only on stderr.
3. A recorded dir says it is unscrubbed (``scrubbed: false``): the run's scrub covers ``out/`` only.
4. A walk moves to a sibling by the checked ".." and one name down, so its opens grow with the folder count,
   not with depth times breadth (a 1,200-level chain with a side folder per level took ~107 s).
Known negative: the version before fails 1-4.
"""
import os
import tempfile

import pytest

from ritma import bench
from test_bench import fake, manifest, tasks  # noqa: F401  (fake is a fixture)


def _refuse_removal(monkeypatch, prefix):
    """_remove_tree of a dir named ``prefix``* fails with EACCES every time (no writer involved)."""
    real = bench._remove_tree

    def remove(top):
        if os.path.basename(str(top)).startswith(prefix):
            raise PermissionError(13, "Permission denied")
        return real(top)

    monkeypatch.setattr(bench, "_remove_tree", remove)
    monkeypatch.setattr(bench, "DISCARD_SECONDS", 0.05)


def test_a_dir_left_on_eacces_is_named_with_that_error_not_a_writer(tmp_path, monkeypatch, capsys):
    top = tmp_path / "ritma-bench-x"
    (top / "in").mkdir(parents=True)
    _refuse_removal(monkeypatch, "ritma-bench-")
    bench._discard(top)
    err = capsys.readouterr().err
    assert str(top) in err
    assert "EACCES" in err, "the last error is not named"
    assert "still writes" not in err, "an EACCES is blamed on a writer"


def test_control_a_removable_dir_prints_nothing(tmp_path, capsys):
    top = tmp_path / "ritma-bench-y"
    (top / "in").mkdir(parents=True)
    bench._discard(top)
    assert not top.exists()
    assert capsys.readouterr().err == ""


@pytest.fixture
def tmp_root(tmp_path, monkeypatch):
    root = tmp_path / "T"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def test_a_left_run_tree_is_recorded_in_the_row_as_unscrubbed(tmp_path, tmp_root, fake, monkeypatch):
    claude, _argv = fake
    _refuse_removal(monkeypatch, "ritma-bench-")
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "ran"
    left = row.get("temp_left")
    assert left, "the left dir is not recorded in the row"
    assert [os.path.basename(e["path"]).startswith("ritma-bench-") for e in left] == [True]
    assert left[0]["scrubbed"] is False
    assert left[0]["error"] == "EACCES"
    assert os.path.isdir(left[0]["path"])


def test_control_a_clean_run_records_no_temp_left(tmp_path, tmp_root, fake):
    claude, _argv = fake
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    assert "temp_left" not in result["results"][0]["tasks"][0]


def _chain_with_sides(top, depth):
    """c/c/c/... ``depth`` levels, with an empty side folder s at every level (sorted: c before s)."""
    here = top
    for _ in range(depth):
        (here / "s").mkdir(parents=True)
        here = here / "c"
    here.mkdir(parents=True)


def _counting_opens(monkeypatch):
    real, count = os.open, [0]

    def counted(*a, **k):
        count[0] += 1
        return real(*a, **k)

    monkeypatch.setattr(os, "open", counted)
    return count


@pytest.mark.parametrize("depth", [100, 400])
def test_n1_a_sibling_move_costs_constant_opens_not_its_depth(tmp_path, monkeypatch, depth):
    top = tmp_path / "tree"
    _chain_with_sides(top, depth)
    folders = 2 * depth + 1
    count = _counting_opens(monkeypatch)
    bench._remove_tree(top)
    monkeypatch.undo()
    assert os.listdir(top) == []
    assert count[0] <= 8 * folders, f"{count[0]} opens for {folders} folders: the walk reopens from the top"
