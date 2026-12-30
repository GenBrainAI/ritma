def typed(rows, types):
    return [[t(v) for t, v in zip(types, row)] for row in rows]
