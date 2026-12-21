// goggles_vrx.h on its own: the bytes it puts on the wire, with no screen, no GPU and no goggles.
//
// It stands in for the fpvOS receiver on the loopback - binds the video port, has the link send access units, and
// checks every datagram the way mdc_inject does: the VRX1 header, the payload length against the datagram's own size,
// the fragment flags, the frame numbers. Then it answers as the receiver does and checks that a key-frame request
// reaches the encoder (g_want_key) and that an answer marks the link as ready.
//
// tools/vrx_test.py is the same route end to end with the real capture program; this one needs nothing but a socket,
// so it runs anywhere and says where the fault is when that one fails.
//
//   g++ -O1 -std=c++17 -o vrx_framing_test.exe vrx_framing_test.cpp -lws2_32 && ./vrx_framing_test.exe
#include <winsock2.h>
#include <mswsock.h>   // SIO_UDP_CONNRESET
#include <ws2tcpip.h>

#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

// what goggles_vrx.h expects of gcast_capture.cpp
static int64_t g_freq = 10000000;
static std::atomic<bool> g_want_key{false};
static int64_t qpc() {
  LARGE_INTEGER t;
  QueryPerformanceCounter(&t);
  return t.QuadPart;
}

#include "goggles_vrx.h"

static int fails = 0;
static void check(bool ok, const char *what) {
  if (!ok) {
    ++fails;
    printf("  FAIL %s\n", what);
  }
}
static void checkf(bool ok, const char *what, long long got, long long want) {
  if (!ok) {
    ++fails;
    printf("  FAIL %s: %lld, expected %lld\n", what, got, want);
  }
}

static uint32_t rd32(const uint8_t *p) {
  return (uint32_t) p[0] | (uint32_t) p[1] << 8 | (uint32_t) p[2] << 16 | (uint32_t) p[3] << 24;
}
static uint64_t rd64(const uint8_t *p) {
  uint64_t v = 0;
  for (int i = 7; i >= 0; --i) v = v << 8 | p[i];
  return v;
}

static constexpr uint16_t PORT = 57000;   // not 5700: a stream of the real thing may be running on this PC

struct Receiver {
  SOCKET s = INVALID_SOCKET;
  std::vector<std::vector<uint8_t>> got;

  bool open() {
    s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (s == INVALID_SOCKET) return false;
    // Windows reports an earlier sendto's ICMP port-unreachable as an error on the next call on this socket; it only
    // means the link had not bound PORT + 1 yet.
    DWORD off = 0;
    DWORD ret = 0;
    WSAIoctl(s, SIO_UDP_CONNRESET, &off, sizeof off, nullptr, 0, &ret, nullptr, nullptr);
    sockaddr_in me{};
    me.sin_family = AF_INET;
    inet_pton(AF_INET, "127.0.0.1", &me.sin_addr);
    me.sin_port = htons(PORT);
    if (bind(s, (sockaddr *) &me, sizeof me) != 0) return false;
    DWORD ms = 300;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *) &ms, sizeof ms);
    return true;
  }

  int drain() {   // everything waiting, up to a 300 ms silence
    int n = 0;
    for (;;) {
      uint8_t buf[2048];
      const int r = recv(s, (char *) buf, sizeof buf, 0);
      if (r <= 0) return n;
      got.emplace_back(buf, buf + r);
      ++n;
    }
  }

  void answer(uint32_t type) {   // as the receiver does: from the video port to PORT + 1
    uint8_t p[8];
    for (int i = 0; i < 4; ++i) p[i] = (uint8_t) (vrxg::MAGIC_CTRL >> (8 * i));
    for (int i = 0; i < 4; ++i) p[4 + i] = (uint8_t) (type >> (8 * i));
    sockaddr_in to{};
    to.sin_family = AF_INET;
    inet_pton(AF_INET, "127.0.0.1", &to.sin_addr);
    to.sin_port = htons((uint16_t) (PORT + 1));
    sendto(s, (const char *) p, sizeof p, 0, (sockaddr *) &to, sizeof to);
  }
};

// Every datagram of one frame: header fields, and the payload put back together.
static std::vector<uint8_t> check_frame(Receiver &rx, size_t from, size_t count, uint32_t no, uint8_t codec, bool key,
                                        const char *what) {
  std::vector<uint8_t> au;
  printf("  %s: %zu datagrams\n", what, count);
  for (size_t i = 0; i < count; ++i) {
    const std::vector<uint8_t> &d = rx.got[from + i];
    if (d.size() < vrxg::HDR) {
      check(false, "datagram shorter than the header");
      return au;
    }
    checkf(rd32(&d[0]) == vrxg::MAGIC_VIDEO, "magic", rd32(&d[0]), vrxg::MAGIC_VIDEO);
    checkf((uint16_t) (d[4] | d[5] << 8) == vrxg::HDR, "hdr_len", d[4] | d[5] << 8, vrxg::HDR);
    checkf(d[6] == codec, "codec byte", d[6], codec);
    checkf(rd32(&d[8]) == no, "frame_no", rd32(&d[8]), no);
    checkf(rd32(&d[12]) == d.size() - vrxg::HDR, "payload_len against the datagram", rd32(&d[12]),
           (long long) (d.size() - vrxg::HDR));
    check(rd64(&d[16]) != 0, "timestamp is 0");
    const uint8_t flags = d[7];
    checkf(((flags & vrxg::F_KEY) != 0) == key, "key flag", (flags & vrxg::F_KEY) != 0, key);
    checkf(((flags & vrxg::F_FIRST) != 0) == (i == 0), "first-fragment flag", (flags & vrxg::F_FIRST) != 0, i == 0);
    checkf(((flags & vrxg::F_LAST) != 0) == (i == count - 1), "last-fragment flag", (flags & vrxg::F_LAST) != 0,
           i == count - 1);
    if (i < count - 1)
      checkf(d.size() - vrxg::HDR == vrxg::PAYLOAD, "a fragment before the last one is not full",
             (long long) (d.size() - vrxg::HDR), (long long) vrxg::PAYLOAD);
    au.insert(au.end(), d.begin() + vrxg::HDR, d.end());
  }
  return au;
}

