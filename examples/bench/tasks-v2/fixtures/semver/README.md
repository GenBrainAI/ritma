# ver

`ver.compare.compare(a, b)` returns -1, 0 or 1 by SemVer 2.0.0 precedence, and `ver.compare.newest`
picks the highest version. Today both compare strings. Make them follow the spec:

- major, minor and patch compare numerically;
- a version with a pre-release (`1.0.0-rc.1`) is lower than the same version without one;
- pre-release identifiers compare left to right: numeric ones numerically, alphanumeric ones in
  ASCII order, a numeric one is lower than an alphanumeric one, and a shorter list is lower when
  all of its identifiers are equal to the longer one's;
- build metadata (`+build.5`) is ignored for precedence.
