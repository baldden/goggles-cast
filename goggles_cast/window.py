"""Goggles Cast's window: where to send (USB or Wi-Fi), the refresh rate, the codec, Start / Stop, and what the
stream does, in words. For the stream the main monitor goes to the goggles' 1920x1080 at their rate and comes back at
Stop.

The two routes need different things of the goggles: over USB they must be in DJI Virtual Flight, over Wi-Fi they must
be running HaloOS with fpvOS picked in the aircraft list (see wifigoggles.py). So the status card, the search for the
goggles and the codec choice all follow the route.
The journal: stats\\journal.txt next to the program.
"""
from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import font as tkfont

from . import __version__, app_dir, display, i18n, report, updates, usbgoggles, wifigoggles
from .capture import exe_path
from .i18n import t
from .stream import Stream

i18n.load()

STATE_FILE = os.path.join(app_dir(), "settings.json")

HZ = (60, 100)            # the goggles' 60 or 100 Hz
TRANSPORTS = ("usb", "udp")
CODECS = ("h264", "h265")
from .usbgoggles import MAX_MBPS   # the bitrate: always the most the goggles take over USB at the rate
WIDTH = 290               # the window, in screen points at 100 % scaling: compact, so it fits any screen
CAPTION = 64              # the caption column
NEWS_EVERY = 6 * 3600     # seconds between the looks for a newer version and for answers to this PC's reports

# colours: one dark theme, one accent
BG, CARD, CHIP, LINE = "#0f1115", "#181b21", "#22262e", "#2c313b"
TEXT, MUTED, DIM = "#eef0f3", "#8b93a1", "#5d6470"
ACCENT, ACCENT_HI = "#3b82f6", "#5b9bff"
GREEN, AMBER, RED = "#22c55e", "#f59e0b", "#ef4444"
FONT = "Segoe UI"


def _goggles_address(text: str) -> str:
    """text if it can be the goggles on a network, else "": an IPv4 address that is not this PC itself (127.x),
    nobody (0.0.0.0) or everybody (broadcast, multicast). A 127.0.0.1 left in settings.json by a test on this PC
    (2026-12-21) showed up in the owner's window as the goggles' address."""
    try:
        ip = ipaddress.ip_address(text.strip())
    except ValueError:
        return ""
    if ip.version != 4 or ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local \
            or text.strip().endswith(".255"):
        return ""
    return text.strip()


def _round_rect(c: tk.Canvas, x0, y0, x1, y1, r, **kw):
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r,
           x0, y0 + r, x0, y0]
    return c.create_polygon(pts, smooth=True, **kw)


class Segmented(tk.Frame):
    """A row of choices, the chosen one filled with the accent colour."""

    def __init__(self, parent, app: "SimpleApp", options: list[tuple[object, str]], var: tk.Variable, command=None):
        super().__init__(parent, bg=CHIP, padx=app.px(2), pady=app.px(2))
        self.var, self.command, self.enabled = var, command, True
        self.off: set = set()   # values this PC cannot give
        self.items: list[tuple[object, tk.Label]] = []
        for i, (value, label) in enumerate(options):
            lb = tk.Label(self, text=label, bg=CHIP, fg=MUTED, font=(FONT, app.f(9)), pady=app.px(2), cursor="hand2")
            lb.grid(row=0, column=i, sticky="nsew")
            self.columnconfigure(i, weight=1, uniform="seg")
            lb.bind("<Button-1>", lambda e, v=value: self._pick(v))
            lb.bind("<Enter>", lambda e, w=lb, v=value: self.enabled and v not in self.off and self.var.get() != v
                    and w.configure(fg=TEXT))
            lb.bind("<Leave>", lambda e: self.refresh())
            self.items.append((value, lb))
        self.refresh()

    def _pick(self, value) -> None:
        if not self.enabled or self.var.get() == value or value in self.off:
            return
        self.var.set(value)
        self.refresh()
        if self.command:
            self.command()

    def relabel(self, labels: list[str]) -> None:
        for (_, lb), text in zip(self.items, labels):
            lb.configure(text=text)

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        self.refresh()

    def refresh(self) -> None:
        for value, lb in self.items:
            sel = self.var.get() == value
            can = self.enabled and value not in self.off
            lb.configure(bg=ACCENT if sel and self.enabled else LINE if sel else CHIP,
                         fg="white" if sel and self.enabled else TEXT if sel else (MUTED if can else DIM),
                         cursor="hand2" if can and not sel else "")


class BigButton(tk.Canvas):
    """The Start / Stop button: rounded, filled, with hover."""

    def __init__(self, parent, app: "SimpleApp", command):
        self.h = app.px(36)
        super().__init__(parent, width=1, height=self.h, bg=BG, highlightthickness=0, bd=0, cursor="hand2")
        self.app, self.command = app, command
        self.text, self.kind, self.hover = "", "go", False   # kind: go, stop, off
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.bind("<Button-1>", lambda e: self.kind != "off" and self.command())

    def _hover(self, on: bool) -> None:
        self.hover = on
        self.draw()

    def set(self, text: str, kind: str) -> None:
        self.text, self.kind = text, kind
        self.configure(cursor="hand2" if kind != "off" else "")
        self.draw()

    def draw(self) -> None:
        self.delete("all")
        w = self.winfo_width()
        if w < 10:
            return
        fill = {"go": ACCENT_HI if self.hover else ACCENT, "stop": "#f26464" if self.hover else RED,
                "off": CHIP}[self.kind]
        _round_rect(self, 1, 1, w - 1, self.h - 1, self.app.px(9), fill=fill, outline=fill)
        self.create_text(w / 2, self.h / 2, text=self.text, fill="white" if self.kind != "off" else DIM,
                         font=(FONT, self.app.f(11), "bold"))


