// goggles_usb.h on its own, against goggles made of the real ones' logic: no USB, no screen, no GPU.
//
// The goggles' side is SimulatorManager from their libapp_util.so (Goggles 2, read 2026-12-22): a state (0 no app,
// 1 app there, 2 simulator mode on, 3 going off), pushed on every 0.5 s from what the display chain and the media
// service report; "enter" answered d6 in state 2; the mode left after five 0.5 s checks without a heartbeat; no
// answer at all to "enter" while DJI Virtual Flight is closed.
//
// What must hold: a stream that starts again within those 2.5 s (a full-screen game took the screen) shows video at
// once - until 1.1.1 it never did - and one whose Virtual Flight was closed and opened comes back by itself.
//
//   g++ -O1 -std=c++17 -o usb_link_test.exe usb_link_test.cpp && ./usb_link_test.exe
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <timeapi.h>

#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

// what goggles_usb.h expects of gcast_capture.cpp
static int64_t g_freq = 10000000;
static std::atomic<bool> g_want_key{false};
static int64_t qpc() { LARGE_INTEGER t; QueryPerformanceCounter(&t); return t.QuadPart; }
static uint8_t crc8(const uint8_t *d, size_t n) {
  uint8_t c = 0x77;
  while (n--) { c ^= *d++; for (int i = 0; i < 8; ++i) c = c & 1 ? (c >> 1) ^ 0x8C : c >> 1; }
  return c;
}
static uint16_t crc16(const uint8_t *d, size_t n) {
  uint16_t c = 0x3692;
  while (n--) { c ^= *d++; for (int i = 0; i < 8; ++i) c = c & 1 ? (c >> 1) ^ 0x8408 : c >> 1; }
  return c;
}
template <class T> static void put_le(uint8_t *p, T v) { memcpy(p, &v, sizeof v); }

#include "goggles_usb.h"

struct Goggles {
  std::mutex m;
  bool vf = true;            // DJI Virtual Flight open
  bool fail_next = false;    // setSimulatorMode() fails once: d6 although the mode is off
  int sim = 0, on = 0, missed = 0;
  int64_t next = 0;
  int handle = 0;            // the program that is alive; older handles write into nothing and read nothing
  std::vector<uint8_t> tx;
  int enters = 0, d6 = 0;
  int shown = 0;             // whole frames that came while the mode was on, the first of them a key frame
  bool started = false;
  size_t biggest = 0, cur = 0;
  bool cur_idr = false;

  void tick() {              // createMonitorTimer / createStatePushTimer: both every 0.5 s
    const int64_t now = qpc();
    if (now < next) return;
    next = now + g_freq / 2;
    if (!sim) { missed = 0; return; }
    sim = on == 1 ? 2 : on == 2 ? 3 : 1;
    if (++missed >= 5) { sim = 0; missed = 0; if (on == 1) on = 2; started = false; }
  }
  void reply(const uint8_t *p, const uint8_t *pl, size_t n) {
    const size_t at = tx.size(), len = n + 13;
    tx.resize(at + len);
    uint8_t *r = &tx[at];
    r[0] = 0x55; r[1] = uint8_t(len); r[2] = uint8_t(len >> 8 | 4); r[3] = crc8(r, 3);
    r[4] = p[5]; r[5] = p[4]; r[6] = p[6]; r[7] = p[7]; r[8] = 0x80; r[9] = p[9]; r[10] = p[10];
    memcpy(r + 11, pl, n);
    const uint16_t c = crc16(r, len - 2);
    r[len - 2] = uint8_t(c); r[len - 1] = uint8_t(c >> 8);
  }
  void packet(const uint8_t *p, size_t len) {
    const uint8_t *pl = p + 11;
    const uint8_t ok[8] = {0}, d6v[1] = {0xD6}, id[] = {0, 'Z', 'V', '9', '0', '0', 0};
    if (p[9] == 0 && p[10] == 0) {
      if (vf) { if (sim) missed = 0; else sim = 1; }
      reply(p, ok, 1);
    } else if (p[9] == 0 && p[10] == 0xFF) {
      reply(p, id, sizeof id);
    } else if (p[9] == 0x0B && p[10] == 0x1A) {
      if (!vf) return;
      ++enters;
      if (sim == 2 || fail_next) { fail_next = false; ++d6; reply(p, d6v, 1); return; }
      on = 1; started = false;
      reply(p, ok, 1);
    } else if (p[9] == 0x0B && p[10] == 0x53 && on == 1 && vf) {
      const size_t n = len - 13 - 32;
      if (pl[24]) { cur = 0; cur_idr = pl[32] == 'K'; }
      cur += n;
      if (pl[2]) { biggest = std::max(biggest, cur); started |= cur_idr; shown += started; }
    }
  }
  void close_vf() { std::lock_guard<std::mutex> l(m); vf = false; sim = 0; on = 0; started = false; }
  void open_vf() { std::lock_guard<std::mutex> l(m); vf = true; }
} static g;

