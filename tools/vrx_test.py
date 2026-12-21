"""The Wi-Fi route end to end on this PC alone, standing in for the goggles: this script is the fpvOS receiver.

It binds the video port, starts the capture program pointed at 127.0.0.1, and checks what HaloOS's receiver would
check - the VRX1 header of every datagram, the fragment flags, the frame numbers, that a reassembled frame is Annex B,
and that a frame marked as a key frame carries its parameter sets (SPS/PPS, or VPS/SPS/PPS in H.265). It then answers
the way the receiver does, with HELLO and a key-frame request, and checks that a new key frame follows.

No goggles and no network are involved, so this says nothing about how the picture looks on them: it says the bytes
on the wire are the ones mdc_inject expects.

    python tools/vrx_test.py             # H.264, then H.265
    python tools/vrx_test.py h265        # one codec only
"""
import os
import socket
import struct
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")
from goggles_cast.capture import exe_path  # noqa: E402

PORT = 5700
HDR = 24
F_KEY, F_FIRST, F_LAST = 1, 2, 4
SECONDS = 6.0          # long enough for a key frame every GOP (one a second) and for the requested one
IDR_AT = 3.0           # when to ask for a key frame
FAILS: list[str] = []


def fail(msg: str) -> None:
    FAILS.append(msg)
    print("  FAIL " + msg)


class Receiver:
    """What mdc_inject --vrx does with the datagrams, as far as the framing goes."""

    def __init__(self, codec: int) -> None:
        self.codec = codec
        self.frames: list[tuple[int, bool, bytes, float]] = []   # frame_no, key, bytes, when
        self.datagrams = 0
        self.bytes = 0
        self.parts: dict[int, list[bytes]] = {}
        self.open_no: int | None = None
        self.last_no = -1

    def datagram(self, d: bytes) -> None:
        self.datagrams += 1
        self.bytes += len(d)
        if len(d) < HDR:
            return fail(f"datagram of {len(d)} bytes, shorter than the header")
        magic, hdr_len, codec, flags, no, plen, ts = struct.unpack("<4sHBBIIQ", d[:HDR])
        if magic != b"VRX1":
            return fail(f"magic {magic!r}, not VRX1")
        if hdr_len != HDR:
            return fail(f"header says {hdr_len} bytes, not {HDR}")
        if codec != self.codec:
            return fail(f"codec byte {codec}, asked for {self.codec}")
        if plen != len(d) - HDR:
            return fail(f"payload_len {plen}, datagram carries {len(d) - HDR}")
        if ts == 0:
            fail("timestamp 0: the receiver uses it for jitter")
        if flags & F_FIRST:
            if self.open_no is not None and self.open_no != no:
                fail(f"frame {self.open_no} never ended before frame {no} began")
            self.parts[no] = []
            self.open_no = no
        if no not in self.parts:
            return fail(f"fragment of frame {no} with no first fragment")
        self.parts[no].append(d[HDR:])
        if flags & F_LAST:
            au = b"".join(self.parts.pop(no))
            self.open_no = None
            if no != self.last_no + 1 and self.last_no >= 0:
                fail(f"frame {no} follows frame {self.last_no}")
            self.last_no = no
            self.frames.append((no, bool(flags & F_KEY), au, time.time()))


def nal_types(au: bytes, hevc: bool) -> list[int]:
    """The NAL types in an Annex B access unit, in order."""
    out, i, n = [], 0, len(au)
    while i + 3 < n:
        if au[i] == 0 and au[i + 1] == 0 and au[i + 2] == 1:
            b = au[i + 3]
            out.append((b >> 1) & 0x3F if hevc else b & 0x1F)
            i += 4
        else:
            i += 1
    return out


