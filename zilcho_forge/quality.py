"""How close a new video looks to its original, measured with VMAF on short samples.

The score is a guide shown to the user. Nothing is decided by it, and a problem while scoring
never fails a conversion.
"""
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .runner import NO_WINDOW, run_ffmpeg

log = logging.getLogger(__name__)

SAMPLE_S = 20
_PLACES = (0.2, 0.5, 0.8)
_ALIGN_S = 2
_OFFSETS = (0, -1, 1, -2, 2, -3, 3)
_VMAF = re.compile(r"VMAF score:\s*([0-9.]+)")
_SSIM = re.compile(r"All:\s*([0-9.]+)")

UNCHANGED = "Picture unchanged"
HDR = "Not scored: HDR video"
UNAVAILABLE = "Not scored: the scoring tool is not installed"
FAILED = "Not scored: the picture could not be compared"


@dataclass(frozen=True)
class Score:
    value: float | None
    note: str  # the rating when there is a score, otherwise why there is none


def tool() -> str:
    return os.environ.get("VMAF_FFMPEG") or "ffmpeg"


def rating(mean: float, lowest: float) -> str:
    if lowest < 70 or mean < 75:
        return "Take a look"
    if mean >= 93:
        return "Excellent"
    return "Good" if mean >= 85 else "Fair"


def samples(duration_s: float) -> list[tuple[float, float]]:
    """(start, length) of the stretches compared; a short video is compared whole."""
    if duration_s <= SAMPLE_S * len(_PLACES):
        return [(0.0, max(1.0, duration_s))]
    return [(round(duration_s * p - SAMPLE_S / 2, 3), float(SAMPLE_S)) for p in _PLACES]


def _graph(offset: int, depth_format: str, last: str, scale: str = "") -> str:
    """Pair frames by their position, not their timestamps (containers round those
    differently). A positive offset drops that many frames from the new video's start,
    a negative one from the original's."""
    chain = []
    for n, (label, skip) in enumerate((("d", max(0, offset)), ("r", max(0, -offset)))):
        chain.append(f"[{n}:V:0]trim=start_frame={skip},settb=1/1000,setpts=N*40,"
                     f"{scale}format={depth_format}[{label}]")
    return ";".join([*chain, f"[d][r]{last}"])


def _command(new: Path, original: Path, start: float, seconds: float, graph: str) -> list[str]:
    cmd = [tool(), "-hide_banner", "-nostdin", "-nostats", "-v", "info", "-progress", "pipe:1"]
    for path in (new, original):
        cmd += ["-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(path)]
    return cmd + ["-lavfi", graph, "-an", "-sn", "-f", "null", "-"]


def best_offset(new: Path, original: Path, start: float, should_cancel=None) -> int | None:
    """Which small frame shift lines the two videos up, or None if they cannot be compared."""
    found: dict[int, float] = {}
    for offset in _OFFSETS:
        graph = _graph(offset, "yuv420p", "ssim=shortest=1:repeatlast=0", "scale=480:-2,")
        done = run_ffmpeg(_command(new, original, start, _ALIGN_S, graph), 0,
                          should_cancel=should_cancel, timeout=300)
        match = _SSIM.findall(done.stderr)
        if done.cancelled or done.returncode != 0 or not match:
            return None
        found[offset] = float(match[-1])
    return max(found, key=found.get)  # ties keep the earlier, smaller shift


def measure(new: Path, original: Path, duration_s: float, bit_depth: int, threads: int,
            on_progress=None, should_cancel=None) -> list[float] | None:
    """One VMAF figure per sample, or None when any of them could not be measured."""
    todo = samples(duration_s)
    depth_format = "yuv420p10le" if bit_depth > 8 else "yuv420p"
    values = []
    for n, (start, seconds) in enumerate(todo):
        offset = best_offset(new, original, start, should_cancel)
        if offset is None:
            return None
        graph = _graph(offset, depth_format,
                       f"libvmaf=n_threads={max(1, threads)}:shortest=1:repeatlast=0")
        report = None
        if on_progress:
            report = lambda frac, n=n: on_progress((n + frac) / len(todo))  # noqa: E731
        done = run_ffmpeg(_command(new, original, start, seconds, graph), seconds, report,
                          should_cancel, timeout=1800)
        match = _VMAF.findall(done.stderr)
        if done.cancelled or done.returncode != 0 or not match:
            log.info("scoring failed: %s", done.stderr[-500:])
            return None
        values.append(float(match[-1]))
    return values


def _tool_works() -> bool:
    try:
        r = subprocess.run([tool(), "-hide_banner", "-filters"], capture_output=True, text=True,
                           timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and " libvmaf " in r.stdout


def score_new_video(original: Path, new: Path, info, codec: str, threads: int,
                    on_progress=None, should_cancel=None) -> Score:
    """`info` describes the original. Never raises."""
    if codec == "copy":
        return Score(None, UNCHANGED)
    if info.hdr or info.dolby_vision:
        return Score(None, HDR)
    try:
        if not _tool_works():
            return Score(None, UNAVAILABLE)
        values = measure(new, original, info.duration_s, info.bit_depth, threads,
                         on_progress, should_cancel)
    except Exception:
        log.exception("could not score %s", original)
        values = None
    if not values:
        return Score(None, FAILED)
    mean = sum(values) / len(values)
    return Score(round(mean, 1), rating(mean, min(values)))