static usbg::Device dev;
static usbg::Bus bus;
static int f_write(void *h, int, char *d, int n, int) {
  std::lock_guard<std::mutex> l(g.m);
  if ((intptr_t) h != g.handle) return n;
  static std::vector<uint8_t> rx;
  static int rx_of = 0;
  if (rx_of != g.handle) { rx.clear(); rx_of = g.handle; }
  g.tick();
  rx.insert(rx.end(), d, d + n);
  size_t i = 0;
  while (rx.size() - i >= 4) {
    const size_t len = (rx[i + 1] | rx[i + 2] << 8) & 0x3FF;
    if (rx.size() - i < len) break;
    g.packet(&rx[i], len);
    i += len;
  }
  rx.erase(rx.begin(), rx.begin() + ptrdiff_t(i));
  return n;
}
static int f_read(void *h, int, char *d, int n, int ms) {
  {
    std::lock_guard<std::mutex> l(g.m);
    g.tick();
    if ((intptr_t) h == g.handle && !g.tx.empty()) {
      const int k = (int) std::min<size_t>(g.tx.size(), n);
      memcpy(d, g.tx.data(), k);
      g.tx.erase(g.tx.begin(), g.tx.begin() + k);
      return k;
    }
  }
  Sleep(ms);
  return -116;
}

// One run of the capture program: the link, and an encoder that makes 60 frames a second, key frames on request.
struct Run {
  usbg::Link *link = new usbg::Link();   // its thread never ends; its handle dies with the next Run
  Run() { { std::lock_guard<std::mutex> l(g.m); g.tx.clear(); } link->start(); }
  ~Run() { std::lock_guard<std::mutex> l(g.m); ++g.handle; }   // the program ended: nothing more comes from it
  int frames(int ms, size_t size = 40000) {   // frames the goggles showed in that time
    int before;
    { std::lock_guard<std::mutex> l(g.m); before = g.shown; }
    for (int t = 0; t < ms; t += 16) {
      const bool key = g_want_key.exchange(false);
      std::vector<uint8_t> au(size, 'p');
      au[0] = key ? 'K' : 'p';
      link->send_frame(au.data(), au.size(), key);
      Sleep(16);
    }
    std::lock_guard<std::mutex> l(g.m);
    return g.shown - before;
  }
};

static int fails = 0;
static void check(bool ok, const char *what, int got) {
  printf("  %s %s (%d)\n", ok ? "ok  " : "FAIL", what, got);
  fails += !ok;
}

int main() {
  timeBeginPeriod(1);
  LARGE_INTEGER f; QueryPerformanceFrequency(&f); g_freq = f.QuadPart;
  dev.descriptor.idVendor = usbg::VID; dev.descriptor.idProduct = usbg::PID;
  bus.devices = &dev;
  usbg::lib.init = [] {};
  usbg::lib.find_busses = usbg::lib.find_devices = [] { return 0; };
  usbg::lib.get_busses = [] { return &bus; };
  usbg::lib.open = [](usbg::Device *) -> void * { std::lock_guard<std::mutex> l(g.m); return (void *) (intptr_t) ++g.handle; };
  usbg::lib.close = [](void *) { return 0; };
  usbg::lib.claim_interface = [](void *, int) { return 0; };
  usbg::lib.bulk_write = f_write;
  usbg::lib.bulk_read = f_read;
  usbg::lib_state = 1;

  int n;
  { Run r; n = r.frames(1500); check(n > 40, "a first start shows video", n); }
  { Run r; n = r.frames(1000); check(n > 25 && g.d6 >= 1, "a start right after the last one (d6) shows video", n);
    n = r.frames(7000); check(n > 350, "it goes on, the repeated asking changes nothing", n); }
  Sleep(3200);
  { Run r; const int d = g.d6; n = r.frames(1000); check(n > 25 && g.d6 == d, "a start 3 s after the last one shows video", n);
    n = r.frames(300, 60000); check(n == 0 && g.biggest <= usbg::MAX_FRAME, "a frame over 56000 bytes is never sent", (int) g.biggest);
    n = r.frames(500); check(n > 15, "frames that fit go again after it", n);
    g.close_vf(); r.frames(2500); g.open_vf();
    r.frames(4500); n = r.frames(1000); check(n > 40, "Virtual Flight closed and opened again: the video is back", n); }
  Sleep(3200);
  { std::lock_guard<std::mutex> l(g.m); g.fail_next = true; }
  { Run r; r.frames(2500); n = r.frames(1000); check(n > 40, "a failed switch (d6 with the mode off) is asked again", n); }
  Sleep(3200);
  g.close_vf();
  { Run r; r.frames(2500); g.open_vf(); r.frames(3500); n = r.frames(1000);
    check(n > 40, "Start before Virtual Flight is open: video once it is", n); }
  printf("usb_link_test: %s\n", fails ? "FAILED" : "OK");
  fflush(stdout);
  ExitProcess(fails ? 1 : 0);
}
