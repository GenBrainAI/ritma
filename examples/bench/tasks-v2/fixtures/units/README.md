# units

`units.core.convert(value, from_unit, to_unit)` converts between units of one dimension;
`units.parse.parse("3 km")` reads a quantity; `units.fmt.show(value, unit)` prints one.

Add temperature units `C`, `F` and `K` (dimension `temperature`). Temperatures are not proportional:
`convert(0, "C", "F") == 32` and `convert(0, "K", "C") == -273.15`. Every existing unit must keep
converting as before, converting across dimensions must still raise ValueError, and `parse` must
read temperatures such as `-40 F`.
