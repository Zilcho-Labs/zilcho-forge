FROM python:3.12-slim-trixie AS ffmpeg-builder

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential \
        pkg-config \
        nasm \
        yasm \
        meson \
        ninja-build \
        xxd \
        gnupg \
        ca-certificates \
        xz-utils \
        libdrm-dev \
        libva-dev \
        libvpl-dev \
        libx264-dev \
        libx265-dev \
        libsvtav1enc-dev \
        libdav1d-dev \
        libzimg-dev \
        libass-dev \
        libfreetype-dev \
        libfribidi-dev \
        libfontconfig-dev \
        libharfbuzz-dev \
        libopus-dev \
        libmp3lame-dev \
        libvorbis-dev \
        libvpx-dev \
        libwebp-dev \
        libxml2-dev \
    && rm -rf /var/lib/apt/lists/*

COPY tools/fetch_native_sources.py /build/fetch_native_sources.py
COPY third_party/native-lock.json /build/native-lock.json
COPY docker/build-ffmpeg.sh /build/build-ffmpeg.sh
RUN sed -i 's/\r$//' /build/build-ffmpeg.sh && bash /build/build-ffmpeg.sh

FROM python:3.12-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CONFIG_DIR=/config \
    TEMP_DIR=/temp \
    LIBRARY_ROOTS=/media \
    REVIEW_DIR=/review \
    REVIEW_REQUIRE_MOUNT=1 \
    MAX_JOBS=1 \
    THREADS=0 \
    LIBVA_MESSAGING_LEVEL=1 \
    PORT=8787 \
    PATH="/opt/zilcho-ffmpeg/bin:${PATH}"

# Runtime libraries for our controlled GPLv3 FFmpeg build (no libfdk-aac, VMAF built in)
# plus Intel/AMD hardware video acceleration packages.
# The Debian non-free component provides intel-media-va-driver-non-free (MIT-licensed driver
# with Intel's precompiled GPU shader kernels for full Intel QuickSync/VAAPI support).
RUN sed -i 's/^Components: main$/Components: main non-free non-free-firmware/' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        intel-media-va-driver-non-free \
        libmfx-gen1.2 \
        libvpl2 \
        libva2 \
        libva-drm2 \
        libdrm2 \
        mesa-va-drivers \
        vainfo \
        libx264-164 \
        libx265-215 \
        libsvtav1enc2 \
        libdav1d7 \
        libzimg2 \
        libass9 \
        libopus0 \
        libmp3lame0 \
        libvorbis0a \
        libvorbisenc2 \
        libvpx9 \
        libwebp7 \
        libwebpmux3 \
        libxml2 \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ffmpeg-builder /opt/zilcho-ffmpeg /opt/zilcho-ffmpeg
RUN echo "/opt/zilcho-ffmpeg/lib" > /etc/ld.so.conf.d/zilcho-ffmpeg.conf \
    && ldconfig \
    && ln -s /opt/zilcho-ffmpeg/bin/ffmpeg /usr/local/bin/ffmpeg \
    && ln -s /opt/zilcho-ffmpeg/bin/ffprobe /usr/local/bin/ffprobe

RUN mkdir -p /review

WORKDIR /app
COPY pyproject.toml README.md LICENSE THIRD_PARTY_NOTICES.md ./
COPY zilcho_forge ./zilcho_forge
RUN pip install --no-cache-dir .

COPY LICENSE THIRD_PARTY_NOTICES.md /usr/share/zilcho-forge/
COPY --from=ffmpeg-builder /release-sources/build /usr/share/zilcho-forge/native-build
COPY --from=ffmpeg-builder /release-sources/notices /usr/share/zilcho-forge/native-notices
COPY tools/collect_licenses.py /usr/local/lib/zilcho-forge-collect-licenses.py
RUN python /usr/local/lib/zilcho-forge-collect-licenses.py /usr/share/zilcho-forge/dependencies

LABEL org.opencontainers.image.title="Zilcho Forge Media" \
      org.opencontainers.image.vendor="Zilcho Labs" \
      org.opencontainers.image.source="https://github.com/Zilcho-Labs/zilcho-forge" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

EXPOSE 8787
VOLUME ["/config"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8787'), timeout=3)"

CMD ["python", "-m", "zilcho_forge"]
