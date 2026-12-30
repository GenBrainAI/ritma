"""read_rows(text): the rows write_rows wrote, every field a str."""


def read_rows(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        rows.append([field.strip('"') for field in line.split(",")])
    return rows
