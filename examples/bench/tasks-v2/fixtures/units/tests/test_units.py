import pytest

from units.core import convert
from units.fmt import show
from units.parse import parse


def test_existing_units():
    assert convert(3, "km", "m") == 3000
    assert convert(90, "min", "h") == 1.5
    assert show(2500, "g", to="kg") == "2.50 kg"


def test_cross_dimension_raises():
    with pytest.raises(ValueError):
        convert(1, "kg", "m")
    with pytest.raises(ValueError):
        convert(1, "C", "m")


@pytest.mark.parametrize("value,a,b,want", [
    (0, "C", "F", 32), (100, "C", "F", 212), (-40, "F", "C", -40), (0, "K", "C", -273.15),
    (32, "F", "K", 273.15), (25, "C", "C", 25),
])
def test_temperature(value, a, b, want):
    assert convert(value, a, b) == pytest.approx(want)


def test_parse_temperatures():
    assert parse("-40 F") == (-40.0, "F")
    assert parse("21.5C") == (21.5, "C")
    assert parse("3 km") == (3.0, "km")


def test_show_temperature():
    assert show(100, "C", to="F") == "212.00 F"
