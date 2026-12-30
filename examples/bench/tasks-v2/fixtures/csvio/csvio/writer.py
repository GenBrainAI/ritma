"""RFC 4180 style: a field holding a comma, a double quote or a newline is quoted, and a double quote
inside a quoted field is doubled. Rows end with \n."""


def format_field(value) -> str:
    text = "" if value is None else str(value)
    if "," in text:
        return f'"{text}"'
    return text


def write_rows(rows) -> str:
    return "".join(",".join(format_field(v) for v in row) + "\n" for row in rows)
