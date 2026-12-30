from units.core import convert


def show(value, unit, to=None, places=2):
    if to is not None:
        value, unit = convert(value, unit, to), to
    return f"{value:.{places}f} {unit}"
