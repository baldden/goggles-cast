// The goggles on this PC's Wi-Fi: HaloOS's fpvOS receiver, not DJI Virtual Flight.
//
// Virtual Flight is DJI's own USB mode (goggles_usb.h) and there is no network side to it. Over Wi-Fi the goggles
// instead run HaloOS's fpvOS receiver: "halo_fpvos.sh" starts "mdc_inject --vrx 5700", which is what a third-party
// fpvOS VRX Pro normally feeds over USB-CDC. Nothing on the goggles needs changing for us to take the VRX's place:
//   - the receiver binds 0.0.0.0, not the CDC interface, so it already listens on wlan0;
//   - it sends its HELLO and its key-frame requests "to <--vrx-peer>:<port+1> and the sender", so a sender it has
//     never heard of is answered anyway, at the address the last video datagram came from.
// On the goggles: HaloOS running, Wi-Fi on, and fpvOS picked in the aircraft list (that is what sets uav_mode 10 and
// brings the receiver up). Recovered from mdc_inject and halo_fpvos.sh; see halo-racecopter/01-SOURCE/docs/modules/
// fpvos.md for the protocol write-up this follows.
//
// Included by gcast_capture.cpp after qpc, g_freq and g_want_key, like goggles_usb.h.
#pragma once

#include <winsock2.h>
#include <ws2tcpip.h>
#include <qos2.h>

namespace vrxg {

// mdc_inject reassembles at most 1 MB into one frame and drops the frame if a fragment goes missing.
static constexpr size_t MAX_FRAME = 1u << 20;
static constexpr size_t HDR = 24;
// Payload per datagram. 1400 keeps the whole datagram inside a 1500-byte path MTU (IP 20 + UDP 8 + our 24), so Wi-Fi
// never has to IP-fragment: one lost IP fragment would cost the datagram, and one lost datagram costs the frame.
static constexpr size_t PAYLOAD = 1400;

static constexpr uint32_t MAGIC_VIDEO = 0x31585256;   // "VRX1", little-endian as the receiver reads it
static constexpr uint32_t MAGIC_CTRL = 0x43585256;    // "VRXC"
static constexpr uint32_t CTRL_HELLO = 0;
static constexpr uint32_t CTRL_IDR = 1;

enum Codec : uint8_t { CODEC_H264 = 1, CODEC_H265 = 2 };

// flags, as the receiver reads them
static constexpr uint8_t F_KEY = 1;     // this frame is a key frame
static constexpr uint8_t F_FIRST = 2;   // first fragment of the frame
static constexpr uint8_t F_LAST = 4;    // last fragment

struct Link {
  std::atomic<bool> ready{false};       // the goggles have answered us at least once
  std::atomic<int64_t> frames_sent{0}, frames_oversize{0};
  std::atomic<int64_t> datagrams{0}, send_failed{0}, idr_asked{0};

  Link(std::string host, uint16_t port, uint8_t codec)
      : host_(std::move(host)), port_(port), codec_(codec) {}

  ~Link() {
    if (sock_ != INVALID_SOCKET) closesocket(sock_);
  }

