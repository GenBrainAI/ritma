"""N1: the fixture readers read at most the limit plus one byte, never a whole file.

fixtures.manifest and read_json used read_text(), so an oversize file was read into memory in full
before load() refused it by size. Measured with tracemalloc against a 32 MB file.
"""
import tracemalloc

import pytest

from ritma import fixtures
from ritma.loader import MAX_BYTES


@pytest.mark.parametrize("reader", [fixtures.manifest, fixtures.read_json])
def test_oversize_file_is_refused_without_reading_it_all(tmp_path, reader):
    path = tmp_path / "huge"
    path.write_bytes(b"a" * (32 * 1024 * 1024))
    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="byte limit"):
            reader(str(path))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * MAX_BYTES, f"read {peak} bytes for a refused file"
