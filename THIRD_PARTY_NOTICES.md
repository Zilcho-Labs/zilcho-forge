# Third-party notices and acknowledgements

Zilcho Forge Media is developed by Zilcho Labs and licensed under the GNU General Public License
version 3 or later (GPL-3.0-or-later); see `LICENSE`. That licence does not replace any
third-party licence. Upstream authors retain their copyright and credit.

## Primary components in the container image

| Component / author | Purpose | Licence |
|---|---|---|
| FFmpeg 8.1.3 / FFmpeg contributors | Video/audio inspection, conversion and playback verification (built cleanly from verified official source without non-free components or `libfdk-aac`) | GPL-3.0-or-later (configured with `--enable-gpl --enable-version3`) |
| VMAF 3.0.0 / Netflix, Inc. and contributors | Picture quality scoring (`libvmaf` filter with built-in models) | BSD-2-Clause + Patent |
| nv-codec-headers 12.2.72.0 / FFmpeg & VideoLAN contributors | Header-only interface for NVIDIA NVENC/NVDEC | MIT |
| x264 / VideoLAN and x264 contributors | Software H.264 video encoding (`libx264`) | GPL-2.0-or-later |
| x265 / MulticoreWare, Inc. and x265 contributors | Software H.265/HEVC video encoding (`libx265`) | GPL-2.0-or-later |
| SVT-AV1 / Alliance for Open Media & Intel contributors | Software AV1 video encoding (`libsvtav1`) | BSD-3-Clause-Clear |
| dav1d / VideoLAN and dav1d contributors | AV1 video decoding (`libdav1d`) | BSD-2-Clause |
| Intel Media Driver (`intel-media-va-driver-non-free`) & oneVPL (`libvpl2`, `libmfx-gen1.2`) / Intel Corporation | Hardware-accelerated video decoding and encoding on Intel graphics (Debian `non-free` component due to precompiled GPU shader kernels; distributed under Intel's MIT/BSD notices) | MIT (Expat) / BSD-3-Clause |
| Mesa VA-API drivers (`mesa-va-drivers`) & `libva` / Mesa & freedesktop.org contributors | Hardware video acceleration on AMD and Linux VA-API devices | MIT / BSD / Apache-2.0 |
| FastAPI / Sebastián Ramírez and contributors | Web API framework | MIT |
| Uvicorn / Encode OSS Ltd and contributors | ASGI web server | BSD-3-Clause |
| Pydantic / Samuel Colvin and contributors | Request validation | MIT |
| Apprise / Chris Caron and contributors | Optional notification delivery | BSD-2-Clause |
| Segno / Lars Heuer and contributors | Two-step authenticator QR code generation | BSD-3-Clause |
| certifi / Kenneth Reitz and contributors | Root certificate bundle (unmodified) | MPL-2.0 |
| Python 3.12 & Debian 13 (Trixie) runtime packages | Language runtime and system libraries | PSF-2.0, GPL, LGPL, MIT, BSD, Apache-2.0, Zlib |

## Notices inside the container

Each Docker build runs `tools/collect_licenses.py`, saving available Python package licences and
metadata, Debian `/usr/share/doc/*/copyright` files, `/usr/share/common-licenses/`, and the exact
FFmpeg build configuration and licence texts under `/usr/share/zilcho-forge/`.

## Corresponding source (GPL-3.0)

Public container releases of Zilcho Forge Media include GPL-3.0-licensed binaries (including
Zilcho Forge Media itself, FFmpeg, x264, x265, and Debian system utilities). Public releases
provide matching corresponding source archives, build scripts, and licence notices alongside each
release at `https://github.com/Zilcho-Labs/zilcho-forge/releases`.

## Independence and media rights

Thanks to all upstream maintainers and contributors. Attribution does not imply endorsement by or
affiliation with FFmpeg, VideoLAN, Netflix, Intel, AMD, NVIDIA, Jellyfin, Emby, Plex, Sonarr,
Radarr, or Unraid. Software licences do not grant third-party format patent rights or rights to
distribute user media files.
