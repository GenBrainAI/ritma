from ver.parse import parse


def bump(text, part):
    v = parse(text)
    major, minor, patch = int(v.major), int(v.minor), int(v.patch)
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"
