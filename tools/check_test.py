"""wifigoggles.check(), the window's "are the goggles there" before Start, against the three answers it tells apart.

- ok: a stand-in receiver on 127.0.0.1:5700 that answers the probe's sender with VRXC HELLO, as mdc_inject does;
- silent: nothing on 127.0.0.1:5700 (fpvOS not picked), and an address on the PC's own network that nothing has
  (the goggles switched off).
Needs no goggles.
"""
from __future__ import annotations

import ipaddress
import socket
import sys
import threading
import time

sys.path.insert(0, __file__.rsplit("\\", 2)[0])
from goggles_cast import wifigoggles   # noqa: E402


def receiver(stop: threading.Event) -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", wifigoggles.PORT))
    s.settimeout(0.1)
    peer = None
    last = 0.0
    while not stop.is_set():
        try:
            data, peer = s.recvfrom(2048)
        except (socket.timeout, ConnectionResetError):
            pass
        if peer and time.monotonic() - last > 1.0:   # HELLO once a second to the last sender
            s.sendto(wifigoggles.MAGIC_CTRL + b"\0\0\0\0", peer)
            last = time.monotonic()
    s.close()


def unused_neighbour() -> str | None:
    own = wifigoggles.local_ipv4()
    if not own:
        return None
    net = ipaddress.ip_network(own[0] + "/24", strict=False)
    return str(list(net.hosts())[-2])   # .253: rarely taken


def main() -> int:
    fails = 0
    stop = threading.Event()
    th = threading.Thread(target=receiver, args=(stop,), daemon=True)
    th.start()
    time.sleep(0.2)
    cases = [("receiver on 127.0.0.1", "127.0.0.1", "ok")]
    for name, host, want in cases:
        got = wifigoggles.check(host, "h264")
        print(f"{name:28} {got:12} want {want}")
        fails += got != want
    stop.set()
    th.join(1)
    got = wifigoggles.check("127.0.0.1", "h264")
    print(f"{'nothing on 127.0.0.1:5700':28} {got:12} want silent")
    fails += got != "silent"
    n = unused_neighbour()
    if n:
        got = wifigoggles.check(n, "h264")
        print(f"{'unused ' + n:28} {got:12} want silent")
        fails += got != "silent"
    print("all passed" if not fails else f"FAIL {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
