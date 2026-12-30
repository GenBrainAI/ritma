import sys

from csvio.reader import read_rows

if __name__ == "__main__":
    for row in read_rows(sys.stdin.read()):
        print(" | ".join(row))
