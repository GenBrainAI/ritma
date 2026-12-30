def median(values):
    """The median of a nonempty list of numbers."""
    ordered = sorted(values)
    return ordered[len(ordered) // 2]
