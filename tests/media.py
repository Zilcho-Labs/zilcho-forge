"""Helpers that build tiny fake media files with ffmpeg (silent audio only)."""
import subprocess
from pathlib import Path

_ENCODERS = {"h264": "libx264", "hevc": "libx265", "vp9": "libvpx-vp9", "mpeg4": "mpeg4"}


def make_video(path, codec="h264", seconds=2, audio=True, subs=False, hdr=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=10:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r=8000:cl=mono:d={seconds}"]
    if subs:
        srt = path.with_name(path.name + ".tmp.srt")
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
        cmd += ["-i", str(srt)]
    if hdr:
        codec = "hevc"
        cmd += ["-vf", "setparams=color_trc=smpte2084:colorspace=bt2020nc:color_primaries=bt2020",
                "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
                "-color_primaries", "bt2020"]
    cmd += ["-c:v", _ENCODERS.get(codec, codec),
            "-pix_fmt", "yuv420p10le" if hdr else "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac"]
    if subs:
        cmd += ["-c:s", "srt"]
    cmd += ["-t", str(seconds), str(path)]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    finally:
        if subs:
            srt.unlink(missing_ok=True)
    return path


def make_multitrack(path, seconds=2):
    """A clip with two silent audio tracks (eng default, jpn titled) and one forced eng srt track."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    srt = path.with_name(path.name + ".tmp.srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    silence = f"anullsrc=r=8000:cl=mono:d={seconds}"
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=10:duration={seconds}",
           "-f", "lavfi", "-i", silence, "-f", "lavfi", "-i", silence, "-i", str(srt),
           "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "srt",
           "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn",
           "-metadata:s:a:1", "title=Original", "-metadata:s:s:0", "language=eng",
           "-disposition:a:0", "default", "-disposition:a:1", "0",
           "-disposition:s:0", "forced", "-t", str(seconds), str(path)]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    finally:
        srt.unlink(missing_ok=True)
    return path
