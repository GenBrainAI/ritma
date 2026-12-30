from units.table import UNITS


def dimension(unit):
    return UNITS[unit][0]


def convert(value, from_unit, to_unit):
    (dim_a, size_a), (dim_b, size_b) = UNITS[from_unit], UNITS[to_unit]
    if dim_a != dim_b:
        raise ValueError(f"cannot convert {dim_a} to {dim_b}")
    return value * size_a / size_b
