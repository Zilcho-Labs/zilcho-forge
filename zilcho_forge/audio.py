"""Audio loudness analysis and background Quiet Audio library scanner.

Samples short clips spread across the middle of a video using FFmpeg's EBU R128
`loudnorm` filter (audio-only, no video decoding) and takes the median loudness
so a single loud action scene does not hide a quiet mix.
"""
import json
import logging
import math
import re
import statistics
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .db import Database, FileRow
from .runner import NO_WINDOW

log = logging.getLogger(__name__)

SAMPLE_S = 15.0
PLACES = (0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90)
WHOLE_UNDER_S = 90.0
QUIET_THRESHOLD_LUFS = -20.0
TARGET_LUFS = -16.0
MIN_GAIN_DB = 2.0
MAX_GAIN_DB = 16.0
WIDE_SPREAD_LU = 15.0
PEAK_HEADROOM_LIMIT_DB = 2.0
SILENCE_LUFS = -60.0
SCAN_LIMIT = 500

QUIET = "quiet"
OK = "ok"
NO_AUDIO = "no_audio"

_JSON_BLOCK = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


@dataclass(frozen=True)
class LoudnessReport:
    """Measured loudness across sampled clips of one audio track."""
    lufs: float
    true_peak: float | None
    clips_checked: int
    quiet: bool
    recommended_gain_db: float
    spread_lu: float = 0.0
    needs_leveling: bool = False


def sample_spans(duration_s: float) -> list[tuple[float, float]]:
    """Return (start_s, length_s) spans spread across the middle of a video."""
    if duration_s <= 0:
        return [(0.0, SAMPLE_S)]
    if duration_s < WHOLE_UNDER_S:
        return [(0.0, round(duration_s, 3))]
    spans: list[tuple[float, float]] = []
    for place in PLACES:
        start = round(duration_s * place, 3)
        remaining = duration_s - start
        if remaining < 2.0:
            continue
        spans.append((start, round(min(SAMPLE_S, remaining), 3)))
    return spans or [(0.0, round(min(SAMPLE_S, duration_s), 3))]


def _parse_float(value) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def parse_loudnorm_json(stderr: str) -> tuple[float | None, float | None]:
    """Extract (input_i, input_tp) from FFmpeg loudnorm JSON output."""
    if not stderr:
        return None, None
    matches = _JSON_BLOCK.findall(stderr)
    if not matches:
        return None, None
    try:
        data = json.loads(matches[-1])
    except ValueError:
        return None, None
    return _parse_float(data.get("input_i")), _parse_float(data.get("input_tp"))


def recommend_gain(
    lufs: float,
    threshold: float = QUIET_THRESHOLD_LUFS,
    target: float = TARGET_LUFS,
    max_gain: float = MAX_GAIN_DB,
) -> float:
    """Return dB boost needed for `lufs`, or 0.0 when already normal or silent."""
    if not math.isfinite(lufs) or lufs <= SILENCE_LUFS or lufs >= threshold:
        return 0.0
    gain = target - lufs
    if gain < MIN_GAIN_DB:
        return 0.0
    return round(min(max_gain, gain), 1)


def format_db(gain_db: float) -> str:
    """Format a gain value cleanly (e.g. 6.0 -> '6', 7.5 -> '7.5')."""
    rounded = round(float(gain_db), 1)
    return str(int(rounded)) if rounded == int(rounded) else f"{rounded:.1f}"


def format_audio_note(
    report: LoudnessReport | None,
    applied_gain_db: float | None = None,
    *,
    leveled: bool = False,
    skipped_rewrite: bool = False,
) -> str:
    """Plain-language summary for History and Try First."""
    if report is None:
        return ""
    lufs_str = f"{report.lufs:.1f} LUFS"
    if applied_gain_db and applied_gain_db > 0:
        suffix = " + evened out" if leveled else ""
        return f"Audio: {lufs_str} → boosted +{format_db(applied_gain_db)} dB{suffix}"
    if leveled:
        return f"Audio: {lufs_str} → evened out"
    if skipped_rewrite:
        return f"Audio: {lufs_str} · OK (volume already fine, file left untouched)"
    return f"Audio: {lufs_str} · OK"


