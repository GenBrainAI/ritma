import pytest

from csvio.reader import read_rows
from csvio.writer import write_rows

ROWS = [
    ["id", "name", "note"],
    ["1", "plain", ""],
    ["2", "a,b", "comma"],
    ["3", 'say "hi"', "quote"],
    ["4", "two\nlines", "newline"],
    ["5", '"', "lone quote"],
    ["6", ' padded ', "spaces kept"],
    ["7", 'x,"y"\nz', "everything"],
]


def test_writes_rfc4180():
    assert write_rows([["a,b", 'q"q', "n\nl", "p"]]) == '"a,b","q""q","n\nl",p\n'


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r[0])
def test_each_row_round_trips(row):
    assert read_rows(write_rows([row])) == [row]


def test_the_table_round_trips():
    assert read_rows(write_rows(ROWS)) == ROWS


def test_empty_trailing_field():
    assert read_rows("a,\n") == [["a", ""]]


