# unit -> (dimension, size in the dimension's base unit, offset added after scaling to the base unit)
UNITS = {
    "mm": ("length", 0.001, 0.0), "cm": ("length", 0.01, 0.0), "m": ("length", 1.0, 0.0),
    "km": ("length", 1000.0, 0.0),
    "g": ("mass", 1.0, 0.0), "kg": ("mass", 1000.0, 0.0),
    "s": ("time", 1.0, 0.0), "min": ("time", 60.0, 0.0), "h": ("time", 3600.0, 0.0),
    # temperature base unit: kelvin
    "K": ("temperature", 1.0, 0.0), "C": ("temperature", 1.0, 273.15),
    "F": ("temperature", 5 / 9, 273.15 - 32 * 5 / 9),
}