int main() {
  setvbuf(stdout, nullptr, _IONBF, 0);   // so these lines and the link's own "vrx:" lines read in the order they happen
  WSADATA wsa;
  WSAStartup(MAKEWORD(2, 2), &wsa);
  Receiver rx;
  if (!rx.open()) {
    printf("cannot bind 127.0.0.1:%u\n", (unsigned) PORT);
    return 2;
  }
  vrxg::Link link("127.0.0.1", PORT, vrxg::CODEC_H265);
  link.start();
  check(g_want_key.load(), "start() does not ask for a key frame, so nothing would decode");
  g_want_key = false;

  // ---- one frame, in whole fragments and a short last one ----
  std::vector<uint8_t> au(vrxg::PAYLOAD * 2 + 200);
  for (size_t i = 0; i < au.size(); ++i) au[i] = (uint8_t) (i * 7 + 1);
  check(link.send_frame(au.data(), au.size(), true), "send_frame said it failed");
  rx.drain();
  checkf(rx.got.size() == 3, "datagrams for a frame of 2 x PAYLOAD + 200", (long long) rx.got.size(), 3);
  if (rx.got.size() == 3) {
    const std::vector<uint8_t> back = check_frame(rx, 0, 3, 0, vrxg::CODEC_H265, true, "frame 0, key, 3000 bytes");
    check(back == au, "the frame put back together is not the one sent");
  }

  // ---- a frame that fits one datagram is both first and last ----
  rx.got.clear();
  std::vector<uint8_t> small(40, 0xAB);
  link.send_frame(small.data(), small.size(), false);
  rx.drain();
  checkf(rx.got.size() == 1, "datagrams for a 40-byte frame", (long long) rx.got.size(), 1);
  if (rx.got.size() == 1) {
    const std::vector<uint8_t> back = check_frame(rx, 0, 1, 1, vrxg::CODEC_H265, false, "frame 1, 40 bytes");
    check(back == small, "the one-datagram frame came back changed");
  }

  // ---- exactly one payload: still one datagram, not an empty second one ----
  rx.got.clear();
  std::vector<uint8_t> exact(vrxg::PAYLOAD, 0x5A);
  link.send_frame(exact.data(), exact.size(), false);
  rx.drain();
  checkf(rx.got.size() == 1, "datagrams for a frame of exactly PAYLOAD", (long long) rx.got.size(), 1);
  if (rx.got.size() == 1) check_frame(rx, 0, 1, 2, vrxg::CODEC_H265, false, "frame 2, exactly PAYLOAD");

  // ---- too big for the receiver to reassemble: dropped, and a key frame asked for ----
  rx.got.clear();
  g_want_key = false;
  std::vector<uint8_t> huge(vrxg::MAX_FRAME + 1, 0);
  check(!link.send_frame(huge.data(), huge.size(), false), "an oversize frame was reported as sent");
  rx.drain();
  checkf(rx.got.empty(), "datagrams sent for an oversize frame", (long long) rx.got.size(), 0);
  checkf(link.frames_oversize.load() == 1, "frames_oversize", (long long) link.frames_oversize.load(), 1);
  check(g_want_key.load(), "an oversize frame does not ask for a smaller key frame");

  // ---- nothing to send ----
  rx.got.clear();
  check(link.send_frame(nullptr, 0, false), "an empty frame was reported as failed");
  rx.drain();
  checkf(rx.got.empty(), "datagrams sent for an empty frame", (long long) rx.got.size(), 0);

  // ---- the receiver answers: HELLO marks the link ready, a request reaches the encoder ----
  g_want_key = false;
  rx.answer(vrxg::CTRL_HELLO);
  for (int i = 0; i < 100 && !link.ready.load(); ++i) Sleep(10);
  check(link.ready.load(), "HELLO did not mark the link as answered");
  check(!g_want_key.load(), "HELLO asked for a key frame, which only a request should");
  rx.answer(vrxg::CTRL_IDR);
  for (int i = 0; i < 100 && !g_want_key.load(); ++i) Sleep(10);
  check(g_want_key.load(), "the key-frame request did not reach the encoder");
  checkf(link.idr_asked.load() == 1, "idr_asked", (long long) link.idr_asked.load(), 1);

  // ---- a datagram that is not ours is ignored ----
  g_want_key = false;
  const char junk[] = "not a VRXC packet";
  sockaddr_in to{};
  to.sin_family = AF_INET;
  inet_pton(AF_INET, "127.0.0.1", &to.sin_addr);
  to.sin_port = htons((uint16_t) (PORT + 1));
  sendto(rx.s, junk, (int) sizeof junk, 0, (sockaddr *) &to, sizeof to);
  Sleep(200);
  check(!g_want_key.load(), "a datagram that is not VRXC was taken for a key-frame request");

  // Three frames went out; the empty one is counted as sent by nobody, because nothing left the socket.
  checkf(link.frames_sent.load() == 3, "frames_sent", (long long) link.frames_sent.load(), 3);
  checkf(link.datagrams.load() == 5, "datagrams in all (3 + 1 + 1)", (long long) link.datagrams.load(), 5);

  printf(fails ? "\n%d failed\n" : "\nall passed\n", fails);
  return fails ? 1 : 0;
}
