"""Does the Find button's search report an answer on this PC's real network?

wifigoggles.discover() probes every address of the PC's own /24 and waits for a "VRXC" answer. This runs that search
for real - the whole sweep, on the real interfaces, with every live neighbour refusing the probe - and answers it
from 127.0.0.1, which the search listens on as well (it binds every interface). Pass = the answer came back in the
result, so the sweep ran, the listener stayed alive through the neighbours' refusals, and an answer reaching the
control port is reported. Needs no goggles.

What it does not do is prove the refusals are harmless: measured on a network with 28 live hosts, Windows gave their
ICMP port-unreachable reports to the sweep's own sendto calls, which ignore OSError, so the listener never saw one
either way. It is a smoke test of the search, not a regression test for that hazard.

Goggles that answer nothing while this passes are not a search problem: either they are not on this subnet, or
mdc_inject is not running on them (halo_fpvos.sh status), or the access point keeps its clients apart.
"""
from __future__ import annotations

import socket
import sys
import threading
import time

sys.path.insert(0, __file__.rsplit("\\", 2)[0])
from goggles_cast import wifigoggles   # noqa: E402


def answer_from_loopback(delay: float) -> None:
    """Say VRXC to the search's control port, as the goggles' receiver would."""
    time.sleep(delay)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _ in range(3):      # the real receiver repeats its HELLO once a second
            s.sendto(wifigoggles.MAGIC_CTRL + b"\0\0\0\0", ("127.0.0.1", wifigoggles.PORT + 1))
            time.sleep(0.3)
    finally:
        s.close()


def main() -> int:
    print("own addresses:", wifigoggles.local_ipv4())
    th = threading.Thread(target=answer_from_loopback, args=(1.0,), daemon=True)
    th.start()
    t0 = time.time()
    found = wifigoggles.discover(timeout=3.0)
    print("discover() took %.1f s and returned %s" % (time.time() - t0, found))
    if "127.0.0.1" not in found:
        print("FAIL the answer was not reported: the listener died, most likely on a neighbour's refusal")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
