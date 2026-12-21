"""The goggles on this PC's Wi-Fi (native/goggles_vrx.h sends the video): finding them on the network, the bitrate to
start at, and the link's state from the capture program's "vrx:" lines.

Over Wi-Fi the goggles do not receive in DJI Virtual Flight, which is a USB mode: they receive with HaloOS's fpvOS
receiver, which "halo_fpvos.sh" starts as "mdc_inject --vrx 5700" once fpvOS is picked in the aircraft list. That
receiver binds 0.0.0.0, so it is already listening on wlan0, and it answers "to <peer>:<port+1> and the sender", so a
PC it was never told about is answered at the address its datagrams came from. Nothing on the goggles is modified.

Finding them: the receiver announces nothing, so there is nothing to listen for. What it does do is answer. So the
search sends one header-only VRX1 datagram to every address of this PC's own /24 and waits for a "VRXC" answer on
port+1: whoever answers is running the receiver. A header with no payload carries no frame to decode, which is why it
is used for the probe."""
from __future__ import annotations

import ipaddress
import socket
import struct
import threading
import time

PORT = 5700            # halo_fpvos.sh: PORT=5700, and mdc_inject answers on PORT + 1
DEFAULT_MBPS = 30.0    # a starting point for 5 GHz; settings.json "wifi_mbps" overrides it
MAGIC_VIDEO = b"VRX1"
MAGIC_CTRL = b"VRXC"
HDR = 24


CODEC_IDS = {"h264": 1, "h265": 2}   # the header's codec byte, as goggles_vrx.h writes it


def _probe(codec: str = "h265") -> bytes:
    """A VRX1 header with no payload: first and last fragment of frame 0, nothing to decode. The codec byte still
    counts: mdc_inject records it (fpvos_codec) and halo_fpvos.sh rebuilds the decoder when it changes, so the probe
    carries the codec the stream will use, not a fixed one."""
    return struct.pack("<4sHBBIIQ", MAGIC_VIDEO, HDR, CODEC_IDS[codec], 2 | 4, 0, 0, 0)


def local_ipv4() -> list[str]:
    """This PC's own IPv4 addresses on networks the goggles could be on: private ranges only.

    A PC has more addresses than it looks: a VPN (100.64/10), virtual-machine and WSL adapters (172.x, 192.168.x), an
    unconfigured interface (169.254). Scanning all of them would be a thousand datagrams to networks the goggles are
    certainly not on, so link-local and non-private addresses are dropped. Both ways of sharing a network are kept:
    the one the default route goes out of (home router) and every other private interface (a hotspot this PC runs,
    whose address is not the default route)."""
    found = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("203.0.113.1", 9))   # TEST-NET-3: picks the default route, sends nothing
        found.append(s.getsockname()[0])
    except OSError:
        pass
    finally:
        s.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    keep = []
    for a in dict.fromkeys(found):
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.is_private and not ip.is_link_local and not ip.is_loopback:
            keep.append(a)
    return keep