def _monitor_dpi(x: int, y: int) -> float | None:
    """The scale of the monitor at a point, as DPI (96 = 100 %)."""
    try:
        from ctypes import wintypes
        mon = ctypes.windll.user32.MonitorFromPoint(wintypes.POINT(x, y), 2)   # MONITOR_DEFAULTTONEAREST
        dx, dy = ctypes.c_uint(), ctypes.c_uint()
        if ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
            return float(dx.value)
    except (AttributeError, OSError):
        pass
    return None


def _dpi_aware() -> None:
    """Sharp, correctly sized on high-DPI screens (e.g. 2880x1800 at 200 %); before Tk starts."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per monitor
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


class Window(tk.Tk):
    def __init__(self) -> None:
        _dpi_aware()
        super().__init__()
        self.title("Goggles Cast")
        self.configure(bg=BG)
        self.dpi = self.winfo_fpixels("1i")
        self.tk.call("tk", "scaling", self.dpi / 72.0)
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family=FONT, size=10)
            except tk.TclError:
                pass
        self.session: Stream | None = None
        self.ready = False   # USB: the goggles are plugged in with DJI's driver; Wi-Fi: their receiver answered
        # The goggles' answer port (5701) is taken by one socket at a time: the detection's check, Find's search and
        # the stream's own socket. The check holds this while it runs; Start waits for it, Find is never run with it.
        self._port_lock = threading.Lock()
        self._finding = False
        self._searched_at = 0.0   # when the detection last searched the network itself (no answer at the address)
        self.capture_ok = exe_path() is not None
        self.uiq: queue.Queue = queue.Queue()
        self._closing = False
        self.update_info: dict | None = None   # a newer version on GitHub (updates.find)
        self.update_text = ""                  # what the update does now, instead of the offer
        self.answers: list[dict] = []          # answered reports of this PC (report.answers)
        os.makedirs(os.path.join(app_dir(), "stats"), exist_ok=True)
        self.log_path = os.path.join(app_dir(), "stats", "journal.txt")
        if display.restore_if_left():   # the last stream ended without Stop: the monitor back in the user's mode
            self.log("The monitor was left in the stream's mode (no Stop last time): put back")
        self._build()
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"+{max(0, sw - self.winfo_reqwidth() - self.px(32))}+{max(0, sh // 6)}")
        self.resizable(False, False)
        self._dark_title_bar()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._pump)
        if not self.capture_ok:
            self._show(t("Нет программы захвата экрана", "The screen capture program is missing"),
                       t("Переустанови Goggles Cast.", "Reinstall Goggles Cast."), RED)
        threading.Thread(target=self._detect_loop, daemon=True).start()
        threading.Thread(target=self._hotkey_loop, daemon=True).start()
        threading.Thread(target=self._news_loop, daemon=True).start()

    def px(self, n: float) -> int:
        return int(round(n * self.dpi / 96))

    def f(self, size: float) -> int:
        """Font size in points (Tk scales points by the screen's DPI itself)."""
        return int(size)

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        saved = {}
        try:
            with open(STATE_FILE, encoding="utf-8") as fh:
                saved = json.load(fh)
        except (OSError, ValueError):
            pass
        self.saved = saved
        pad = self.px(12)
        root = tk.Frame(self, bg=BG, padx=pad, pady=self.px(10))
        root.pack(fill="both", expand=True)
        # two columns: a short caption on the left, its control on the right, one row per setting
        root.columnconfigure(0, minsize=self.px(CAPTION))
        root.columnconfigure(1, weight=1, minsize=self.px(WIDTH) - 2 * pad - self.px(CAPTION))
        self.root_frame = root
        wrap_all = self.px(WIDTH) - 2 * pad

        # header: name, language
        head = tk.Frame(root, bg=BG)
        head.grid(row=0, column=0, columnspan=2, sticky="ew")
        tk.Label(head, text="Goggles Cast", bg=BG, fg=TEXT, font=(FONT, 12, "bold")).pack(side="left")
        tk.Label(head, text=__version__, bg=BG, fg=DIM, font=(FONT, 8)).pack(side="left", padx=(self.px(6), 0))
        self.btn_lang = self._link(head, {"ru": "RU", "en": "EN"}.get(i18n.lang(), "EN"), self._lang_changed, size=9)
        self.btn_lang.pack(side="right")

        # status card: a coloured dot, what is going on, what to do
        card = tk.Frame(root, bg=CARD, padx=self.px(10), pady=self.px(8))
        card.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(self.px(8), self.px(4)))
        card.columnconfigure(1, weight=1)
        d = self.px(8)
        self.dot = tk.Canvas(card, width=d, height=d, bg=CARD, highlightthickness=0, bd=0)
        self.dot.grid(row=0, column=0, sticky="w", padx=(0, self.px(8)))
        self.dot_id = self.dot.create_oval(0, 0, d - 1, d - 1, fill=MUTED, outline="")
        wrap = wrap_all - 2 * self.px(10) - d - self.px(8)
        self.lbl_title = tk.Label(card, text=t("Ищу очки…", "Looking for the goggles…"), bg=CARD, fg=TEXT,
                                  font=(FONT, 10, "bold"), anchor="w", justify="left", wraplength=wrap)
        self.lbl_title.grid(row=0, column=1, sticky="w")
        self.lbl_sub = tk.Label(card, text="", bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w", justify="left",
                                wraplength=wrap)
        self.lbl_sub.grid(row=1, column=1, sticky="w")

        row = 2
        self.v_hz = tk.IntVar(value=saved.get("hz") if saved.get("hz") in HZ else 60)
        self._caption(root, t("Частота", "Rate"), row)
        self.seg_hz = Segmented(root, self, [(v, f"{v} {t('Гц', 'Hz')}") for v in HZ], self.v_hz, self._hz_changed)
        self._row(self.seg_hz, row)
        self.lbl_hz = tk.Label(root, bg=BG, fg=AMBER, font=(FONT, 8), anchor="w", justify="left", wraplength=wrap_all)
        self.lbl_hz.grid(row=row + 1, column=0, columnspan=2, sticky="w")
        # the main monitor itself goes to 1920x1080 at the rate: only rates it has
        self.seg_hz.off = {hz for hz in HZ if not display.has_mode(1920, 1080, hz)}
        if self.seg_hz.off:
            self.lbl_hz.configure(text=t("Монитор не умеет 1920×1080 при ", "The monitor cannot do 1920x1080 at ")
                                  + ", ".join(f"{hz} {t('Гц', 'Hz')}" for hz in sorted(self.seg_hz.off)))
            if self.v_hz.get() in self.seg_hz.off:
                self.v_hz.set(next((hz for hz in HZ if hz not in self.seg_hz.off), 60))
            self.seg_hz.refresh()
        if not self.lbl_hz.cget("text"):
            self.lbl_hz.grid_remove()
        row += 2

        # where to send: DJI's USB route or HaloOS's over Wi-Fi, each with its own needs on the goggles
        self.v_tx = tk.StringVar(value=saved.get("transport") if saved.get("transport") in TRANSPORTS else "usb")
        self.transport = self.v_tx.get()
        self._caption(root, t("Куда", "Route"), row)
        self.seg_tx = Segmented(root, self, [("usb", "USB"), ("udp", "Wi-Fi")], self.v_tx, self._transport_changed)
        self._row(self.seg_tx, row)
        row += 1
        # which goggles each route is for and what it needs on them, in one line under the choice
        self.lbl_route = tk.Label(root, bg=BG, fg=MUTED, font=(FONT, 8), anchor="w", justify="left",
                                  wraplength=wrap_all)
        self.lbl_route.grid(row=row, column=0, columnspan=2, sticky="w", pady=(self.px(2), 0))
        row += 1
        # everything the Wi-Fi route needs, in one frame so it can be hidden whole when the route is USB
        self.wifi_box = tk.Frame(root, bg=BG)
        self.wifi_box.grid(row=row, column=0, columnspan=2, sticky="ew")
        self.wifi_box.columnconfigure(0, minsize=self.px(CAPTION))
        self.wifi_box.columnconfigure(1, weight=1)
        self._caption(self.wifi_box, t("Адрес", "Address"), 0)
        addr = tk.Frame(self.wifi_box, bg=BG)
        self._row(addr, 0)
        addr.columnconfigure(0, weight=1)
        self.v_host = tk.StringVar(value=_goggles_address(str(saved.get("wifi_host", ""))))
        # Plain copies of the two the detection thread needs. Tk is not thread-safe: reading a Tk variable from
        # another thread is a call into Tcl from outside its own thread, so the thread reads these instead and the
        # main thread keeps them in step.
        self.host_text = self.v_host.get().strip()
        self.ent_host = tk.Entry(addr, textvariable=self.v_host, bg=CHIP, fg=TEXT, insertbackground=TEXT,
                                 relief="flat", font=(FONT, 9), highlightthickness=0, bd=self.px(4), width=1)
        self.ent_host.grid(row=0, column=0, sticky="ew")
        self.v_host.trace_add("write", lambda *_: self._host_changed())
        self.btn_find = self._link(addr, t("Найти", "Find"), self._find_goggles, size=9)
        self.btn_find.grid(row=0, column=1, sticky="e", padx=(self.px(8), 0))
        self._caption(self.wifi_box, t("Кодек", "Codec"), 1)
        self.v_codec = tk.StringVar(value=saved.get("codec") if saved.get("codec") in CODECS else "h264")
        self.codec_text = self.v_codec.get()   # for the detection thread, as host_text
        self.seg_codec = Segmented(self.wifi_box, self, [("h264", "H.264"), ("h265", "H.265")], self.v_codec,
                                   self._save)
        self._row(self.seg_codec, 1)
        row += 1

        # one line for what Start will do: the monitor's mode for the stream and the bitrate
        self.lbl_bitrate = tk.Label(root, bg=BG, fg=MUTED, font=(FONT, 8), anchor="w", justify="left",
                                    wraplength=wrap_all)
        self.lbl_bitrate.grid(row=row, column=0, columnspan=2, sticky="w", pady=(self.px(6), 0))
        self._relabel_bitrate()
        row += 1
        self.btn = BigButton(root, self, self._toggle)
        self.btn.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(self.px(8), 0))
        self.btn.set(t("Старт", "Start"), "off")
        # news, each a line to click, there only when there is something: a newer version, an answer to a report
        self.lnk_update = self._link(root, "", self._update, size=9, color=ACCENT_HI)
        self.lnk_update.grid(row=row + 1, column=0, columnspan=2, sticky="w", pady=(self.px(6), 0))
        self.lnk_answer = self._link(root, "", self._show_answers, size=9, color=ACCENT_HI)
        self.lnk_answer.grid(row=row + 2, column=0, columnspan=2, sticky="w", pady=(self.px(4), 0))
        self._show_news()
        foot = tk.Frame(root, bg=BG)
        foot.grid(row=row + 3, column=0, columnspan=2, sticky="ew", pady=(self.px(4), 0))
        tk.Label(foot, text=t("Ctrl+Alt+End — стоп", "Ctrl+Alt+End stops it"), bg=BG, fg=DIM, font=(FONT, 8)
                 ).pack(side="left")
        self._link(foot, t("Сообщить о проблеме", "Report a problem"), self._report, size=8).pack(side="right")
        self._apply_transport()

    def _bitrate(self) -> float:
        """What the stream will run at: the USB ceiling, or the Wi-Fi default (settings.json "wifi_mbps" overrides)."""
        if self.v_tx.get() == "udp":
            return float(self.saved.get("wifi_mbps") or wifigoggles.DEFAULT_MBPS)
        return float(MAX_MBPS.get(int(self.v_hz.get()), MAX_MBPS[60]))

    def _relabel_bitrate(self) -> None:
        """What Start does, in one line: the PC's monitor for the stream and the bitrate (where it comes from is in
        _bitrate: the USB ceiling, or settings.json "wifi_mbps" over Wi-Fi)."""
        hz = int(self.v_hz.get())
        self.lbl_bitrate.configure(
            text=t(f"Монитор на 1920×1080 {hz} Гц до «Стоп» · {self._bitrate():g} Мбит/с",
                   f"Monitor at 1920x1080 {hz} Hz until Stop · {self._bitrate():g} Mbit/s"))

    def _hz_changed(self) -> None:
        self._relabel_bitrate()
        self._save()

    def _apply_transport(self) -> None:
        """The Wi-Fi block is there only on the Wi-Fi route; the bitrate line and the status card follow too."""
        self.transport = self.v_tx.get()
        if self.v_tx.get() == "udp":
            self.wifi_box.grid()
            self.lbl_route.configure(text=t(
                "Только очки с HaloOS: приёмник fpvOS, очки и ПК в одной сети Wi-Fi.",
                "Only goggles running HaloOS: its fpvOS receiver, the goggles and the PC on one Wi-Fi network."))
        else:
            self.wifi_box.grid_remove()
            self.lbl_route.configure(text=t(
                "Любые DJI Goggles 2: кабель USB-A → USB-C, на очках — DJI Virtual Flight.",
                "Any DJI Goggles 2: a USB-A to USB-C cable, DJI Virtual Flight on the goggles."))
        self._relabel_bitrate()

    def _transport_changed(self) -> None:
        self._apply_transport()
        self._save()
        # the status card is written by the detection thread, which is in its sleep: say something now, and no Start
        # until it has looked at the new route
        self._set_ready(False, t("Проверяю…", "Checking…"), "", MUTED)

    def _host_changed(self) -> None:
        """A new address: Start waits until the goggles answer at it (the detection thread checks it)."""
        self.host_text = self.v_host.get().strip()
        if self.v_tx.get() == "udp" and self.session is None:
            self._save()
            self._set_ready(False, t("Проверяю…", "Checking…"), "", MUTED)   # until the new address has answered

    def _find_goggles(self) -> None:
        """Ask every address on this PC's networks whether it runs the fpvOS receiver (wifigoggles.discover)."""
        if self.session is not None:
            return
        if self._finding:
            return
        self._finding = True
        self.btn_find.configure(text=t("Ищу…", "Looking…"))
        self.log("Searching the network for the goggles")

        codec = self.v_codec.get()

        def work() -> None:
            with self._port_lock:   # not while the detection's check holds the answer port
                found = wifigoggles.discover(codec)
            def done() -> None:
                self._finding = False
                self.btn_find.configure(text=t("Найти", "Find"))
                if found:
                    self.v_host.set(found[0])
                    self.log("Found: " + ", ".join(found))
                    if len(found) > 1:
                        self._show(t("Ответили несколько", "More than one answered"),
                                   t("Взял первый: ", "Took the first: ") + found[0], AMBER)
                else:
                    self.log("Nothing answered on the network")
                    self._show(t("Никто не ответил", "Nothing answered"), self._wifi_steps(), AMBER)
            self.ui(done)
        threading.Thread(target=work, daemon=True).start()

    def _caption(self, parent, text: str, row: int) -> None:
        tk.Label(parent, text=text, bg=BG, fg=MUTED, font=(FONT, 9), anchor="w"
                 ).grid(row=row, column=0, sticky="w", pady=(self.px(5), 0))

    def _row(self, widget: tk.Widget, row: int) -> None:
        """A setting's control, right of its caption."""
        widget.grid(row=row, column=1, sticky="ew", pady=(self.px(5), 0))

    def _link(self, parent, text: str, command, size: int = 10, color: str = MUTED) -> tk.Label:
        lb = tk.Label(parent, text=text, bg=BG, fg=color, font=(FONT, size), cursor="hand2")
        lb.bind("<Button-1>", lambda e: command())
        lb.bind("<Enter>", lambda e: lb.configure(fg=TEXT))
        lb.bind("<Leave>", lambda e: lb.configure(fg=color))
        return lb

    def _dark_title_bar(self) -> None:
        """Windows 10/11: the title bar dark too, in the window's own colour."""
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            on = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)   # DWMWA_USE_IMMERSIVE_DARK_MODE
            r, g, b = int(BG[1:3], 16), int(BG[3:5], 16), int(BG[5:7], 16)
            col = ctypes.c_int(r | g << 8 | b << 16)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(col), 4)  # DWMWA_CAPTION_COLOR (11)
        except (AttributeError, OSError):
            pass

    def _place(self, x: int, y: int, width: int | None) -> None:
        """Put the window at a point of a monitor (width given: top right of a monitor that wide), sized for that
        monitor's own scale: Tk sizes everything once, for the monitor it started on (a 200 % laptop window came out
        twice too big on the goggles' 100 % monitor; 2026-11-09)."""
        dpi = _monitor_dpi(x + 1, y + 1)
        if dpi and abs(dpi - self.dpi) > 1:
            self.dpi = dpi
            self.tk.call("tk", "scaling", dpi / 72.0)
            self.root_frame.destroy()
            self._build()
            self._sync_button()
            if getattr(self, "_status", None):
                self._show(*self._status)
            self.update_idletasks()
        if width is not None:
            x = x + width - self.winfo_reqwidth() - self.px(24)
            y = y + self.px(24)
        self.geometry(f"+{x}+{y}")

    # ------------------------------------------------------------------ helpers
    def log(self, msg: str) -> None:
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def ui(self, fn) -> None:
        self.uiq.put(fn)

    def _pump(self) -> None:
        try:
            while True:
                self.uiq.get_nowait()()
        except queue.Empty:
            pass
        self.after(150, self._pump)

    def _show(self, title: str, sub: str, color: str) -> None:
        """The status card (from any thread)."""
        def apply() -> None:
            self._status = (title, sub, color)
            self.lbl_title.configure(text=title)
            self.lbl_sub.configure(text=sub)
            self.lbl_sub.grid() if sub else self.lbl_sub.grid_remove()
            self.dot.itemconfigure(self.dot_id, fill=color)
        self.ui(apply)

    def _set_ready(self, ready: bool, title: str, sub: str, color: str) -> None:
        self.ready = ready
        if self.session is None:
            self._show(title, sub, color)
        self.ui(self._sync_button)

    def _sync_button(self) -> None:
        if self.session:
            self.btn.set(t("Стоп", "Stop"), "stop")
        else:
            self.btn.set(t("Старт", "Start"), "go" if self.ready and self.capture_ok else "off")
        free = self.session is None
        for seg in (self.seg_hz, self.seg_tx, self.seg_codec):
            seg.set_enabled(free)
        self._show_news()
        self.ent_host.configure(state="normal" if free else "disabled")

    def _save(self) -> None:
        self.codec_text = self.v_codec.get()
        self.saved.update({"hz": int(self.v_hz.get()), "lang": i18n.lang(), "transport": self.v_tx.get(),
                           "codec": self.v_codec.get(), "wifi_host": self.v_host.get().strip()})
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as fh:
                json.dump(self.saved, fh)
        except OSError:
            pass

    def _hotkey_loop(self) -> None:
        """Ctrl+Alt+End stops the stream from any program (a fullscreen game hides this window)."""
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        if not user32.RegisterHotKey(None, 1, 0x0001 | 0x0002 | 0x4000, 0x23):   # Ctrl+Alt+End, no repeat
            self.log("Ctrl+Alt+End is taken by another program")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312 and msg.wParam == 1 and self.session:   # WM_HOTKEY
                self.log("Ctrl+Alt+End: stop")
                self.ui(self._toggle)

    # ------------------------------------------------------------------ background: the goggles
    def _detect_loop(self) -> None:
        while not self._closing:
            if self.session is None and self.transport == "udp":
                # The goggles announce nothing over Wi-Fi, but their receiver answers: the check sends it the probe
                # Find sends, to the one address, and Start is offered only once it has answered.
                host = self.host_text
                ok = bool(_goggles_address(host))
                answer = ""
                if ok and not self._finding:
                    with self._port_lock:
                        answer = wifigoggles.check(host, self.codec_text) if self.session is None else "busy"
                    if answer == "busy" or host != self.host_text or self.session is not None or self._finding:
                        answer = "stale"   # no check made, or it is out of date: the next round decides
                    elif answer == "ok":
                        self._set_ready(True, t("Очки отвечают", "The goggles answer"),
                                        t(f"fpvOS на {host}. Можно нажимать «Старт».",
                                          f"fpvOS at {host}. Press Start."), GREEN)
                # No address, or none answers at it: the router may have given the goggles another one. Search the
                # network as Find does, at most every 10 s (a search is one datagram to each address of the PC's /24),
                # and take the address that answers.
                if answer in ("", "silent") and not self._finding and self.session is None \
                        and time.time() - self._searched_at >= 10:
                    self._searched_at = time.time()
                    with self._port_lock:
                        found = [a for a in wifigoggles.discover(self.codec_text) if _goggles_address(a)]
                    if found and self.session is None and self.transport == "udp" and found[0] != self.host_text:
                        self.log(f"The goggles answer at {found[0]}" + (f", not at {host}" if ok else ""))
                        self.ui(lambda a=found[0]: self.v_host.set(a))   # _host_changed saves it; next round checks
                        time.sleep(0.5)
                        continue
                if self.host_text != host or not (self.session is None and self.transport == "udp"):
                    pass
                elif not ok and not self._searched_at:
                    self._set_ready(False, t("Ищу очки в сети…", "Looking for the goggles on the network…"), "", MUTED)
                elif not ok:   # searched, and nothing answered
                    self._set_ready(False, t("Очки не найдены в сети", "The goggles are not on the network"),
                                    self._wifi_steps(), AMBER)
                elif answer == "silent":
                    self._set_ready(False, t(f"Очки не отвечают ({host})", f"The goggles do not answer ({host})"),
                                    self._wifi_steps(), AMBER)
                time.sleep(0.5 if ok else 2)   # a check itself takes up to 1.5 s of the round
                continue
            elif self.session is None:
                if not usbgoggles.present() and usbgoggles.camera_mode():
                    self._set_ready(False, t("Очки в режиме USB-камеры", "The goggles are in USB camera mode"),
                                    t("В этом режиме ПК их не видит. На очках с HaloOS: Settings › HaloOS › USB mode › "
                                      "ADB off (until a restart). После перезагрузки очков — снова.",
                                      "The PC cannot reach them in it. On goggles running HaloOS: Settings > HaloOS > USB "
                                      "mode > ADB off (until a restart). Again after the goggles restart."), AMBER)
                elif not usbgoggles.present():
                    self._set_ready(False, t("Очки не подключены", "Goggles not connected"),
                                    t("Подключи очки к ПК кабелем USB-A → USB-C и включи их.",
                                      "Plug the goggles into the PC with a USB-A to USB-C cable and turn them on."),
                                    MUTED)
                elif not usbgoggles.driver_ok():
                    self._set_ready(False, t("Нужен драйвер DJI", "DJI's USB driver is needed"),
                                    t("Очки подключены, но драйвера нет. Установи DJI Assistant 2 (Consumer Drones "
                                      "Series): он ставит драйвер.",
                                      "The goggles are plugged in, but the driver is missing. Install DJI Assistant 2 "
                                      "(Consumer Drones Series): it installs the driver."), RED)
                else:
                    self._set_ready(True, t("Очки подключены", "Goggles connected"),
                                    t("На очках открой More → DJI Virtual Flight и нажми «Старт».",
                                      "On the goggles open More > DJI Virtual Flight, then press Start."), GREEN)
            time.sleep(2)

    def _wifi_steps(self) -> str:
        """What the Wi-Fi route needs on the goggles, as steps: the menus are HaloOS's (halo_os.so's own strings)."""
        return t("На очках с HaloOS:\n"
                 "1. Один раз: Settings › HaloOS › Network › WiFi networks — сеть этого ПК и пароль.\n"
                 "2. Settings › HaloOS › Network › WiFi — включить.\n"
                 "3. В списке аппаратов выбрать fpvOS.\n"
                 "Экран DJI «Wireless streaming» выключает Wi-Fi очков: после него снова шаг 2.",
                 "On goggles running HaloOS:\n"
                 "1. Once: Settings > HaloOS > Network > WiFi networks - this PC's network and its password.\n"
                 "2. Settings > HaloOS > Network > WiFi - on.\n"
                 "3. Pick fpvOS in the aircraft list.\n"
                 "DJI's \"Wireless streaming\" screen turns the goggles' Wi-Fi off: step 2 again after it.")

    # ------------------------------------------------------------------ news: a newer version, answers to reports
    def _news_loop(self) -> None:
        """Soon after the start and every few hours: what GitHub has for this PC. No connection is no news."""
        time.sleep(3)
        while not self._closing:
            try:
                found = updates.find()
                if found and (self.update_info or {}).get("version") != found["version"]:
                    self.log(f"A newer version is out: {found['version']}")
                self.update_info = found
            except Exception as e:  # noqa: BLE001
                self.log(f"Looking for a newer version: {e}")
            try:
                self.answers = report.answers(self.log_path)
                if any(a["new"] for a in self.answers):
                    self.log("Answers to reports: " + ", ".join(f"#{a['number']}" for a in self.answers if a["new"]))
            except Exception as e:  # noqa: BLE001
                self.log(f"Looking for answers to reports: {e}")
            self.ui(self._show_news)
            time.sleep(NEWS_EVERY)

    def _show_news(self) -> None:
        text = self.update_text
        if not text and self.update_info and self.session is None:   # not during a stream
            text = t(f"Вышла версия {self.update_info['version']} · Обновить",
                     f"Version {self.update_info['version']} is out · Update")
        self.lnk_update.configure(text=text)
        self.lnk_update.grid() if text else self.lnk_update.grid_remove()
        new = sum(a["new"] for a in self.answers)
        self.lnk_answer.configure(text=t("Ответ на твой отчёт · Прочитать", "Your report was answered · Read"))
        self.lnk_answer.grid() if new else self.lnk_answer.grid_remove()

    def _update(self) -> None:
        """One click: download the installer, check it, run it; it closes nothing by itself, so the program ends here and
        the installer starts the new one."""
        if self.update_text or not self.update_info or self.session is not None:
            return
        if not getattr(sys, "frozen", False):   # run from source: there is nothing to replace
            webbrowser.open("https://github.com/baldden/goggles-cast/releases/latest")
            return
        info = self.update_info

        def say(text: str) -> None:
            self.update_text = text
            self.ui(self._show_news)

        def work() -> None:
            try:
                self.log(f"Update to {info['version']}: downloading")
                path = updates.download(info, lambda share: say(t("Скачиваю обновление", "Downloading the update")
                                                                 + f" {share:.0%}"))
                if self.session is not None:   # a stream was started meanwhile: not under it
                    say("")
                    return
                say(t("Устанавливаю…", "Installing…"))
                updates.install(path, i18n.lang())
                self.log("Update: the installer runs, closing")
                self.ui(self._on_close)
            except Exception as e:  # noqa: BLE001
                self.log(f"Update failed: {e}")
                say("")
                self._show(t("Обновление не установилось", "The update did not install"), str(e), AMBER)
        say(t("Скачиваю обновление…", "Downloading the update…"))
        threading.Thread(target=work, daemon=True).start()

    def _show_answers(self) -> None:
        """The reports sent from this PC with their answers, in one window."""
        shown = self.answers
        if not shown:
            return
        win = tk.Toplevel(self, bg=BG, padx=self.px(16), pady=self.px(14))
        win.title(t("Ответы на твои отчёты", "Answers to your reports"))
        win.resizable(False, False)
        win.transient(self)
        box = tk.Text(win, width=52, height=min(22, 3 + 6 * len(shown)), bg=CARD, fg=TEXT, relief="flat",
                      font=(FONT, 10), wrap="word", padx=self.px(10), pady=self.px(8))
        box.pack(fill="both")
        box.tag_configure("head", foreground=MUTED, font=(FONT, 9))
        box.tag_configure("said", foreground=MUTED)
        for i, a in enumerate(shown):
            fixed = t(" · исправлено", " · fixed") if a["closed"] else ""
            box.insert("end", ("\n\n" if i else "") + t("Отчёт", "Report") + f" {a['date']}{fixed}\n", "head")
            if a["said"] and a["said"] != "(nothing written)":
                box.insert("end", f"«{a['said']}»\n", "said")
            box.insert("end", "\n\n".join(x.strip() for x in a["answers"]) + "\n")
            line = tk.Frame(box, bg=CARD)
            box.window_create("end", window=line, pady=self.px(4))
            self._verdict(line, a, win)
        box.configure(state="disabled")
        report.mark_read(shown, self.log_path)
        for a in shown:
            a["new"] = False
        self._show_news()
        win.update_idletasks()
        win.geometry(f"+{max(0, self.winfo_x() - self.px(60))}+{self.winfo_y() + self.px(60)}")

    def _verdict(self, line: tk.Frame, a: dict, win: tk.Toplevel) -> None:
        """Under an answer: "Works" / "Does not work", or what the person said already."""
        for w in line.winfo_children():
            w.destroy()

        def text(s: str, color: str) -> None:
            tk.Label(line, text=s, bg=CARD, fg=color, font=(FONT, 9)).pack(side="left")

        if a["verdict"]:
            good = a["verdict"] == report.WORKS
            text(t("Ты ответил: работает. Спасибо!", "You said: works. Thank you!") if good else
                 t("Ты ответил: не работает. Ответ придёт сюда.",
                   "You said: does not work. The answer will come here."), GREEN if good else AMBER)
            return

        def works() -> None:
            for w in line.winfo_children():
                w.destroy()
            text(t("Отправляю…", "Sending…"), MUTED)

            def work() -> None:
                try:
                    report.works(a["number"])
                    a["verdict"] = report.WORKS
                    self.log(f"Said that it works, under report #{a['number']}")
                except Exception as e:  # noqa: BLE001
                    self.log(f"Report #{a['number']}: not sent ({e})")

                def done() -> None:
                    if not line.winfo_exists():
                        return
                    self._verdict(line, a, win)
                    if not a["verdict"]:
                        text(t("   Нет связи с GitHub", "   No connection to GitHub"), AMBER)
                self.ui(done)
            threading.Thread(target=work, daemon=True).start()

        def fails() -> None:
            win.destroy()
            self._report(a)
        for caption, command, color in ((t("Работает", "Works"), works, GREEN),
                                        (t("Не работает", "Does not work"), fails, AMBER)):
            lb = self._link(line, caption, command, size=10, color=color)
            lb.configure(bg=CARD)
            lb.pack(side="left", padx=(0, self.px(16)))

    # ------------------------------------------------------------------ actions
    def _report(self, answer: dict | None = None) -> None:
        """A small window: what happens, in the person's words (may stay empty), and Send. The journal goes with it.
        With an answer it goes under that report as "still does not work"."""
        if getattr(self, "_report_win", None) is not None and self._report_win.winfo_exists():
            self._report_win.lift()
            return
        win = tk.Toplevel(self, bg=BG, padx=self.px(16), pady=self.px(14))
        self._report_win = win
        win.title(t("Сообщить о проблеме", "Report a problem"))
        win.resizable(False, False)
        win.transient(self)
        tk.Label(win, text=t("Что происходит? (можно не писать)", "What happens? (you may leave it empty)"),
                 bg=BG, fg=TEXT, font=(FONT, 10, "bold"), anchor="w").pack(fill="x")
        box = tk.Text(win, width=44, height=5, bg=CARD, fg=TEXT, insertbackground=TEXT, relief="flat",
                      font=(FONT, 10), wrap="word", padx=self.px(8), pady=self.px(6))
        box.pack(fill="x", pady=(self.px(6), self.px(6)))
        box.focus_set()
        tk.Label(win, text=t("Вместе с журналом программы. Имя пользователя Windows из него убирается.",
                             "The program's journal goes with it, without your Windows user name."),
                 bg=BG, fg=MUTED, font=(FONT, 9), anchor="w", justify="left",
                 wraplength=self.px(330)).pack(fill="x")
        if self.answers and not answer:
            self._link(win, t("Ответы на прошлые отчёты", "Answers to earlier reports"), self._show_answers,
                       size=9, color=ACCENT_HI).pack(anchor="w", pady=(self.px(6), 0))
        btn = BigButton(win, self, lambda: None)
        btn.pack(fill="x", pady=(self.px(12), 0))
        btn.set(t("Отправить", "Send"), "go")

        def send() -> None:
            note = box.get("1.0", "end").strip()
            btn.set(t("Отправляю…", "Sending…"), "off")
            self.log("Report a problem: sending")

            def work() -> None:
                try:
                    result = report.send(self.log_path, note, answer["number"] if answer else None)
                except Exception as e:  # noqa: BLE001
                    result = f"failed: {e!r}"
                self.log("Report: " + result)
                sent = result.startswith("sent")
                if sent and answer:
                    answer["verdict"] = report.FAILS

                def done() -> None:
                    if win.winfo_exists():
                        win.destroy()
                    self._show(t("Отчёт отправлен", "Report sent") if sent else t("Отчёт не отправлен",
                                                                                   "Report not sent"),
                               t("Спасибо! Ответ появится здесь, в программе.",
                                 "Thank you! The answer will show up here, in the program.") if sent else
                               t("Нет связи с GitHub. Отчёт сохранён на рабочем столе.",
                                 "No connection to GitHub. The report is saved on the Desktop."),
                               GREEN if sent else AMBER)
                self.ui(done)
            threading.Thread(target=work, daemon=True).start()
        btn.command = send
        win.update_idletasks()
        win.geometry(f"+{self.winfo_x() + self.px(20)}+{self.winfo_y() + self.px(60)}")

    def _toggle(self) -> None:
        if self.session:
            sess, self.session = self.session, None
            if getattr(self, "_home", None):
                self.after(2500, lambda h=self._home: self.session is None and self._place(*h))
            threading.Thread(target=sess.stop, daemon=True).start()
            self.log("Stopped")
            self._sync_button()
            self._show(t("Остановлено", "Stopped"), "", MUTED)
            return
        if not self.capture_ok or not self.ready:
            return
        self._save()
        self._home = (self.winfo_x(), self.winfo_y(), None)
        udp = self.v_tx.get() == "udp"
        sess = Stream(int(self.v_hz.get()), self.log, transport=self.v_tx.get(),
                      host=self.v_host.get().strip() if udp else "",
                      codec=self.v_codec.get() if udp else "h264",
                      mbps=self._bitrate() if udp else None)
        self.session = sess
        self._sync_button()
        self._show(t("Запускаюсь…", "Starting…"), "", AMBER)
        self.log(f"Start: {sess.hz} Hz, {sess.transport}, {sess.codec}" + (f", {sess.host}" if udp else ""))
        threading.Thread(target=self._monitor, args=(sess,), daemon=True).start()

        def work() -> None:
            try:
                with self._port_lock:   # the detection's check lets go of the goggles' answer port first
                    pass
                sess.start()
            except Exception as e:  # noqa: BLE001
                self.log(f"Start failed: {e}")
                sess.stop()
                if self.session is sess:
                    self.session = None
                    self.ui(self._sync_button)
                    self._show(t("Не удалось запустить", "Could not start"), str(e), RED)
        threading.Thread(target=work, daemon=True).start()

    def _monitor(self, sess: Stream) -> None:
        """Twice a second: what the stream is doing, in words (the goggles answer nothing but their link state)."""
        started = time.time()
        moved = False
        while self.session is sess and not self._closing:
            try:
                if not moved and sess.switched:
                    # the monitor is 1920x1080 now; Windows kept the window on the screen, this puts it in the same
                    # corner of the new size (back where it was at Stop)
                    m = display._mode(None)
                    if m is not None:
                        moved = True
                        self.ui(lambda m=m: self._place(m.dmPositionX, m.dmPositionY, m.dmPelsWidth))
                where = sess.note or t(f"Монитор ПК на 1920×1080, {sess.hz} Гц до «Стоп».",
                                       f"The PC's monitor at 1920x1080, {sess.hz} Hz until Stop.")
                state = sess.link.state
                if sess.failed:
                    self._show(t("Захват экрана остановился", "The screen capture stopped"),
                               sess.failed + " " + t("Нажми «Сообщить о проблеме».", "Press Report a problem."), RED)
                elif sess.transport == "udp":
                    # The Wi-Fi route has no handshake: we send first and the goggles answer once they have an
                    # address to answer to. Frames going out with no answer is the one state worth naming, because it
                    # is what "HaloOS is not receiving" looks like from here.
                    if state == "no_socket":
                        self._show(t("Не открылся сокет", "The socket did not open"),
                                   t("Проверь адрес очков.", "Check the goggles' address."), RED)
                    elif state == "ready" and sess.sending():
                        self._show(t("Идёт трансляция", "Streaming"), where, GREEN)
                    elif sess.sending():
                        self._show(t("Отправляю, очки не отвечают", "Sending, no answer from the goggles"),
                                   t("Проверь: очки в той же сети, в списке аппаратов выбран fpvOS.",
                                     "Check that the goggles are on the same network and fpvOS is picked in the "
                                     "aircraft list."), AMBER)
                    else:
                        self._show(t("Запускаюсь…", "Starting…"), "", AMBER)
                elif state == "ready" and sess.sending():
                    self._show(t("Идёт трансляция", "Streaming"), where, GREEN)
                elif state == "ready" and sess.dropping():
                    self._show(t("Кадры слишком большие для очков", "Frames too big for the goggles"),
                               t("Снижаю битрейт…", "Lowering the bitrate…"), AMBER)
                elif state == "ready":
                    self._show(t("Очки готовы, жду кадры", "Goggles ready, waiting for frames"),
                               t("Если так дольше 10 секунд, нажми «Сообщить о проблеме».",
                                 "If this lasts over 10 seconds, press Report a problem."), AMBER)
                elif state == "need_vf":
                    self._show(t("Открой Virtual Flight на очках", "Open Virtual Flight on the goggles"),
                               "More → DJI Virtual Flight", AMBER)
                elif state == "no_driver":
                    self._show(t("Нужен драйвер DJI", "DJI's USB driver is needed"),
                               t("Установи DJI Assistant 2 (Consumer Drones Series).",
                                 "Install DJI Assistant 2 (Consumer Drones Series)."), RED)
                elif state == "connected":
                    self._show(t("Очки на связи", "Goggles answer"),
                               t("Включаю приём видео…", "Switching their video input on…"), AMBER)
                else:
                    self._show(t("Жду очки по USB…", "Waiting for the goggles on USB…"),
                               t("Проверь кабель USB-A → USB-C.", "Check the USB-A to USB-C cable."), AMBER)
            except Exception as e:  # noqa: BLE001
                self.log(f"Status check: {e!r}")
            time.sleep(0.5)

    def _lang_changed(self) -> None:
        """The other language: saved, and the window starts again in it (not during a stream)."""
        if self.session:
            return
        new = "en" if i18n.lang() == "ru" else "ru"
        i18n.save(new)
        self.log("Language: " + new + ", restarting the window")
        self.restart = True   # main() starts the program again once this window is gone
        self._on_close()

    def _on_close(self) -> None:
        self._closing = True
        if self.session:
            self.session.stop()
        self.destroy()


def main() -> None:
    app = Window()
    app.mainloop()
    if getattr(app, "restart", False):   # a new language: the same program again, after this one let go of its hotkeys
        import subprocess
        args = [sys.executable] + sys.argv[1:] if getattr(sys, "frozen", False) else [sys.executable, "-m", "goggles_cast"] + sys.argv[1:]
        subprocess.Popen(args, cwd=os.getcwd())
