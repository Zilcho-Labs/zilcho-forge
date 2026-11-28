"""Potential-savings estimate for a folder of probed files."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .db import FileRow

Mode = Literal["fast", "smallest"]

# Output size / input size, keyed by (source_family, target, mode).
# NOTE: these ratios are rough estimates. The builder tunes them from real clips;
# keep them in this one table. Source families: h264, hevc, av1, other
# (mpeg2video, vc1, mpeg4, msmpeg4, wmv*, and anything unknown).
# Same family as target is handled in _ratio (1.0, unchanged), not here.
# For an av1 target, mode "fast" is treated like "smallest" (same values).
RATIOS: dict[tuple[str, str, str], float] = {
    ("h264", "hevc", "smallest"): 0.55,
    ("h264", "hevc", "fast"): 0.70,
    ("other", "hevc", "smallest"): 0.40,
    ("other", "hevc", "fast"): 0.50,
    ("hevc", "h264", "smallest"): 1.4,
    ("hevc", "h264", "fast"): 1.3,
    ("other", "h264", "smallest"): 0.85,
    ("other", "h264", "fast"): 0.85,
    ("h264", "av1", "smallest"): 0.45,
    ("h264", "av1", "fast"): 0.45,
    ("hevc", "av1", "smallest"): 0.80,
    ("hevc", "av1", "fast"): 0.80,
    ("other", "av1", "smallest"): 0.35,
    ("other", "av1", "fast"): 0.35,
}

# Rough effect of each quality step on the size of a converted file.
QUALITY_FACTORS = {"smallest": 0.75, "smaller": 0.87, "balanced": 1.0, "better": 1.15,
                   "best": 1.3}

_ALIASES = {"h265": "hevc", "x265": "hevc", "avc": "h264", "x264": "h264", "avc1": "h264"}


@dataclass(frozen=True)
class Savings:
    current_bytes: int
    estimated_bytes: int
    saved_bytes: int
    low_saved: int = 0      # the range the saving is likely to fall in
    high_saved: int = 0
    based_on: int = 0       # own results behind the figure; 0 means general guesses
    sampled: bool = False   # includes the figure from a sample


def _family(codec: str) -> str:
    c = _ALIASES.get((codec or "").lower(), (codec or "").lower())
    return c if c in ("h264", "hevc", "av1") else "other"


def _ratio(source: str, target: str, mode: str) -> float:
    target = _ALIASES.get(target.lower(), target.lower())
    if target == "copy":
        return 1.0
    fam = _family(source)
    if fam == target:
        return 1.0
    return RATIOS.get((fam, target, mode), 1.0)


def _converted(source: str, target: str) -> bool:
    """True when the picture really is re-made (so the quality choice changes the size)."""
    target = _ALIASES.get(target.lower(), target.lower())
    return target != "copy" and _family(source) != target


def estimate_size(row: FileRow, target_codec: str, mode: Mode,
                  quality: str = "balanced") -> int:
    """Estimated output bytes; never larger than the current size."""
    current = max(0, int(row.size_bytes))
    ratio = _ratio(row.video_codec, target_codec, mode)
    if _converted(row.video_codec, target_codec):
        ratio *= QUALITY_FACTORS[quality]
    return min(int(round(current * ratio)), current)


def savings_for_folder(rows: list[FileRow], target_codec: str, mode: Mode,
                       quality: str = "balanced", estimator=None, speed: str | None = None,
                       sample_lookup=None) -> Savings:
    """With an `estimator` (see estimate.py) the figure follows each video and earlier
    results; `sample_lookup` gives a sampled size for a file, or None."""
    current = estimated = low = high = based_on = 0
    sampled = False
    target = _ALIASES.get(target_codec.lower(), target_codec.lower())
    for r in rows:
        size = max(0, int(r.size_bytes))
        current += size
        if r.state == "failed":
            estimated += size
            continue
        found = sample_lookup(r) if sample_lookup else None
        if found is not None:
            sampled = True
            estimated += found
            low += max(0, size - found)
            high += max(0, size - found)
        elif estimator is None:
            guess = estimate_size(r, target_codec, mode, quality)
            estimated += guess
            low += size - guess
            high += size - guess
        else:
            guess, spread, used = estimator.file(r, target, speed, quality, mode == "fast")
            based_on = max(based_on, used)
            estimated += guess
            low += max(0, size - min(size, round(guess * (1 + spread))))
            high += max(0, size - round(guess * (1 - spread)))
    saved = max(0, current - estimated)
    return Savings(current, estimated, saved, min(low, saved), max(high, saved), based_on,
                   sampled)
