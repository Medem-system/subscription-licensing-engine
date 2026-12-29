"""Subprocess-only observation harness for the unchanged worker CLI."""

import runpy
import sys
from collections import Counter

from backend.core import Stores
from backend.payments import deliver_one, dispatch_one

# Stop before opening the indicated connection. The preceding context manager
# has already committed. No production function, connection or clock is replaced.
BOUNDARIES = {
    (dispatch_one.__code__, "provider", 1): "lease_committed",
    (dispatch_one.__code__, "app", 2): "capture_committed",
    (deliver_one.__code__, "provider", 2): "inbox_committed",
}


def main():
    run, *requested = sys.argv[1:]
    calls = Counter()

    def observe(frame, event, arg):
        if event == "call" and frame.f_code is Stores.connect.__code__:
            key = (frame.f_back.f_code, frame.f_locals["store"])
            calls[key] += 1
            name = BOUNDARIES.get((*key, calls[key]))
            if requested and name == requested[0]:
                requested.pop(0)
                print(name, flush=True)
                if sys.stdin.readline() != "continue\n":
                    raise RuntimeError("Parent closed the observation channel")

    sys.argv = ["backend.worker", run]
    sys.settrace(observe)
    try:
        runpy.run_module("backend.worker", run_name="__main__")
    finally:
        sys.settrace(None)
    if requested:
        raise RuntimeError(f"Unreached checkpoint: {requested}")


if __name__ == "__main__":
    main()