def measure_clip(
    path: Path,
    track_index: int | None,
    start: float,
    seconds: float,
    threads: int = 2,
    timeout: int = 60,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[float | None, float | None]:
    """Run one audio-only FFmpeg loudnorm measurement pass on a clip."""
    if should_cancel and should_cancel():
        return None, None
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-v", "info",
        "-threads", str(max(1, min(int(threads or 2), 4))),
    ]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if seconds > 0:
        cmd += ["-t", f"{seconds:.3f}"]
    stream_spec = f"0:{track_index}" if track_index is not None else "0:a:0"
    cmd += [
        "-vn", "-sn", "-dn",
        "-map", stream_spec,
        "-af", f"loudnorm=I={int(TARGET_LUFS)}:TP=-1.5:LRA=11:print_format=json",
        "-f", "null", "-",
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
        )
    except OSError:
        return None, None

    deadline = time.monotonic() + timeout
    stderr_chunks: list[str] = []
    try:
        while proc.poll() is None:
            if should_cancel and should_cancel():
                proc.kill()
                proc.wait(timeout=5)
                return None, None
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait(timeout=5)
                return None, None
            time.sleep(0.05)
        if proc.stderr is not None:
            stderr_chunks.append(proc.stderr.read())
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        return None, None
    finally:
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass

    if proc.returncode != 0:
        return None, None
    return parse_loudnorm_json("".join(stderr_chunks))


def analyze_loudness(
    path: Path,
    duration_s: float,
    track_index: int | None = None,
    threads: int = 2,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    measure=measure_clip,
) -> LoudnessReport | None:
    """Sample clips spread across `path` and return a LoudnessReport (or None)."""
    spans = sample_spans(duration_s)
    lufs_values: list[float] = []
    peak_values: list[float] = []
    total = len(spans)
    for idx, (start, length) in enumerate(spans):
        if should_cancel and should_cancel():
            return None
        lufs, tp = measure(Path(path), track_index, start, length, threads,
                           should_cancel=should_cancel)
        if should_cancel and should_cancel():
            return None
        if lufs is not None and math.isfinite(lufs) and lufs > SILENCE_LUFS:
            lufs_values.append(lufs)
            if tp is not None and math.isfinite(tp):
                peak_values.append(tp)
        if on_progress is not None and total > 0:
            on_progress((idx + 1) / total)
    if not lufs_values:
        return None
    med_lufs = round(statistics.median(lufs_values), 1)
    max_peak = round(max(peak_values), 1) if peak_values else None
    gain = recommend_gain(med_lufs)
    spread = round(max(lufs_values) - min(lufs_values), 1) if len(lufs_values) >= 2 else 0.0
    wide_range = len(lufs_values) >= 3 and spread >= WIDE_SPREAD_LU
    peak_tight = max_peak is not None and gain > 0 and (max_peak + gain) > PEAK_HEADROOM_LIMIT_DB
    needs_level = gain > 0 and (wide_range or peak_tight)
    return LoudnessReport(
        lufs=med_lufs,
        true_peak=max_peak,
        clips_checked=len(lufs_values),
        quiet=gain > 0,
        recommended_gain_db=gain,
        spread_lu=spread,
        needs_leveling=needs_level,
    )


def default_audio_track_index(tracks) -> int | None:
    """Return stream index of the default audio track (or first audio track), else None."""
    audio = [t for t in (tracks or ()) if getattr(t, "kind", None) == "audio"]
    if not audio:
        return None
    chosen = next((t for t in audio if getattr(t, "default", False)), audio[0])
    return chosen.index


def source_audio_track_index(tracks) -> int | None:
    """Return stream index of the original (non-Forge) audio track to adjust from."""
    audio = [t for t in (tracks or ()) if getattr(t, "kind", None) == "audio"]
    if not audio:
        return None
    originals = [t for t in audio if not getattr(t, "forge", "")]
    pool = originals or audio
    chosen = next((t for t in pool if getattr(t, "default", False)), pool[0])
    return chosen.index