def run(codec_name: str) -> None:
    print(f"\n== {codec_name} to 127.0.0.1:{PORT} ==")
    exe = exe_path()
    if not exe:
        return fail("native/dist/gcast_capture.exe is missing: build it with native/build.sh")
    hevc = codec_name == "h265"
    rx = Receiver(2 if hevc else 1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    # Windows hands a UDP socket the ICMP port-unreachable of an earlier sendto as an error on the NEXT call, on this
    # socket, with WSAECONNRESET - which here means "the sender had not bound PORT + 1 yet when we said HELLO", not
    # that anything is wrong with receiving. SIO_UDP_CONNRESET turns that off; goggles_vrx.h ignores the same error
    # on its side for the same reason.
    try:
        sock.ioctl(socket.SIO_UDP_CONNRESET, False)
    except (OSError, AttributeError):
        pass
    sock.bind(("127.0.0.1", PORT))
    sock.settimeout(0.2)

    fps = 60
    proc = subprocess.Popen(
        [exe, "--width", "1920", "--height", "1080", "--fps", str(fps), "--bitrate", "30", "--vbv-frames", "1",
         "--gop", str(fps), "--cursor", "1", "--quality", "speed", "--encoder", "auto",
         "--transport", "udp", "--host", "127.0.0.1", "--port", str(PORT), "--codec", codec_name],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, bufsize=0,
        cwd=os.path.dirname(exe))
    lines: list[str] = []

    def read_err() -> None:
        for raw in iter(proc.stderr.readline, b""):
            line = raw.decode(errors="replace").strip()
            if line:
                lines.append(line)
                if line.startswith(("vrx:", "encoder ", "error ", "refresh:", "vrxstat ")):
                    print("  | " + line)
    threading.Thread(target=read_err, daemon=True).start()

    # HELLO once a second and one key-frame request part-way, both from the video port: the sender's own socket is
    # bound to PORT + 1, so this is where its answers have to come from to reach it.
    hello = struct.pack("<4sI", b"VRXC", 0)
    idr = struct.pack("<4sI", b"VRXC", 1)
    t0 = time.time()
    asked_at = None
    next_hello = t0
    while time.time() - t0 < SECONDS:
        now = time.time()
        try:
            if now >= next_hello:
                sock.sendto(hello, ("127.0.0.1", PORT + 1))
                next_hello = now + 1.0
            if asked_at is None and now - t0 >= IDR_AT:
                sock.sendto(idr, ("127.0.0.1", PORT + 1))
                asked_at = now
                print(f"  asked for a key frame at {IDR_AT:.0f} s")
        except ConnectionResetError:
            pass   # the sender has not bound PORT + 1 yet; the next HELLO gets there
        try:
            rx.datagram(sock.recv(65536))
        except (socket.timeout, ConnectionResetError):
            pass
        if proc.poll() is not None:
            fail(f"the capture program stopped (code {proc.returncode}): " + " | ".join(lines[-3:]))
            break

    try:
        proc.stdin.close()
        proc.wait(3)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
    sock.close()

    # ---- what came through ----
    if not rx.frames:
        return fail("no complete frame arrived")
    keys = [f for f in rx.frames if f[1]]
    secs = max(0.001, rx.frames[-1][3] - rx.frames[0][3])
    print(f"  {len(rx.frames)} frames, {rx.datagrams} datagrams, {rx.bytes * 8 / secs / 1e6:.1f} Mbit/s, "
          f"{len(rx.frames) / secs:.1f} fps, biggest frame {max(len(f[2]) for f in rx.frames) / 1024:.1f} KB, "
          f"{len(keys)} key frames")
    for no, key, au, _ in rx.frames[:3] + keys[:1]:
        if not au.startswith(b"\x00\x00\x00\x01") and not au.startswith(b"\x00\x00\x01"):
            fail(f"frame {no} does not start with an Annex B start code: {au[:6].hex(' ')}")
            break
    if not keys:
        fail("no key frame in the whole run (one a GOP was asked for)")
    else:
        want = {32, 33, 34} if hevc else {7, 8}
        for no, _, au, _ in keys[:2]:
            have = set(nal_types(au, hevc))
            if not want <= have:
                fail(f"key frame {no} carries NAL types {sorted(have)}, without all of {sorted(want)}: "
                     f"a decoder joining here could not start")
    if asked_at is not None:
        after = [f for f in keys if f[3] > asked_at]
        if not after:
            fail("no key frame after the request: the goggles' IDR request does nothing")
        else:
            print(f"  key frame {(after[0][3] - asked_at) * 1000:.0f} ms after the request")
    if not any("the goggles answered" in ln for ln in lines):
        fail("the sender never reported an answer: it is not reading the control port")


def main() -> None:
    which = sys.argv[1:] or ["h264", "h265"]
    for codec in which:
        if codec not in ("h264", "h265"):
            print(f"unknown codec {codec}")
            return
        run(codec)
    print()
    if FAILS:
        print(f"{len(FAILS)} failed:")
        for f in FAILS:
            print("  - " + f)
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    main()