  void start() {
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
      fprintf(stderr, "vrx: winsock did not start\n");
      return;
    }
    memset(&dst_, 0, sizeof dst_);
    dst_.sin_family = AF_INET;
    dst_.sin_port = htons(port_);
    if (inet_pton(AF_INET, host_.c_str(), &dst_.sin_addr) != 1) {
      fprintf(stderr, "vrx: %s is not an address\n", host_.c_str());
      return;
    }
    sock_ = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock_ == INVALID_SOCKET) {
      fprintf(stderr, "vrx: no socket (%d)\n", WSAGetLastError());
      return;
    }
    // One socket for both directions, bound to the port the receiver answers on. The receiver replies both to
    // <peer>:<port+1> and to whoever sent the last datagram; with our source port set to port+1 the two rules land
    // here either way, so it does not matter which of them it follows or what --vrx-peer it was started with.
    sockaddr_in me{};
    me.sin_family = AF_INET;
    me.sin_addr.s_addr = INADDR_ANY;
    me.sin_port = htons((uint16_t) (port_ + 1));
    if (bind(sock_, (sockaddr *) &me, sizeof me) != 0) {
      // Not fatal: another copy of us may hold the port. Video still goes out, only the goggles' key-frame requests
      // and HELLO are lost, and a key frame then comes only from --gop.
      fprintf(stderr, "vrx: port %u is taken (%d) - key-frame requests from the goggles will not arrive\n",
              (unsigned) (port_ + 1), WSAGetLastError());
    }
    else {
      listening_ = true;
    }
    const int sndbuf = 4 << 20;
    setsockopt(sock_, SOL_SOCKET, SO_SNDBUF, (const char *) &sndbuf, sizeof sndbuf);
    qos_();
    fprintf(stderr, "vrx: sending to %s:%u as %s, listening on :%u\n", host_.c_str(), (unsigned) port_,
            codec_ == CODEC_H265 ? "H.265" : "H.264", (unsigned) (port_ + 1));
    // The real VRX waits for the goggles' HELLO before it streams. We cannot: the goggles only learn our address from
    // our first datagram, so we send straight away and let them answer. The receiver drops what it gets until a key
    // frame arrives, so ask the encoder for one now.
    g_want_key = true;
    if (listening_) std::thread([this] { listen_(); }).detach();
  }

  // The video marked as audio/video traffic for Windows' QoS (Sunshine's enable_socket_qos, platform/windows/misc.cpp):
  // DSCP 40, which Wi-Fi carries in WMM's Video access category - the queue that gets the air before ordinary traffic,
  // so a frame waits less behind whatever else is on the network. qwave.dll is loaded when it is there; without it, or
  // when Windows refuses, the stream goes out unmarked as before.
  void qos_() {
    HMODULE qwave = LoadLibraryExA("qwave.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    auto create = qwave ? (decltype(&QOSCreateHandle)) (void *) GetProcAddress(qwave, "QOSCreateHandle") : nullptr;
    auto add = qwave ? (decltype(&QOSAddSocketToFlow)) (void *) GetProcAddress(qwave, "QOSAddSocketToFlow") : nullptr;
    QOS_VERSION v{1, 0};
    HANDLE h = nullptr;
    QOS_FLOWID flow = 0;
    if (!create || !add || !create(&v, &h)) {
      fprintf(stderr, "vrx: no QoS (qwave %s)\n", qwave ? "refused" : "missing");
      return;
    }
    if (!add(h, sock_, (sockaddr *) &dst_, QOSTrafficTypeAudioVideo, QOS_NON_ADAPTIVE_FLOW, &flow))
      fprintf(stderr, "vrx: QoS not applied (%lu)\n", GetLastError());
    else
      fprintf(stderr, "vrx: QoS audio/video (DSCP 40, Wi-Fi WMM video)\n");
  }

  // One access unit, already with its SPS/PPS (or VPS/SPS/PPS) in front where the encoder left them out.
  bool send_frame(const uint8_t *au, size_t n, bool idr) {
    if (sock_ == INVALID_SOCKET) return false;
    if (n == 0) return true;
    if (n > MAX_FRAME) {   // the receiver would drop it anyway; ask for a smaller key frame instead
      ++frames_oversize;
      g_want_key = true;
      return false;
    }
    const uint32_t no = frame_no_++;
    const uint64_t ts = g_freq ? (uint64_t) (qpc() * 1000000 / g_freq) : 0;
    uint8_t buf[HDR + PAYLOAD];
    bool ok = true;
    for (size_t off = 0; off < n; off += PAYLOAD) {
      const size_t len = std::min(PAYLOAD, n - off);
      uint8_t flags = idr ? F_KEY : 0;
      if (off == 0) flags |= F_FIRST;
      if (off + len >= n) flags |= F_LAST;
      put32(buf + 0, MAGIC_VIDEO);
      put16(buf + 4, (uint16_t) HDR);
      buf[6] = codec_;
      buf[7] = flags;
      put32(buf + 8, no);
      put32(buf + 12, (uint32_t) len);   // the receiver checks this against the datagram's own size
      put64(buf + 16, ts);
      memcpy(buf + HDR, au + off, len);
      const int sent = sendto(sock_, (const char *) buf, (int) (HDR + len), 0, (sockaddr *) &dst_, sizeof dst_);
      if (sent != (int) (HDR + len)) {
        ok = false;
        if (send_failed_quiet_(WSAGetLastError())) continue;
        break;
      }
      ++datagrams;
    }
    if (ok) ++frames_sent;
    return ok;
  }

 private:
  static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t) v; p[1] = (uint8_t) (v >> 8); }
  static void put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; ++i) p[i] = (uint8_t) (v >> (8 * i)); }
  static void put64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; ++i) p[i] = (uint8_t) (v >> (8 * i)); }

  // A send that fails is usually the Wi-Fi being momentarily full (WSAEWOULDBLOCK) or the goggles not being there
  // (WSAEHOSTUNREACH / an ICMP port-unreachable coming back as WSAECONNRESET on a connectionless socket). None of
  // these should flood the log, and none should stop the stream: the next frame tries again.
  bool send_failed_quiet_(int err) {
    ++send_failed;
    const int64_t n = send_failed.load();
    if (n == 1 || n % 600 == 0) fprintf(stderr, "vrx: send failed (%d), %lld so far\n", err, (long long) n);
    return err == WSAECONNRESET || err == WSAEWOULDBLOCK;
  }

  void listen_() {
    uint8_t p[64];
    for (;;) {
      sockaddr_in from{};
      int flen = sizeof from;
      const int n = recvfrom(sock_, (char *) p, sizeof p, 0, (sockaddr *) &from, &flen);
      if (n < 0) {
        if (WSAGetLastError() == WSAECONNRESET) continue;   // an earlier sendto bounced; not our receive failing
        return;
      }
      if (n < 8 || rd32(p) != MAGIC_CTRL) continue;
      if (!ready.exchange(true)) fprintf(stderr, "vrx: the goggles answered\n");
      const uint32_t type = rd32(p + 4);
      if (type == CTRL_IDR) {
        ++idr_asked;
        g_want_key = true;
      }
      // CTRL_HELLO needs no reply: a real VRX starts streaming on it, and we already are.
    }
  }

  static uint32_t rd32(const uint8_t *p) {
    return (uint32_t) p[0] | (uint32_t) p[1] << 8 | (uint32_t) p[2] << 16 | (uint32_t) p[3] << 24;
  }

  std::string host_;
  uint16_t port_;
  uint8_t codec_;
  SOCKET sock_ = INVALID_SOCKET;
  sockaddr_in dst_{};
  bool listening_ = false;
  uint32_t frame_no_ = 0;
};

}   // namespace vrxg
