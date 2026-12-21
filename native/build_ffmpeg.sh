#!/bin/bash
# A small FFmpeg for gcast_capture: only the hardware H.264 and H.265 encoders (AMD AMF, NVIDIA NVENC, Intel QSV)
# and the D3D11 / QSV hardware contexts; no decoders, muxers, filters or external codec libraries. MSYS2 UCRT64.
# H.265 is for the Wi-Fi route only (HaloOS's fpvOS receiver takes both); DJI's Virtual Flight over USB is H.264.
# The hevc parser is enabled only to link: the H.265 encoders select "hevcparse", whose parse.c calls
# ff_hevc_decode_nal_sei, but "hevcparse" itself does not select hevc_sei (configure n9.0.2, lines 3096 and 3671); the
# hevc parser selects both, so enabling it brings the missing object in. Nothing in gcast_capture parses H.265.
#   C:\msys64\usr\bin\bash -lc /c/code/goggles-cast/native/build_ffmpeg.sh      (source: C:\build\ffmpeg-min, n9.0.2,
#   the patches go in with MSYS2's patch: pacman -S patch)
set -e
export PATH=/ucrt64/bin:$PATH
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=/c/build/ffmpeg-min
OUT=/c/build/ffmpeg-min-install
cd "$SRC"
# Our patches (native/ffmpeg-patches), each applied once: 0001 gives hevc_amf the intra refresh AMF has
# (HevcIntraRefreshCTBsNumberPerSlot) and FFmpeg 9.0.2 leaves out; without it H.265 over AMF needs a key frame every
# GOP, which pulses the picture once a second.
for p in "$HERE"/ffmpeg-patches/*.patch; do
  patch -p1 -R --dry-run -s -f < "$p" >/dev/null 2>&1 || patch -p1 -N < "$p"
done
./configure --prefix="$OUT" --target-os=mingw32 --arch=x86_64 --enable-shared --disable-static \
  --disable-everything --disable-programs --disable-doc --disable-network --disable-autodetect \
  --disable-avdevice --disable-avformat --disable-avfilter --disable-swscale --disable-swresample \
  --enable-d3d11va --enable-amf --enable-ffnvcodec --enable-nvenc --enable-libvpl \
  --enable-encoder=h264_amf,h264_nvenc,h264_qsv,hevc_amf,hevc_nvenc,hevc_qsv \
  --enable-parser=hevc \
  --extra-ldflags=-static-libgcc
make -j"$(nproc)"
make install
ls -la "$OUT/bin"
