"""ffprobe wrapper: turns a media file into a MediaInfo."""
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .langs import norm_lang


# Tag written on each track Forge adds: "adjusted" for the extra sound track, or the checksum
# of the subtitle file that was packed in.
FORGE_TAG = "FORGE_TRACK"


class ProbeError(Exception):
    """The file could not be probed or is not usable video."""


@dataclass(frozen=True)
class Track:
    """One audio or subtitle stream; `index` is ffmpeg's stream number in the file."""
    index: int
    kind: str  # "audio" or "subtitle"
    language: str  # ISO 639-2, "und" when unknown
    codec: str
    channels: int
    forced: bool
    default: bool
    title: str
    forge: str = ""  # set on tracks Forge added itself (see tracks.FORGE_TAG)


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    size_bytes: int
    duration_s: float
    video_codec: str
    width: int
    height: int
    bit_depth: int
    hdr: bool
    dolby_vision: bool
    audio_tracks: int
    subtitle_tracks: int
    nlink: int
    dv_profile: int | None = None
    dv_bl_compat_id: int | None = None
    tracks: tuple[Track, ...] = ()


def _bit_depth(stream: dict) -> int:
    raw = stream.get("bits_per_raw_sample")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    pix = stream.get("pix_fmt", "")
    for depth in (12, 10):
        if f"p{depth}" in pix:
            return depth
    return 8


def _track(stream: dict) -> Track:
    tags = {str(k).lower(): v for k, v in (stream.get("tags") or {}).items()}
    flags = stream.get("disposition") or {}
    return Track(
        index=int(stream["index"]),
        kind=stream["codec_type"],
        language=norm_lang(str(tags.get("language") or "")),
        codec=str(stream.get("codec_name") or ""),
        channels=int(stream.get("channels") or 0),
        forced=bool(flags.get("forced")),
        default=bool(flags.get("default")),
        title=str(tags.get("title") or ""),
        forge=str(tags.get(FORGE_TAG.lower()) or ""),
    )


def _parse(data, path: Path, size: int, nlink: int) -> MediaInfo:
    """Build a MediaInfo from ffprobe JSON; raises ProbeError on bad data."""
    try:
        return _parse_unchecked(data, path, size, nlink)
    except ProbeError:
        raise
    except (TypeError, ValueError, AttributeError, KeyError) as e:
        raise ProbeError(f"unexpected ffprobe output for {path}: {e}") from e


def _parse_unchecked(data, path: Path, size: int, nlink: int) -> MediaInfo:
    if not isinstance(data, dict):
        raise ProbeError(f"bad ffprobe output for {path}")
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise ProbeError(f"no video stream in {path}")
    duration = float((data.get("format") or {}).get("duration") or 0)
    side = video.get("side_data_list") or []
    dovi_rec = next((d for d in side
                     if "DOVI configuration record" in (d.get("side_data_type") or "")), None)
    dovi = dovi_rec is not None

    def _opt_int(key):
        try:
            return int(dovi_rec[key]) if dovi_rec and dovi_rec.get(key) is not None else None
        except (TypeError, ValueError):
            return None
    return MediaInfo(
        path=path,
        size_bytes=size,
        duration_s=duration,
        video_codec=video.get("codec_name", ""),
        width=int(video.get("width", 0)),
        height=int(video.get("height", 0)),
        bit_depth=_bit_depth(video),
        hdr=video.get("color_transfer") in ("smpte2084", "arib-std-b67"),
        dolby_vision=dovi,
        audio_tracks=sum(1 for s in streams if s.get("codec_type") == "audio"),
        subtitle_tracks=sum(1 for s in streams if s.get("codec_type") == "subtitle"),
        nlink=nlink,
        dv_profile=_opt_int("dv_profile"),
        dv_bl_compat_id=_opt_int("dv_bl_signal_compatibility_id"),
        tracks=tuple(_track(s) for s in streams
                     if s.get("codec_type") in ("audio", "subtitle")),
    )


def probe(path: Path) -> MediaInfo:
    path = Path(path)
    try:
        st = os.stat(path)
    except OSError as e:
        raise ProbeError(f"cannot stat {path}: {e}") from e
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_streams", "-show_format", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
        )
    except subprocess.TimeoutExpired as e:
        raise ProbeError(f"ffprobe timed out for {path}") from e
    except OSError as e:
        raise ProbeError(f"cannot run ffprobe: {e}") from e
    if proc.returncode != 0:
        raise ProbeError(f"ffprobe failed for {path}: {proc.stderr.strip()}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise ProbeError(f"bad ffprobe output for {path}") from e
    return _parse(data, path, st.st_size, st.st_nlink)
