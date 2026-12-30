from stats import median


def test_odd():
    assert median([3, 1, 2]) == 2


def test_even_averages_the_middle_pair():
    assert median([4, 1, 3, 2]) == 2.5


def test_does_not_change_input():
    values = [2, 1]
    median(values)
    assert values == [2, 1]