def discover(codec: str = "h265", port: int = PORT, timeout: float = 2.0) -> list[str]:
    """Addresses on this PC's networks that answer the fpvOS receiver's control protocol. codec: "h264" or "h265",
    the one the stream will be sent in (see _probe)."""
    answered: list[str] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", port + 1))
    except OSError:
        return answered   # the port is taken, most likely by a stream of ours already running
    sock.settimeout(0.2)
    probe = _probe(codec)
    done = threading.Event()

    def listen() -> None:
        while not done.is_set():
            try:
                data, addr = sock.recvfrom(64)
            except socket.timeout:
                continue
            except ConnectionResetError:
                # Windows hands a UDP socket the ICMP port-unreachable of an earlier sendto as an error on the next
                # call on it, and probing a whole /24 reaches every live host that has nothing on 5700. In practice
                # the sweep's own sendto calls take those reports (they ignore OSError) and the listener never sees
                # one - measured on a network with 28 live hosts. Read past them all the same: ConnectionResetError
                # is an OSError, so one arriving here would end the search silently, and there is no
                # socket.SIO_UDP_CONNRESET in Python to switch the reports off with.
                continue
            except OSError:
                return
            if data[:4] == MAGIC_CTRL and addr[0] not in answered:
                answered.append(addr[0])

    th = threading.Thread(target=listen, daemon=True)
    th.start()
    mine = set(local_ipv4())
    for own in mine:
        try:
            net = ipaddress.ip_network(own + "/24", strict=False)
        except ValueError:
            continue
        for host in net.hosts():
            a = str(host)
            if a in mine:
                continue
            try:
                sock.sendto(probe, (a, port))
            except OSError:
                pass
    done.wait(timeout)   # the answers come in while we wait, one HELLO a second from each receiver
    done.set()
    try:
        sock.close()
    except OSError:
        pass
    th.join(0.5)
    # Answers come in any order, and the same goggles can answer twice: over Wi-Fi and over the USB cable, whose DJI
    # mode (HaloOS "ADB off", stock firmware) is also a network (RNDIS: PC 192.168.60.1, goggles 192.168.60.2; seen
    # 2026-12-21). The address on the network of the PC's default route (the Wi-Fi) goes first.
    main = local_ipv4()[:1]
    def on_main(a: str) -> bool:
        try:
            return bool(main) and ipaddress.ip_address(a) in ipaddress.ip_network(main[0] + "/24", strict=False)
        except ValueError:
            return False
    return sorted(answered, key=lambda a: not on_main(a))


def check(host: str, codec: str = "h265", port: int = PORT, timeout: float = 1.5) -> str:
    """Whether the fpvOS receiver at host is there, before a stream is started: the same header-only probe as
    discover(), to one address. mdc_inject answers with HELLO once a second to whoever sent last, so an answer comes
    within about a second. Returns
      "ok"     - a VRXC answer: fpvOS is picked and its receiver runs;
      "silent" - no answer: the goggles are off, Wi-Fi is off on them, they are on another network, or fpvOS is not
                 picked. These cannot be told apart from here: the "port unreachable" an address with no receiver
                 sends back is not reported to the socket on Windows (tried 2026-12-21, even on 127.0.0.1);
      "busy"   - port+1 is taken on this PC (a stream or a search of ours): no check made.
    Side effect on the goggles, as with Find: the receiver records the probe's codec and its decoder is built for it."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("", port + 1))
    except OSError:
        return "busy"
    try:
        sock.settimeout(0.25)
        end = time.monotonic() + timeout
        sock.sendto(_probe(codec), (host, port))
        while time.monotonic() < end:
            try:
                data, addr = sock.recvfrom(64)
            except (socket.timeout, ConnectionResetError):
                continue
            if data[:4] == MAGIC_CTRL and addr[0] == host:
                return "ok"
    except OSError:
        pass
    finally:
        sock.close()
    return "silent"


def max_bitrate(_fps: int = 60) -> float:
    """Wi-Fi has no equivalent of the USB route's 24/32 Mbit/s ceiling: the limit is the air and the decoder."""
    return DEFAULT_MBPS


class LinkState:
    """sending -> answered, from the capture program's "vrx:" lines (goggles_vrx.h).

    There is no handshake to watch here as there is on USB: the PC sends first and the goggles answer once they have
    an address to answer to, so "sending" means the socket is open and the frames are going out, nothing more."""

    def __init__(self) -> None:
        self.state = "sending"
        self.device = ""

    def on_line(self, line: str) -> None:
        if not line.startswith("vrx:"):
            return
        if "the goggles answered" in line:
            self.state = "ready"
        elif "is not an address" in line or "no socket" in line or "winsock did not start" in line:
            self.state = "no_socket"
        elif "sending to" in line:
            self.state = "sending"
