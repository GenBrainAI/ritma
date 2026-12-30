import sys
from datetime import date

from sched.rules import runs

if __name__ == "__main__":
    rule, first, count = sys.argv[1], date.fromisoformat(sys.argv[2]), int(sys.argv[3])
    for d in runs(rule, first, count):
        print(d.isoformat())
