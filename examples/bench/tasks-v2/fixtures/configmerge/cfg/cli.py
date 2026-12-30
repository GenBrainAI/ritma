import json
import sys

from cfg.loader import load
from cfg.memo import memo


@memo
def render(text):
    return json.dumps(load(json.loads(text)), indent=2)


if __name__ == "__main__":
    print(render(sys.argv[1] if len(sys.argv) > 1 else "{}"))
