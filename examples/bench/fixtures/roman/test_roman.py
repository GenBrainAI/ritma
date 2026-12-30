import pytest

from roman import to_roman


@pytest.mark.parametrize("n,expected", [(1, "I"), (4, "IV"), (9, "IX"), (14, "XIV"), (40, "XL"),
                                        (90, "XC"), (400, "CD"), (1994, "MCMXCIV"), (3999, "MMMCMXCIX")])
def test_to_roman(n, expected):
    assert to_roman(n) == expected
