// How big the frames get: encoder.h's encoder, opened as over USB, on pictures that are hard on it - noise that moves,
// a cut to a new detailed picture every few frames, flat pictures between. No screen: the pictures are drawn into the
// encoder's own texture. The goggles take frames up to 56000 bytes (goggles_usb.h MAX_FRAME); a bigger one is not sent
// and the picture stands still until a key frame.
//
//   encoder_size_test.exe [h264_amf|h264_qsv|h264_nvenc] [Mbit/s] [fps] [out.h264|-] [option=value ...]
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavutil/hwcontext.h>
#include <libavutil/hwcontext_d3d11va.h>
#include <libavutil/opt.h>
}
#include "encoder.h"

static uint32_t rnd() { static uint32_t x = 1; x ^= x << 13; x ^= x >> 17; x ^= x << 5; return x; }

int main(int argc, char **argv) {
  const std::string name = argc > 1 ? argv[1] : "h264_amf";
  EncoderParams p;
  p.bitrate = argc > 2 ? atof(argv[2]) : 24;
  p.fps = p.gop = argc > 3 ? atoi(argv[3]) : 60;
  p.max_frame_bytes = std::min<int64_t>((int64_t) (p.bitrate * 1e6) / 8 / p.fps, 48000);
  for (int i = 5; i < argc; ++i)
    if (char *e = strchr(argv[i], '=')) p.extra[std::string(argv[i], e)] = e + 1;
  FILE *out = argc > 4 && strcmp(argv[4], "-") ? fopen(argv[4], "wb") : nullptr;

  ID3D11Device *dev = nullptr; ID3D11DeviceContext *ctx = nullptr;
  if (FAILED(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, D3D11_CREATE_DEVICE_VIDEO_SUPPORT, nullptr, 0,
                               D3D11_SDK_VERSION, &dev, nullptr, &ctx))) { printf("no d3d11\n"); return 2; }
  AVBufferRef *hw = av_hwdevice_ctx_alloc(AV_HWDEVICE_TYPE_D3D11VA);
  ((AVD3D11VADeviceContext *) ((AVHWDeviceContext *) hw->data)->hwctx)->device = dev;
  dev->AddRef();
  av_hwdevice_ctx_init(hw);
  bool refresh = false;
  AVCodecContext *enc = open_encoder_any(hw, p, name, refresh);
  if (!enc) { printf("%s does not open here\n", name.c_str()); return 3; }
  AVFrame *f = av_frame_alloc(), *d = f;
  av_hwframe_get_buffer(enc->hw_frames_ctx, f, 0);
  if (f->format != AV_PIX_FMT_D3D11) {
    d = av_frame_alloc(); d->format = AV_PIX_FMT_D3D11;
    av_hwframe_map(d, f, AV_HWFRAME_MAP_WRITE | AV_HWFRAME_MAP_OVERWRITE);
  }
  const int W = p.width, H = p.height, S = 2 * W;
  // scenes twice as wide as the picture, so that they can move: noise of several grains over shapes, and flat ones
  std::vector<std::vector<uint8_t>> scenes;
  for (int k = 0; k < 6; ++k) {
    std::vector<uint8_t> y(size_t(S) * H);
    const int grain = 1 << (k % 4), amp = k == 4 ? 0 : 40 + 40 * (k % 3);
    std::vector<uint8_t> n(size_t(S / grain + 1) * (H / grain + 1));
    for (auto &v : n) v = (uint8_t) rnd();
    for (int r = 0; r < H; ++r)
      for (int c = 0; c < S; ++c) {
        double v = 128 + 60 * std::sin(c * (0.004 + 0.003 * k)) * std::cos(r * (0.006 + 0.002 * k));
        if (((c / 90) ^ (r / 70)) % 5 == k % 5) v += 35;
        v += (n[size_t(r / grain) * (S / grain + 1) + c / grain] - 128) * amp / 255.0;
        y[size_t(r) * S + c] = (uint8_t) std::clamp(v, 16.0, 235.0);
      }
    scenes.push_back(std::move(y));
  }
  D3D11_TEXTURE2D_DESC t{};
  t.Width = W; t.Height = H; t.MipLevels = t.ArraySize = 1; t.Format = DXGI_FORMAT_NV12; t.SampleDesc.Count = 1;
  t.Usage = D3D11_USAGE_STAGING; t.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
  ID3D11Texture2D *st = nullptr;
  dev->CreateTexture2D(&t, nullptr, &st);

  AVPacket *pkt = av_packet_alloc();
  const int N = p.fps * 12;
  std::vector<int> sizes;
  std::vector<uint8_t> uv(W, 128);
  bool want = false;
  int keys = 0;
  double ms_sum = 0, ms_max = 0;   // avcodec_send_frame to the packet: what the encoder adds to the latency
  LARGE_INTEGER fq, t0, t1;
  QueryPerformanceFrequency(&fq);
  for (int i = 0; i < N; ++i) {
    const int cut = (i / 37) % 6;
    const auto &y = scenes[cut];
    const int dx = (i * (cut == 4 ? 0 : 5 + 6 * cut)) % W;
    D3D11_MAPPED_SUBRESOURCE m;
    ctx->Map(st, 0, D3D11_MAP_WRITE, 0, &m);
    for (int r = 0; r < H; ++r) memcpy((uint8_t *) m.pData + size_t(r) * m.RowPitch, &y[size_t(r) * S + dx], W);
    for (int r = 0; r < H / 2; ++r) memcpy((uint8_t *) m.pData + size_t(H + r) * m.RowPitch, uv.data(), W);
    ctx->Unmap(st, 0);
    ctx->CopySubresourceRegion((ID3D11Resource *) d->data[0], (UINT) (intptr_t) d->data[1], 0, 0, 0, st, 0, nullptr);
    ctx->Flush();
    f->pts = i;
    f->pict_type = want || i % (3 * p.fps) == 0 ? AV_PICTURE_TYPE_I : AV_PICTURE_TYPE_NONE;   // as gcast_capture asks
    want = false;
    Sleep(3);   // the copy above is done by then: only the encoder is timed
    QueryPerformanceCounter(&t0);
    avcodec_send_frame(enc, f);
    while (avcodec_receive_packet(enc, pkt) == 0) {
      QueryPerformanceCounter(&t1);
      const double ms = (t1.QuadPart - t0.QuadPart) * 1000.0 / fq.QuadPart;
      ms_sum += ms; ms_max = std::max(ms_max, ms);
      sizes.push_back(pkt->size);
      keys += (pkt->flags & AV_PKT_FLAG_KEY) != 0;
      if (pkt->size > 56000) want = true;   // dropped: a key frame is asked for
      if (out) fwrite(pkt->data, 1, pkt->size, out);
      av_packet_unref(pkt);
    }
  }
  if (out) fclose(out);
  std::vector<int> o = sizes;
  std::sort(o.begin(), o.end());
  double sum = 0;
  int over = 0;
  for (int v : sizes) { sum += v; over += v > 56000; }
  printf("%s %.0f Mbit/s %d fps%s: %zu frames, %d key, %.1f Mbit/s, median %d, p99 %d, biggest %d, over 56000: %d, %.1f ms (%.1f)\n",
         name.c_str(), p.bitrate, p.fps, refresh ? "" : " (no intra refresh)", sizes.size(), keys,
         sum * 8 * p.fps / sizes.size() / 1e6, o[o.size() / 2], o[o.size() * 99 / 100], o.back(), over, ms_sum / sizes.size(),
         ms_max);
  return over ? 1 : 0;
}