class AudioScan:
    """Background Quiet Audio scanner for the Health tab.

    Samples 9x15s clips per file, pauses while conversions run, skips already-checked
    unchanged files, and remembers results in SQLite. Read-only: never modifies files.
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        busy: Callable[[], bool] | None = None,
        analyze=analyze_loudness,
        wait_s: float = 2.0,
        hold: Callable[[], str] | None = None,
    ):
        self._db = db
        self._settings = settings
        self._busy = busy or (lambda: db.count_jobs("running") > 0)
        self._analyze = analyze
        self._wait_s = wait_s
        self._hold = hold
        self._lock = threading.Lock()
        self._paused = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._progress = self._blank(False)

    @staticmethod
    def _blank(running: bool) -> dict:
        return {
            "running": running,
            "paused": False,
            "waiting": False,
            "hold_reason": "",
            "cancelled": False,
            "current": "",
            "file_progress": 0.0,
            "total": 0,
            "done": 0,
            "skipped": 0,
            "quiet": 0,
            "started": time.time() if running else None,
            "finished": None,
        }

    def _set(self, **values) -> None:
        with self._lock:
            self._progress.update(values)

    def progress(self) -> dict:
        with self._lock:
            return dict(self._progress)

    def start(self, paths: list[Path], again: bool = False) -> bool:
        with self._lock:
            if self._progress["running"]:
                return False
            self._progress = self._blank(True)
            self._paused = False
            stop = self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(list(paths), again, stop),
                name="forge-audio-scan", daemon=True,
            )
        self._thread.start()
        return True

    def pause(self) -> bool:
        with self._lock:
            if not self._progress["running"]:
                return False
            self._paused = self._progress["paused"] = True
            return True

    def resume(self) -> bool:
        with self._lock:
            if not self._progress["running"]:
                return False
            self._paused = self._progress["paused"] = False
            return True

    def cancel(self) -> bool:
        with self._lock:
            if not self._progress["running"]:
                return False
            self._stop.set()
            return True

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, paths: list[Path], again: bool, stop: threading.Event) -> None:
        try:
            rows: dict[str, FileRow] = {}
            for path in paths:
                for row in self._db.files_under(path):
                    if row.video_codec != "unknown" and row.audio_tracks > 0:
                        rows.setdefault(row.path, row)
            self._set(total=len(rows))
            done = skipped = quiet = 0
            for row in rows.values():
                while not stop.is_set():
                    busy = self._busy()
                    held = "" if busy or self._hold is None else self._hold()
                    self._set(
                        waiting=busy and not self._paused,
                        hold_reason="" if self._paused else held,
                    )
                    if not busy and not held and not self._paused:
                        break
                    stop.wait(self._wait_s)
                if stop.is_set():
                    break
                self._set(current=row.path, file_progress=0.0)
                try:
                    status = self._one(row, again, stop)
                except Exception:
                    log.exception("could not check audio for %s", row.path)
                    status = None
                if stop.is_set():
                    break
                done += 1
                skipped += status is None
                quiet += status == QUIET
                self._set(done=done, skipped=skipped, quiet=quiet)
        finally:
            self._set(
                running=False, paused=False, waiting=False, hold_reason="",
                current="", file_progress=0.0, cancelled=stop.is_set(),
                finished=time.time(),
            )

    def _one(self, row: FileRow, again: bool, stop: threading.Event) -> str | None:
        path = Path(row.path)
        try:
            before = path.stat()
        except OSError:
            return None
        old = self._db.audio_check_for(row.path)
        if not again and old and (old["size_bytes"], old["mtime"]) == (
            before.st_size, before.st_mtime
        ):
            return None
        track_idx = default_audio_track_index(row.tracks)
        report = self._analyze(
            path,
            row.duration_s,
            track_index=track_idx,
            threads=self._settings.threads,
            on_progress=lambda f: self._set(file_progress=f),
            should_cancel=stop.is_set,
        )
        if report is None or stop.is_set():
            return None
        try:
            after = path.stat()
        except OSError:
            return None
        if (after.st_size, after.st_mtime) != (before.st_size, before.st_mtime):
            return None
        status = QUIET if report.quiet else OK
        self._db.save_audio_check(
            row.path,
            after.st_size,
            after.st_mtime,
            report.lufs,
            report.true_peak,
            report.recommended_gain_db,
            status,
        )
        return status

    def results(self) -> dict:
        checked, quiet_count = self._db.audio_check_counts()
        return {
            "checked": checked,
            "quiet_count": quiet_count,
            "threshold_lufs": QUIET_THRESHOLD_LUFS,
            "target_lufs": TARGET_LUFS,
            "quiet_files": [
                {
                    "path": c["path"],
                    "lufs": c["lufs"],
                    "true_peak": c["true_peak"],
                    "recommended_gain": c["recommended_gain"],
                    "checked_at": c["checked_at"],
                }
                for c in self._db.quiet_audio_checks(SCAN_LIMIT)
            ],
        }
