"""A better size guess: how bulky each video is, adjusted by what earlier conversions and
samples on this server actually produced."""
import logging
import statistics
import time

from .db import Database, FileRow
from .options import ConvertOptions
from .savings import QUALITY_FACTORS, _converted, _family, _ratio

log = logging.getLogger(__name__)

# a middling data rate for each source format, in bits per pixel per second
# (a 1080p H.264 film at 8 Mb/s is about 3.9)
TYPICAL = {"h264": 3.9, "hevc": 2.2, "av1": 1.8, "other": 7.0}
ENOUGH = 3          # fewer results than this say nothing
_BELIEVABLE = (0.02, 3.0)  # new size over old; anything else is a fault, not a lesson
_BULK_POWER = -0.35
_BULK_LIMITS = (0.65, 1.35)


def density(row: FileRow) -> float | None:
    """Bits per pixel per second, or None when the video's details are unknown."""
    pixels = row.width * row.height
    if not (row.size_bytes > 0 and row.duration_s > 0 and pixels > 0):
        return None
    return row.size_bytes * 8 / (row.duration_s * pixels)


def _bulk(value: float, family: str) -> float:
    """Below 1 for a bulky video (it shrinks more than usual), above 1 for a lean one."""
    low, high = _BULK_LIMITS
    return min(high, max(low, (value / TYPICAL[family]) ** _BULK_POWER))


def record(db: Database, source: FileRow | None, options: ConvertOptions, codec: str,
           encoder_id: str, new_size: int, kind: str, job_id: int | None = None) -> None:
    """Remember what one conversion or sample produced. Never raises."""
    try:
        if (source is None or codec == "copy" or new_size <= 0
                or options.quality_value is not None or options.output_bit_depth is not None):
            return
        bits = density(source)
        if bits is None or _family(source.video_codec) == codec:
            return
        low, high = _BELIEVABLE
        if not low <= new_size / source.size_bytes <= high:
            return
        db.add_size_result(
            source_family=_family(source.video_codec), target=codec, speed=options.speed,
            quality=options.quality, chip=int(encoder_id != "cpu"), density=bits,
            ratio=new_size / source.size_bytes, kind=kind, job_id=job_id,
            created_at=time.time())
    except Exception:
        log.exception("could not remember the size of a result")


class Estimator:
    def __init__(self, results: list[dict]):
        self._groups: dict[tuple, list[dict]] = {}
        self._cache: dict[tuple, tuple[float | None, float, float, int]] = {}
        for r in results:
            if r["source_family"] not in TYPICAL or r["quality"] not in QUALITY_FACTORS:
                continue
            for key in self._keys(r["source_family"], r["target"], r["quality"], r["speed"],
                                  bool(r["chip"])):
                self._groups.setdefault(key, []).append(r)

    @staticmethod
    def _keys(family, target, quality, speed, chip) -> list[tuple]:
        """From the closest match to the broadest."""
        return [(family, target, quality, speed, chip), (family, target, quality),
                (family, target)]

    def _model(self, family: str, target: str, speed: str | None, quality: str,
               chip: bool) -> tuple[float | None, float, float, int]:
        ck = (family, target, speed, quality, chip)
        hit = self._cache.get(ck)
        if hit is not None:
            return hit
        used = []
        for key in self._keys(family, target, quality, speed, chip):
            if len(self._groups.get(key, ())) >= ENOUGH:
                used = self._groups[key]
                break
        if used:
            # each result as it would be for a middling video at this quality
            level = statistics.median(
                r["ratio"] / _bulk(r["density"], family)
                * QUALITY_FACTORS[quality] / QUALITY_FACTORS[r["quality"]] for r in used)
            weight = len(used) / (len(used) + 5)
            spread = 0.30 * (1 - weight) + 0.08
            hit = (level, weight, spread, len(used))
        else:
            hit = (None, 0.0, 0.38, 0)
        self._cache[ck] = hit
        return hit

    def file(self, row: FileRow, target: str, speed: str | None, quality: str,
             chip: bool) -> tuple[int, float, int]:
        """(expected bytes, how uncertain as a share, own results used)."""
        current = max(0, int(row.size_bytes))
        if not _converted(row.video_codec, target):
            return current, 0.0, 0
        family = _family(row.video_codec)
        base = _ratio(row.video_codec, target, "fast" if chip else "smallest")
        base *= QUALITY_FACTORS[quality]
        bits = density(row)
        factor = _bulk(bits, family) if bits is not None else 1.0
        ratio = base * factor
        level, weight, spread, count = self._model(family, target, speed, quality, chip)
        if level is not None:
            ratio = weight * level * factor + (1 - weight) * ratio
        return min(int(round(current * ratio)), current), spread, count
