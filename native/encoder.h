// The hardware encoders (libavcodec's AMF, Quick Sync, NVENC on Direct3D 11) with Apollo's settings. In a file of its
// own so that encoder_size_test.cpp opens exactly what gcast_capture.cpp opens. Included after the FFmpeg headers.
#pragma once

#include <map>

struct EncoderParams {
  int width = 1920, height = 1080, fps = 60, gop = 60;
  double bitrate = 24, vbv_frames = 1;   // Mbit/s; the rate control's buffer in frames
  std::string quality = "speed";         // AMD's preset
  bool hevc = false;
  bool high = false;                     // H.264 profile: High over Wi-Fi, baseline for DJI's USB route
  int64_t max_frame_bytes = 48000;
  bool strict_size = true;               // USB: a frame over the goggles' limit is lost, so its size comes first
  bool qsv_cbr = false, qsv_low_power = true;   // for older Intel graphics: see open_encoder_any()
  std::map<std::string, std::string> extra;   // encoder options over the ones below (encoder_size_test.cpp tries them)
};

// The periodic refresh: Apollo's intra refresh (nvenc/nvenc_base.cpp enableIntraRefresh), not a key frame by the
// clock. A key frame every a.gop frames (0.8.22-0.8.24) in a VBV of one frame is a key frame of one frame's size: it
// came out blurred and the next frames sharpened again, the picture pulsed once a second (the user saw it on a still
// desktop; measured 2026-10-30, AMF 50 Mbit/s 60 Hz, still desktop: every key frame 104.9 KB, the decoded picture
// changed by 0.97 at it and 0.88 after, 0.00 between). With intra refresh a band of the picture is coded whole in each
// frame and the whole picture is new every a.gop frames; a key frame at the start, every few seconds and when the goggles need one. An
// encoder that does not open with it is opened again with the key frame every a.gop frames.
// An encoder with its own frames, or nullptr.
static AVCodecContext *open_encoder(AVBufferRef *hwdev, const EncoderParams &a, const std::string &name, bool refresh) {
  const AVCodec *codec = avcodec_find_encoder_by_name(name.c_str());
  if (!codec) return nullptr;
  AVCodecContext *c = avcodec_alloc_context3(codec);
  c->width = a.width; c->height = a.height;
  c->time_base = {1, a.fps}; c->framerate = {a.fps, 1};
  auto suffix = [&name](const char *end) {
    const size_t n = strlen(end);
    return name.size() > n && name.compare(name.size() - n, n, end) == 0;
  };
  const bool qsv = suffix("_qsv"), amf = suffix("_amf"), nvenc = suffix("_nvenc");
  c->pix_fmt = qsv ? AV_PIX_FMT_QSV : AV_PIX_FMT_D3D11; c->sw_pix_fmt = AV_PIX_FMT_NV12;
  // with intra refresh: NVENC takes gop_size as the refresh period and makes the GOP infinite (FFmpeg nvenc.c);
  // AMF and QSV get an IDR period no stream reaches (the refresh is set below)
  c->gop_size = refresh && !nvenc ? 1000000 : a.gop; c->max_b_frames = 0;
  const int64_t b = (int64_t) (a.bitrate * 1e6);
  c->bit_rate = c->rc_max_rate = c->rc_min_rate = b;
  c->rc_buffer_size = (int) (b / a.fps * a.vbv_frames);   // Apollo: bitrate / framerate (vbv_frames 1)
  if (qsv && !a.qsv_cbr) {
    // Apollo's flags for Quick Sync (video.cpp: CBR_WITH_VBR | NO_RC_BUF_LIMIT): a bit_rate one below rc_max_rate makes
    // it VBR, and both limits on a frame's size work in VBR only - Intel's mfxstructures.h on MaxFrameSize: "used in VBR
    // based bitrate control modes and ignored in others", LowDelayBRC likewise. Until 1.1.1 this was CBR, so neither did
    // anything and frames came out up to 98 KB (reports 7, 9-12).
    c->bit_rate = b - 1;
    c->rc_min_rate = 0;
    c->rc_buffer_size = 0;
  }
  c->flags |= AV_CODEC_FLAG_LOW_DELAY | AV_CODEC_FLAG_CLOSED_GOP;
  c->slices = 1;
  c->color_range = AVCOL_RANGE_MPEG; c->colorspace = AVCOL_SPC_BT709;
  c->color_primaries = AVCOL_PRI_BT709; c->color_trc = AVCOL_TRC_BT709;
  {
    // Intel: a QSV device derived from the encoder's D3D11 device, QSV frames on it (Apollo video.cpp quicksync)
    AVBufferRef *base = hwdev, *qdev = nullptr;
    if (qsv) {
      if (av_hwdevice_ctx_create_derived(&qdev, AV_HWDEVICE_TYPE_QSV, hwdev, 0) < 0) {
        fprintf(stderr, "encoder h264_qsv did not open: no QSV device\n");
        avcodec_free_context(&c);
        return nullptr;
      }
      base = qdev;
    }
    AVBufferRef *frames = av_hwframe_ctx_alloc(base);
    auto *fc = (AVHWFramesContext *) frames->data;
    fc->format = qsv ? AV_PIX_FMT_QSV : AV_PIX_FMT_D3D11; fc->sw_format = AV_PIX_FMT_NV12;
    fc->width = a.width; fc->height = a.height;
    fc->initial_pool_size = 1;                                         // Apollo: a single texture
    if (!qsv)
      ((AVD3D11VAFramesContext *) fc->hwctx)->BindFlags = D3D11_BIND_RENDER_TARGET;  // Apollo: the encoder needs it
    if (av_hwframe_ctx_init(frames) < 0) {
      fprintf(stderr, "encoder %s did not open: no frames\n", name.c_str());
      av_buffer_unref(&frames); av_buffer_unref(&qdev); avcodec_free_context(&c); return nullptr;
    }
    av_buffer_unref(&qdev);
    c->hw_frames_ctx = frames;
  }
  AVDictionary *o = nullptr;
  if (amf) {
    // Apollo video.cpp amdvce H.264 with config.cpp's defaults (usage ultralowlatency, rc vbr_latency,
    // enforce_hrd 0, preanalysis 0, vbaq 1, coder auto; amd_quality set to speed by the profiles)
    av_dict_set(&o, "filler_data", "0", 0);
    av_dict_set(&o, "forced_idr", "1", 0);
    av_dict_set(&o, "latency", "1", 0);
    av_dict_set(&o, "async_depth", "1", 0);
    av_dict_set(&o, a.hevc ? "skip_frame" : "frame_skipping", "0", 0);   // the same thing, renamed in hevc_amf
    // Over USB on, against Apollo: AMD's limits are aims, and at a cut to a new picture its rate control missed them by
    // half: 7 of 720 frames over what the goggles take, up to 73 KB (encoder_size_test.cpp at 24 Mbit/s, this PC's AMF,
    // 2026-12-22; reports 6, 13, 14 say the same). With a first pass over the picture none, for 1 ms more a frame.
    av_dict_set(&o, "preencode", a.strict_size ? "1" : "0", 0);
    av_dict_set(&o, "quality", a.quality.c_str(), 0);   // Apollo option amd_quality (default balanced); the profiles: speed
    av_dict_set(&o, "rc", "vbr_latency", 0);
    av_dict_set(&o, "usage", "ultralowlatency", 0);
    av_dict_set(&o, "vbaq", "1", 0);
    av_dict_set(&o, "enforce_hrd", "0", 0);
    // Parameter sets repeated, so a decoder joining mid-stream can start: h264_amf counts frames between them,
    // hevc_amf only takes where to put them (none / gop / idr).
    if (a.hevc) av_dict_set(&o, "header_insertion_mode", "gop", 0);
    else av_dict_set(&o, "header_spacing", std::to_string(a.gop).c_str(), 0);
    // Intra refresh: the picture coded whole a band at a time - 16x16 macroblocks in H.264 (1920x1088: 120 x 68, all
    // of it in a.gop frames), 64x64 CTBs in H.265 (1920x1088: 30 x 17). FFmpeg 9.0.2's hevc_amf has no option for it;
    // native/ffmpeg-patches/0001 adds "intra_refresh_ctbs" (AMF's HevcIntraRefreshCTBsNumberPerSlot). Without it
    // H.265 had a key frame every second at one frame's size and a still page pulsed with it (the user saw it,
    // 2026-12-21), the same as H.264 did before 0.8.25.
    if (refresh && !a.hevc)
      av_dict_set(&o, "intra_refresh_mb", std::to_string((120 * 68 + a.gop - 1) / a.gop).c_str(), 0);
    // H.265 in whole rows of CTBs (Vibepollo's amf_lifecycle.h hevc_gdr_ctbs_per_slot does the same): with a part of
    // a row per frame AMF put out one 80 KB frame at the end of the first refresh cycle and the picture smeared for
    // ~0.4 s; with whole rows none (measured on a still page, 2026-12-21: 9 or 15 CTBs a frame - a burst at the cycle's
    // end; 30 or 60 - none). Rows per frame so that the whole picture is new within a.gop frames: one row at 1080p
    // (17 rows of 30), the picture refreshed every 17 frames.
    if (refresh && a.hevc) {
      const int ctb_w = (a.width + 63) / 64, ctb_h = (a.height + 63) / 64;
      const int rows = (ctb_h + a.gop - 1) / a.gop;
      av_dict_set(&o, "intra_refresh_ctbs", std::to_string(rows * ctb_w).c_str(), 0);
    }
    // H.264 over USB: the profile DJI's simulator app sends the goggles. Over Wi-Fi HaloOS's receiver feeds the same
    // vc8000d hardware decoder that takes the DJI Neo's H.264, so there it is High with CABAC: measured on this
    // PC's AMF, a moving desktop at 12 Mbit/s, XPSNR 45.5 dB against 42.9 for constrained baseline at the same size
    // (2026-12-21). H.265 has no baseline at all; main is the one every decoder takes.
    av_dict_set(&o, "profile", a.hevc ? "main" : a.high ? "high" : "constrained_baseline", 0);
    if (!a.hevc && a.high) av_dict_set(&o, "coder", "cabac", 0);
    av_dict_set(&o, "max_au_size", std::to_string(a.max_frame_bytes * 8).c_str(), 0);   // in bits
  } else if (qsv) {
    // Apollo video.cpp quicksync H.264 (config.cpp: qsv preset medium)
    av_dict_set(&o, "preset", "medium", 0);
    av_dict_set(&o, "forced_idr", "1", 0);
    av_dict_set(&o, "async_depth", "1", 0);
    av_dict_set(&o, "low_delay_brc", "1", 0);
    av_dict_set(&o, "low_power", a.qsv_low_power ? "1" : "0", 0);
    av_dict_set(&o, "recovery_point_sei", "0", 0);
    av_dict_set(&o, "pic_timing_sei", "0", 0);
    if (!a.hevc) av_dict_set(&o, "max_dec_frame_buffering", "1", 0);   // h264_qsv only
    av_dict_set(&o, "profile", a.hevc ? "main" : a.high ? "high" : "baseline", 0);
    av_dict_set(&o, "max_frame_size", std::to_string(a.max_frame_bytes).c_str(), 0);
    if (refresh) {
      av_dict_set(&o, "int_ref_type", "vertical", 0);
      av_dict_set(&o, "int_ref_cycle_size", std::to_string(a.gop).c_str(), 0);
    }
  } else if (nvenc) {
    // Apollo nvenc/nvenc_base.cpp with nvenc_config.h's defaults: P1, ultra low latency, CBR, zeroReorderDelay,
    // no lookahead, lowDelayKeyFrameScale 1, two pass at quarter resolution, no AQ, no filler
    av_dict_set(&o, "preset", "p1", 0);
    av_dict_set(&o, "tune", "ull", 0);
    av_dict_set(&o, "rc", "cbr", 0);
    av_dict_set(&o, "delay", "0", 0);
    av_dict_set(&o, "zerolatency", "1", 0);
    av_dict_set(&o, "rc-lookahead", "0", 0);
    av_dict_set(&o, "ldkfs", "1", 0);
    av_dict_set(&o, "multipass", "qres", 0);
    av_dict_set(&o, "forced-idr", "1", 0);
    av_dict_set(&o, "cbr_padding", "0", 0);
    av_dict_set(&o, "profile", a.hevc ? "main" : a.high ? "high" : "baseline", 0);
    if (refresh) av_dict_set(&o, "intra-refresh", "1", 0);
  }
  for (auto &kv : a.extra) av_dict_set(&o, kv.first.c_str(), kv.second.c_str(), 0);
  int r = avcodec_open2(c, codec, &o);
  av_dict_free(&o);
  if (r < 0) {
    char e[128];
    av_strerror(r, e, sizeof e);
    fprintf(stderr, "encoder %s%s did not open: %s\n", name.c_str(), refresh ? " with intra refresh" : "", e);
    avcodec_free_context(&c);
    return nullptr;
  }
  return c;
}

// The encoder with intra refresh, or without it (a key frame every GOP) where it does not open with it. Quick Sync has
// more to give up on older graphics: Apollo's fallback option low_power 0 ("Some old/low-end Intel GPUs don't support low
// power encoding"), and last CBR, which is what 1.1.1 ran. `p` keeps what opened, for opening it again.
static AVCodecContext *open_encoder_any(AVBufferRef *hwdev, EncoderParams &p, const std::string &name, bool &refresh) {
  const bool qsv = name.size() > 4 && name.compare(name.size() - 4, 4, "_qsv") == 0;
  for (const int way : {0, 1, 2, 3}) {   // bit 0: without low power, bit 1: CBR
    if (way && !qsv) break;
    p.qsv_low_power = !(way & 1);
    p.qsv_cbr = (way & 2) != 0;
    for (const bool with : {true, false}) {
      if (with && p.gop <= 0) continue;
      if (AVCodecContext *c = open_encoder(hwdev, p, name, with)) { refresh = with; return c; }
    }
  }
  return nullptr;
}
