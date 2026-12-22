# Goggles Cast

Streams a Windows PC's screen to DJI Goggles 2 / DJI Integra, over a single USB cable or over Wi-Fi.

For the stream the main monitor switches to 1920x1080 at the goggles' refresh rate (60 or 100 Hz). The GPU captures and encodes it as H.264, and the goggles show it the way they show DJI Virtual Flight. At Stop the monitor returns to its own mode.

## Requirements

- **PC:** Windows 10 or 11, 64-bit, with a GPU that has a hardware H.264 encoder: NVIDIA (NVENC), AMD (AMF) or Intel (Quick Sync).
- **Monitor:** a 1920x1080 mode at 60 Hz, and at 100 Hz for 100 Hz streaming. If the monitor has no 100 Hz mode at 1920x1080, the 100 Hz button is greyed out.
- **Goggles:** DJI Goggles 2 or DJI Integra.
- **Cable:** USB-A to USB-C, with the USB-A end in the PC. A USB-C to USB-C cable does not work: in Virtual Flight the goggles take the USB host role over it, and the PC cannot see them.
- **DJI USB driver:** installed with [DJI Assistant 2 (Consumer Drones Series)](https://www.dji.com/downloads/softwares/dji-assistant-2-consumer-drones-series). Assistant itself does not need to run while streaming.

## Install and run

1. Download `GogglesCast-Setup-<version>.exe` from Releases and run it. Everything the program needs is in it: no Python or anything else to install (only DJI's driver, above). No administrator rights are needed; it installs into the user profile.
2. Turn the goggles on and connect them to the PC with the USB-A to USB-C cable.
3. On the goggles open **More > DJI Virtual Flight**.
4. Start Goggles Cast. The window shows "Goggles connected".

   **Goggles running HaloOS** start in HaloOS's own USB mode, in which the PC sees them as a USB camera and cannot
   reach them; the window then says "The goggles are in USB camera mode". Switch it on the goggles: **Settings ›
   HaloOS › USB mode › ADB off (until a restart)** (DJI's own USB mode). The switch lasts until the goggles restart.
5. Pick the refresh rate (60 / 100 Hz), then press **Start**. To stop, press **Stop** or **Ctrl+Alt+End** from any program.

The bitrate is set by itself to the most the goggles take over USB: 24 Mbit/s at 60 Hz, 32 Mbit/s at 100 Hz. A log is written to `stats\journal.txt` next to the program. If something does not work, press **Report a problem** in the window, write a line about what you see and press Send: the log goes to the developer (without your Windows user name), no account needed.

When the report is answered, "Your report was answered" appears in the window: click it to read the answer. Under it press **Works** or **Does not work**: that goes to the same report.

**Updates.** When a newer version is out, the window says so. Click **Update**: it downloads the installer from this repository's Releases, checks its SHA-256, installs over the old version and starts again, with your settings kept. Nothing is downloaded before that click. (Versions before 1.2.0 have no such button: install 1.2.0 by hand once.)

**Laptops with two graphics cards:** from 1.2.0 the program asks Windows for the screen on the card it is wired to. Not tested on such a laptop yet: if Start fails there, please report it.

## Over Wi-Fi

**Needs HaloOS on the goggles.** Over Wi-Fi the goggles do not receive in DJI Virtual Flight: that is a USB-only mode
of DJI's own. What receives over the network is HaloOS's fpvOS receiver, so this route works only on goggles running
HaloOS. Nothing on them has to be changed or installed for it: the receiver already listens on every interface, and it
answers a sender it was never told about.

1. On the goggles, once: **Settings › HaloOS › Network › WiFi networks**, pick the PC's network and type its password.
2. **Settings › HaloOS › Network › WiFi**: on.
3. Pick **fpvOS** in the aircraft list. That is what starts the receiver.
4. In Goggles Cast pick **Wi-Fi** under "Route", then press **Find** (or type the goggles' address). Goggles Cast asks
   the goggles every few seconds whether they are there; **Start** is offered once they answer.

DJI's own "Wireless streaming" screen turns the goggles' Wi-Fi off when you leave it: after it, step 2 again.

**H.264 or H.265.** The receiver takes both, and the codec is named in every datagram, so it can be changed between
runs with nothing to set on the goggles. Over Wi-Fi each is set for the most picture per bit at no latency worth
having (measured on an AMD laptop, a moving desktop at 12 Mbit/s; latency is capture to encoded frame):

| Over Wi-Fi | Encoder setting | Quality (XPSNR) | Latency |
|---|---|---|---|
| H.264 | High profile, CABAC, preset balanced | 44.8 dB | 9.7 ms |
| H.265 | Main, preset quality | 44.6 dB | 10.0 ms |
| H.264 as over USB (for comparison) | constrained baseline, preset speed | 42.9 dB | 9.3 ms |

On that machine the two come out level at 12 and at 20 Mbit/s, so which is better depends on the PC's encoder and the
network: try both. One difference is on the goggles' side: HaloOS runs its decoder
without the "disable reorder" option for H.265 (with it the picture goes black), which may hold an H.265 picture up
to a frame longer. Our H.265 stream itself asks for no reordering (no B-frames, `sps_max_num_reorder_pics` 0).

Both refresh the picture a band at a time (intra refresh), so a lost datagram heals in a fraction of a second without
a key frame; a key frame comes only at the start and when the receiver asks for one. Video datagrams are marked as
audio/video traffic for Windows' QoS, which Wi-Fi sends in its video priority queue.

Over USB the codec choice is not offered, because DJI's transport there carries H.264.

The bitrate over Wi-Fi starts at 30 Mbit/s; the USB ceiling does not apply. Change it with `"wifi_mbps"` in
`settings.json` next to the program.

## Building from source

Only for building the installer yourself: Python 3.13 with PyInstaller, MSYS2 (UCRT64) for the capture program in `native/`, and Inno Setup 6.

```
powershell -ExecutionPolicy Bypass -File build.ps1 -Installer -Version 1.0.0
```

The installer is written to `installer\`.

## Who made it

The code was written by an AI, **Claude Opus 5.5** (Anthropic), in Claude Code, directed and tested by the repository owner.

## What it is built on

Written for this project:

- The protocol of DJI Virtual Flight with the goggles: session, heartbeats, simulator mode, video packet framing. Worked out from DJI's Virtual Flight app.
- The USB link to the goggles (`native/goggles_usb.h`), written in C++, and the window application. Checked by `native/usb_link_test.cpp` (run by the
  build) against a stand-in for the goggles.
- The Wi-Fi link (`native/goggles_vrx.h`, `goggles_cast/wifigoggles.py`): the VRX1 datagram format, the control
  protocol and the search for the goggles on the network, worked out by reading HaloOS's own `mdc_inject` and
  `halo_fpvos.sh`. Checked on the loopback by `native/vrx_framing_test.cpp` (run by the build) and end to end by
  `tools/vrx_test.py`.
- The capture and frame pacing in `native/gcast_capture.cpp`: a port of [Apollo](https://github.com/ClassicOldSong/Apollo)'s capture and encoder code (GPL-3.0, `native/LICENSE.apollo`).

From [G2 Bridge](https://github.com/Ammaar-Alam/g2-bridge) (GPL-3.0), which first showed that a PC can drive the goggles directly over USB:

- The route through DJI's USB driver.
- The PC's address on the link.
- The size limits: 978-byte video chunks and frames of at most about 56 KB.
- The bitrate limits above.

The packets were checked byte for byte against G2 Bridge's.

Because it includes GPL-3.0 code, Goggles Cast is distributed under GPL-3.0 (`LICENSE`).

The goggles' protocol belongs to DJI. This project is not affiliated with or endorsed by DJI.
