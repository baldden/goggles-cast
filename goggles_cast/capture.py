"""The capture program (native/gcast_capture.cpp): Desktop Duplication, the cursor and BGRA -> NV12 on the GPU,
straight into the hardware encoder, the frames to the goggles over USB or over Wi-Fi. This starts it and reads its
status lines: "stat ..." once a second, "usb: ..." or "vrx: ..." from the link to the goggles."""
from __future__ import annotations

import os
import subprocess
import threading
import time

from . import app_dir
from .i18n import t

CREATE_NO_WINDOW = 0x08000000
BLOCKED = (4551, 1260)   # ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION (Smart App Control), blocked by group policy


def exe_path() -> str | None:
    # from source: native\dist (the build, with its DLLs); installed: native\ next to GogglesCast.exe
    for cand in (os.path.join(app_dir(), "native", "dist", "gcast_capture.exe"),
                 os.path.join(app_dir(), "native", "gcast_capture.exe")):
        if os.path.isfile(cand):
            return cand
    return None


class Capture:
    def __init__(self, fps: int, mbps: float, on_line=None, log=print, transport: str = "usb", host: str = "",
                 port: int = 5700, codec: str = "h264"):
        self.fps, self.mbps = fps, mbps
        self.transport, self.host, self.port, self.codec = transport, host, port, codec
        self.on_line = on_line or (lambda line: None)
        self.log = log
        self.proc: subprocess.Popen | None = None
        self.stat: dict[str, str] = {}   # the last "stat" line: fps, mbps, presents, sent, oversize, max_frame...
        self.stat_at = 0.0               # when it came
        self.tail: list[str] = []
        self.encoder = ""

    def start(self, wait: float = 1.5) -> None:
        exe = exe_path()
        if not exe:
            raise RuntimeError("the capture program is missing (native\\gcast_capture.exe)")
        # a VBV of one frame (every frame at most bitrate / fps: what keeps frames within what the goggles take),
        # the cursor in the picture, the picture refreshed whole once a second (the program adds intra refresh and
        # SPS/PPS)
        args = [exe, "--width", "1920", "--height", "1080", "--fps", str(self.fps), "--bitrate", f"{self.mbps:g}",
                "--vbv-frames", "1", "--gop", str(self.fps), "--cursor", "1", "--quality", self._amf_quality(),
                "--encoder", "auto", "--transport", self.transport, "--codec", self.codec]
        if self.transport == "udp":
            args += ["--host", self.host, "--port", str(self.port)]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.PIPE, bufsize=0, cwd=os.path.dirname(exe),
                                         creationflags=CREATE_NO_WINDOW)
        except OSError as e:
            if getattr(e, "winerror", None) in BLOCKED:   # report 12
                self.log(f"capture: blocked by Windows ({e})")
                raise RuntimeError(t(
                    "Windows не дал запустить программу захвата gcast_capture.exe: её заблокировало интеллектуальное "
                    "управление приложениями (у программы нет цифровой подписи) или политика этого ПК.",
                    "Windows did not let the capture program gcast_capture.exe start: Smart App Control (the program "
                    "is not signed) or a policy of this PC blocked it.")) from e
            raise
        threading.Thread(target=self._read_err, daemon=True).start()
        time.sleep(wait)
        if not self.alive():
            raise RuntimeError("the capture did not start: " + " | ".join(self.tail[-3:]))

    def _amf_quality(self) -> str:
        """AMD's quality preset, the one that costs no latency worth having for what it gives. Measured on this PC
        (AMF, a moving desktop, 2026-12-21; latency = capture to encoded frame in this program, quality = XPSNR of
        the same clip at 12 Mbit/s): H.265 quality 10.0 ms / 44.6 dB against speed 9.1 ms / 43.5 dB; H.264 High
        balanced 9.7 ms / 44.8 dB against speed 9.3 ms / 44.6 dB, while H.264 quality costs 13.5-14 ms. Over USB the
        stream is DJI's constrained baseline, where balanced gave 0.2 dB for 0.5 ms: speed. Other encoders ignore it."""
        if self.transport != "udp":
            return "speed"
        return "quality" if self.codec == "h265" else "balanced"

    def _read_err(self) -> None:
        for raw in iter(self.proc.stderr.readline, b""):
            line = raw.decode(errors="replace").strip()
            if line.startswith("stat "):
                self.stat = dict(kv.partition("=")[::2] for kv in line[5:].split())
                self.stat_at = time.time()
            elif line:
                if line.startswith("encoder ") and " did not open" not in line:   # "encoder hevc_nvenc 1920x1080@60..."
                    self.encoder = line.split()[1]
                self.tail = (self.tail + [line])[-20:]
                self.log("capture: " + line)
                self.on_line(line)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def set_bitrate(self, mbps: float) -> bool:
        """Another bitrate from the next frame on; the program and its link to the goggles go on."""
        try:
            self.proc.stdin.write(f"B{mbps:g}\n".encode())
            self.proc.stdin.flush()
        except (AttributeError, OSError, ValueError):
            return False
        self.mbps = mbps
        return True

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()   # the program exits when its input is closed
                self.proc.wait(2)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
