#!/bin/bash
set -euo pipefail
trap 'status=$?; if [ "$status" -ne 0 ]; then for log in /release-sources/build/*.log; do [ -f "$log" ] && echo "=== $log ===" && tail -n 50 "$log"; done; fi; exit "$status"' EXIT

PREFIX=/opt/zilcho-ffmpeg
JOBS=$(nproc)
export PKG_CONFIG_PATH="${PREFIX}/lib/pkgconfig:${PREFIX}/lib/$(dpkg-architecture -qDEB_HOST_MULTIARCH)/pkgconfig:${PKG_CONFIG_PATH:-}"
export LD_LIBRARY_PATH="${PREFIX}/lib:${PREFIX}/lib/$(dpkg-architecture -qDEB_HOST_MULTIARCH):${LD_LIBRARY_PATH:-}"

mkdir -p /release-sources/native /release-sources/build /release-sources/notices /native-work
python /build/fetch_native_sources.py /build/native-lock.json /release-sources/native /native-work
cp /build/build-ffmpeg.sh /build/native-lock.json /release-sources/build/
dpkg-query -W > /release-sources/build/builder-debian-packages.txt

# 1. Verify official FFmpeg release signature against FFmpeg's signing key.
mkdir -m 700 /native-work/gpg
export GNUPGHOME=/native-work/gpg
gpg --batch --import /release-sources/native/ffmpeg-devel.asc
fingerprint=$(gpg --batch --with-colons --fingerprint | awk -F: '$1=="fpr" {print $10; exit}')
test "$fingerprint" = "FCF986EA15E6E293A5644F10B4322F04D67658D8"
gpg --batch --verify \
    /release-sources/native/ffmpeg-8.1.3.tar.xz.asc \
    /release-sources/native/ffmpeg-8.1.3.tar.xz \
    2>&1 | tee /release-sources/build/ffmpeg-signature.log

# 2. Install nv-codec-headers (MIT; header-only interface for NVIDIA NVENC/NVDEC).
cd /native-work/nv-codec-headers-12.2.72.0
make PREFIX="${PREFIX}" install > /release-sources/build/nv-codec-headers-build.log 2>&1
mkdir -p /release-sources/notices/nv-codec-headers
head -n 30 include/ffnvcodec/nvEncodeAPI.h > /release-sources/notices/nv-codec-headers/LICENSE-HEADER.txt

# 3. Build libvmaf (BSD-2-Clause + Patent) with built-in VMAF models.
cd /native-work/vmaf-3.0.0/libvmaf
meson setup build \
    --prefix="${PREFIX}" \
    --libdir=lib \
    --buildtype=release \
    -Ddefault_library=shared \
    -Denable_tests=false \
    -Denable_docs=false \
    -Denable_float=true \
    -Dbuilt_in_models=true \
    > /release-sources/build/vmaf-configure.log 2>&1
ninja -C build -j"${JOBS}" > /release-sources/build/vmaf-build.log 2>&1
ninja -C build install >> /release-sources/build/vmaf-build.log 2>&1
mkdir -p /release-sources/notices/vmaf
cp /native-work/vmaf-3.0.0/LICENSE /release-sources/notices/vmaf/LICENSE

# 4. Build one clean GPLv3 FFmpeg (no --enable-nonfree, no libfdk-aac, VMAF built in).
cd /native-work/ffmpeg-8.1.3
./configure \
    --prefix="${PREFIX}" \
    --extra-version=Zilcho \
    --disable-doc \
    --disable-debug \
    --disable-ffplay \
    --disable-static \
    --enable-shared \
    --enable-gpl \
    --enable-version3 \
    --enable-libdrm \
    --enable-vaapi \
    --enable-libvpl \
    --enable-ffnvcodec \
    --enable-nvdec \
    --enable-nvenc \
    --enable-cuvid \
    --enable-libx264 \
    --enable-libx265 \
    --enable-libsvtav1 \
    --enable-libdav1d \
    --enable-libvmaf \
    --enable-libzimg \
    --enable-libass \
    --enable-libfreetype \
    --enable-libfribidi \
    --enable-libfontconfig \
    --enable-libharfbuzz \
    --enable-libopus \
    --enable-libmp3lame \
    --enable-libvorbis \
    --enable-libvpx \
    --enable-libwebp \
    --enable-libxml2 \
    2>&1 | tee /release-sources/build/ffmpeg-configure.log
make -j"${JOBS}" > /release-sources/build/ffmpeg-build.log 2>&1
make install >> /release-sources/build/ffmpeg-build.log 2>&1
cp ffbuild/config.log config.h config_components.h /release-sources/build/
mkdir -p /release-sources/notices/ffmpeg
cp LICENSE.md COPYING.GPLv3 COPYING.LGPLv2.1 COPYING.LGPLv3 /release-sources/notices/ffmpeg/

# Sanity check: ensure libfdk_aac is NOT present and required features ARE present.
"${PREFIX}/bin/ffmpeg" -version > /release-sources/build/ffmpeg-version.txt
"${PREFIX}/bin/ffmpeg" -L > /release-sources/build/ffmpeg-license.txt
"${PREFIX}/bin/ffmpeg" -hide_banner -filters > /tmp/ffmpeg-filters.txt
"${PREFIX}/bin/ffmpeg" -hide_banner -encoders > /tmp/ffmpeg-encoders.txt
! grep -qi "fdk" /release-sources/build/ffmpeg-version.txt
grep -q " libvmaf " /tmp/ffmpeg-filters.txt
for enc in libx264 libx265 libsvtav1 h264_qsv hevc_qsv av1_qsv h264_vaapi hevc_vaapi av1_vaapi h264_nvenc hevc_nvenc av1_nvenc aac; do
    grep -qw "${enc}" /tmp/ffmpeg-encoders.txt
done
rm -f /tmp/ffmpeg-filters.txt /tmp/ffmpeg-encoders.txt
