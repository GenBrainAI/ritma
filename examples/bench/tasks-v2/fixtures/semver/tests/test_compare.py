import pytest

from ver.compare import compare, newest

ORDER = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta", "1.0.0-beta.2",
         "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0", "1.2.0", "1.10.0", "2.0.0"]


@pytest.mark.parametrize("i", range(len(ORDER) - 1))
def test_spec_order(i):
    assert compare(ORDER[i], ORDER[i + 1]) == -1
    assert compare(ORDER[i + 1], ORDER[i]) == 1


def test_build_metadata_is_ignored():
    assert compare("1.0.0+build.1", "1.0.0+build.2") == 0
    assert compare("1.0.0-rc.1+x", "1.0.0-rc.1") == 0


def test_newest():
    assert newest(["1.9.0", "1.10.0-rc.1", "1.10.0", "1.2.3"]) == "1.10.0"
    assert newest(["0.9.9", "0.10.0-alpha"]) == "0.10.0-alpha"
