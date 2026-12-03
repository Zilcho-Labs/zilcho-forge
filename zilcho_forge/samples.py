"""Try First: short samples of one video, made with the chosen settings, beside the queue.

The original is only read. Everything made here is a temporary copy under the temp folder.
"""
import json
import logging
import shutil
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

from . import compare, estimate, prefs, quality
from .audio import (analyze_loudness, default_audio_track_index,
                    format_audio_note, source_audio_track_index)
from .convert import _DV_REFUSE, _colour_tags, check_output_depth
from .db import Database
from .ffmpeg_cmd import build_command, can_read_on_chip
from .options import ConvertOptions
from .probe import ProbeError, probe
from .runner import NO_WINDOW, run_ffmpeg
from .tracks import find_sidecars, plan_tracks

log = logging.getLogger(__name__)

SAMPLE_S = 10.0
PLACES = (0.10, 0.50, 0.85)  # the last one stops short of the credits
WHOLE_UNDER_S = 60.0
HELD_S = 600.0  # how long a sample stays its maker's after they last looked
CHANGED = "This video changed. Try it again."
BUSY_CHIP = "The graphics chip is busy or could not start. Try again."
FAILED = "The sample could not be made."
_AGAIN = "Open the sample again."


class SampleError(Exception):
    """A plain-words reason shown to the user."""


def sample_spans(duration_s: float) -> list[tuple[float, float]]:
    """(start, length) of each sample; a short video is sampled once, whole."""
    if duration_s < WHOLE_UNDER_S:
        return [(0.0, duration_s)]
    return [(round(duration_s * place, 3), SAMPLE_S) for place in PLACES]


def expected_size(sample_bytes: int, sample_seconds: float, duration_s: float,
                  extra_bytes: int) -> int:
    return round(sample_bytes / sample_seconds * duration_s) + extra_bytes


def _choices(codec: str, encoder_id: str, options: ConvertOptions) -> tuple:
    """The choices that change the size of the result."""
    return (codec, encoder_id, options.speed, options.quality, options.audio_langs,
            options.sub_langs, options.pack_subtitles, options.level_audio, options.boost,
            options.quality_value, options.output_bit_depth)


def _stamp(path: Path):
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_size, found.st_mtime_ns


def _attached_bytes(path: Path) -> int:
    """The size of the fonts and other files carried inside a video."""
    try:
        done = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "t", "-show_entries",
             "stream=extradata_size", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=120, creationflags=NO_WINDOW)
        return sum(int(s.get("extradata_size") or 0)
                   for s in json.loads(done.stdout or "{}").get("streams", []))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


class _Sample:
    def __init__(self, number: int, path: Path, folder: Path, key: tuple, stamp):
        self.id, self.path, self.folder, self.key, self.stamp = number, path, folder, key, stamp
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.status = "running"
        self.progress = 0.0
        self.reason = ""
        self.current_size = stamp[0]
        self.expected_size: int | None = None
        self.quality: float | None = None
        self.rating = ""
        self.audio_lufs: float | None = None
        self.audio_boost: float = 0.0
        self.audio_note = ""
        self.hdr = False
        self.moments: list[float] = []
        self.pairs: list[tuple[Path, Path]] = []  # (cut of the original, sample)
        self.offsets: dict[int, int] = {}
        self.owner: int | None = None  # who asked for it
        self.owner_name = ""
        self.touched = 0.0


class Sampler:
    def __init__(self, temp_dir: Path, db: Database, run_encode=run_ffmpeg,
                 clock=time.monotonic):
        self._clock = clock
        self._temp = Path(temp_dir)
        self._root = self._temp / "samples"
        self._db = db
        self._run = run_encode
        self._lock = threading.RLock()       # the current sample
        self._copying = threading.RLock()    # one picture or clip at a time
        self._current: _Sample | None = None
        self._count = 0

    # ---- starting and stopping ------------------------------------------
    def start(self, path: Path, codec: str, encoder_id: str, device: str | None,
              options: ConvertOptions, threads: int, owner: int | None = None,
              owner_name: str = "", may_take: bool = False) -> int:
        """Check the video, then make its samples on their own thread. Replaces any sample,
        unless it is someone else's and still in use."""
        path = Path(path)
        if codec == "copy":
            raise SampleError("There is nothing to compare when the picture is kept as it is.")
        stamp = _stamp(path)
        try:
            info = probe(path)
        except (ProbeError, OSError):
            raise SampleError("This video could not be read.") from None
        if stamp is None:
            raise SampleError("This video could not be read.")
        if info.dolby_vision and (info.dv_profile == 5 or info.dv_bl_compat_id == 0):
            raise SampleError(_DV_REFUSE)
        if not info.duration_s > 0:
            raise SampleError("The length of this video could not be read.")
        with self._lock:
            self._free_for(owner, may_take)
            self._drop()
            # room for the samples and their lossless cuts of the original
            needed = max(info.size_bytes / info.duration_s * 40,
                         info.width * info.height * 1.5 * 30 * 30)
            try:
                self._temp.mkdir(parents=True, exist_ok=True)
                free = shutil.disk_usage(self._temp).free
            except OSError:
                raise SampleError("Could not check the free disk space.") from None
            if free < needed:
                raise SampleError("Not enough free disk space to make a sample.")
            self._count += 1
            sample = _Sample(self._count, path, self._root / str(self._count),
                             _choices(codec, encoder_id, options), stamp)
            sample.hdr = info.hdr or info.dolby_vision
            sample.owner, sample.owner_name = owner, owner_name
            sample.touched = self._clock()
            self._current = sample
            sample.thread = threading.Thread(
                target=self._work, daemon=True, name="forge-sample",
                args=(sample, info, codec, encoder_id, device, options, threads))
            sample.thread.start()
            return sample.id

    def _free_for(self, owner: int | None, may_take: bool) -> None:
        held = self._current
        if may_take or held is None or held.owner is None or held.owner == owner:
            return
        if held.status == "running" or (held.status == "ready"
                                        and self._clock() - held.touched < HELD_S):
            raise SampleError(f"{held.owner_name or 'Someone'} is using Try First. Try again "
                              "in a few minutes.")

    def owner(self, number: int) -> int | None:
        """Who made this sample (None: nobody in particular, or no such sample)."""
        with self._lock:
            s = self._current
            return s.owner if s and s.id == number else None

    def current_id(self) -> int | None:
        with self._lock:
            return self._current.id if self._current else None

    def touch(self, number: int, user_id: int) -> None:
        with self._lock:
            s = self._current
            if s and s.id == number and s.owner == user_id:
                s.touched = self._clock()

    def wait(self, timeout: float | None = None) -> None:
        with self._lock:
            thread = self._current.thread if self._current else None
        if thread:
            thread.join(timeout)

    def cancel(self, number: int) -> None:
        with self._lock:
            sample = self._current
            if sample is None or sample.id != number:
                return
            self._halt(sample)
            sample.status, sample.reason = "cancelled", ""
            sample.expected_size = None

    def close(self, number: int) -> None:
        with self._lock:
            if self._current and self._current.id == number:
                self._drop()

    def wipe(self) -> None:
        """Remove every temporary copy (also at start-up)."""
        with self._lock:
            self._drop()
            shutil.rmtree(self._root, ignore_errors=True)

    def _halt(self, sample: _Sample) -> None:
        sample.stop.set()
        if sample.thread:
            sample.thread.join(60)
        with self._copying:
            shutil.rmtree(sample.folder, ignore_errors=True)

    def _drop(self) -> None:
        if self._current:
            self._halt(self._current)
            self._current = None

    # ---- making ----------------------------------------------------------
    def _work(self, sample, info, codec, encoder_id, device, options, threads) -> None:
        try:
            self._make(sample, info, codec, encoder_id, device, options, threads)
        except SampleError as e:
            self._end(sample, str(e))
        except Exception:
            log.exception("could not sample %s", sample.path)
            self._end(sample, FAILED)

    def _end(self, sample: _Sample, reason: str) -> None:
        if not sample.stop.is_set():
            shutil.rmtree(sample.folder, ignore_errors=True)
            sample.reason, sample.status = reason, "failed"

    def _make(self, sample, info, codec, encoder_id, device, options, threads) -> None:
        try:
            check_output_depth(info, codec, options)
        except ValueError as e:
            raise SampleError(str(e)) from None
        path = sample.path
        switches = prefs.load(self._db)
        # naming, monitoring and subtitle requests do not happen for a sample
        plain = replace(options, rename=False, unmonitor=False, subs="off",
                        pack_subtitles=False, move_subtitles=False)
        extra_bytes = _attached_bytes(path)
        if options.pack_subtitles:  # their times would not match a cut, so add their size
            whole = plan_tracks(info.tracks, find_sidecars(path), options)
            extra_bytes += sum(car.path.stat().st_size for car in whole.packed)
        changes = (plain.audio_langs is not None or plain.sub_langs is not None
                   or plain.level_audio or plain.boost != "off")
        auto_gain = 0.0
        auto_level = False
        audio_report = None
        audio_tracks = [t for t in info.tracks if t.kind == "audio"]
        originals = [t for t in audio_tracks if not t.forge]
        already_adjusted = any(t.forge for t in audio_tracks)
        if plain.boost == "auto" and audio_tracks:
            default_idx = default_audio_track_index(info.tracks)
            source_idx = source_audio_track_index(info.tracks)
            if already_adjusted and not plain.level_audio:
                audio_report = analyze_loudness(
                    path, info.duration_s,
                    track_index=default_idx,
                    threads=threads, should_cancel=sample.stop.is_set,
                )
                if sample.stop.is_set():
                    return
                if audio_report is not None and audio_report.quiet and originals and source_idx != default_idx:
                    orig_report = analyze_loudness(
                        path, info.duration_s,
                        track_index=source_idx,
                        threads=threads, should_cancel=sample.stop.is_set,
                    )
                    if sample.stop.is_set():
                        return
                    if orig_report is not None:
                        audio_report = orig_report
            elif originals or not already_adjusted:
                audio_report = analyze_loudness(
                    path, info.duration_s,
                    track_index=source_idx,
                    threads=threads, should_cancel=sample.stop.is_set,
                )
                if sample.stop.is_set():
                    return
            if audio_report is not None:
                auto_gain = audio_report.recommended_gain_db
                auto_level = audio_report.needs_leveling
                sample.audio_lufs = audio_report.lufs
        plan = (plan_tracks(info.tracks, [], plain, auto_boost_db=auto_gain, auto_level=auto_level)
                if changes else None)
        if plain.boost == "auto" and audio_report is not None:
            applied = plan.boost_db if (plan and plan.effect is not None) else 0.0
            leveled = bool(plan and plan.effect is not None and (plain.level_audio or plan.auto_level))
            sample.audio_boost = applied
            sample.audio_note = format_audio_note(audio_report, applied, leveled=leveled)
        colour = _colour_tags(path) if info.hdr else None
        chip = switches.gpu_decode and can_read_on_chip(encoder_id, codec, info.video_codec,
                                                        info.bit_depth)
        subtitle_codecs = [t.codec for t in info.tracks if t.kind == "subtitle"]
        spans = sample_spans(info.duration_s)
        sample.folder.mkdir(parents=True, exist_ok=True)
        total_bytes = 0
        done_steps, steps = 0, len(spans) * 2

        def report(fraction: float) -> None:
            sample.progress = (done_steps + max(0.0, min(1.0, fraction))) / steps

        for n, (start, seconds) in enumerate(spans):
            out = sample.folder / f"{n}-sample.mkv"
            cut = sample.folder / f"{n}-source.mkv"
            outcome = None
            subtitle_mode, use_chip = "copy", chip
            for _attempt in range(3):
                try:
                    cmd = build_command(path, out, codec, encoder_id, threads, device,
                                        bit_depth=info.bit_depth, colour=colour,
                                        subtitle_mode=subtitle_mode, options=plain, plan=plan,
                                        duration_s=info.duration_s,
                                        subtitle_codecs=subtitle_codecs, hw_read=use_chip,
                                        start=start, seconds=seconds)
                except ValueError as e:
                    raise SampleError(str(e) if "10-bit" in str(e) else
                                      "That conversion setting is not available for this "
                                      "file.") from None
                outcome = self._run(cmd, seconds, report, sample.stop.is_set)
                if sample.stop.is_set():
                    return
                if outcome.returncode == 0:
                    break
                if (subtitle_mode == "copy"
                        and "not currently supported in container" in outcome.stderr):
                    subtitle_mode = "srt"
                elif use_chip:
                    use_chip = chip = False
                else:
                    break
            if outcome.returncode != 0 or not out.is_file():
                log.info("sample: %s", outcome.stderr[-400:])
                raise SampleError(BUSY_CHIP if encoder_id != "cpu" else FAILED)
            if options.output_bit_depth is not None and probe(out).bit_depth != options.output_bit_depth:
                raise SampleError(f"The test encoder did not produce {options.output_bit_depth}-bit video.")
            done_steps += 1
            report(0.0)
            pixels = "yuv420p10le" if info.bit_depth > 8 else "yuv420p"
            exact = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                     "-progress", "pipe:1", "-ss", f"{start:.3f}", "-i", str(path),
                     "-ss", "0", "-t", f"{seconds:.3f}", "-map", "0:V:0", "-map", "0:a:0?",
                     "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0",
                     "-pix_fmt", pixels, "-c:a", "copy", "-threads", str(threads), str(cut)]
            outcome = self._run(exact, seconds, report, sample.stop.is_set)
            if sample.stop.is_set():
                return
            if outcome.returncode != 0 or not cut.is_file():
                log.info("sample cut: %s", outcome.stderr[-400:])
                raise SampleError(FAILED)
            done_steps += 1
            report(0.0)
            total_bytes += out.stat().st_size
            sample.pairs.append((cut, out))
        sample.moments = [round(seconds / 2, 3) for _, seconds in spans]
        if switches.quality_score:
            self._score(sample, info, spans, threads)
        if sample.stop.is_set():
            return
        if _stamp(path) != sample.stamp:
            raise SampleError(CHANGED)
        sample.expected_size = expected_size(total_bytes, sum(s for _, s in spans),
                                             info.duration_s, extra_bytes)
        estimate.record(self._db, self._db.get(path), options, codec, encoder_id,
                        sample.expected_size, "sample")
        sample.progress = 1.0
        sample.status = "ready"

    def _score(self, sample, info, spans, threads) -> None:
        """A picture score for the samples; its absence never fails the sample."""
        if sample.hdr:
            sample.rating = quality.HDR
            return
        values: list[float] = []
        try:
            if quality._tool_works():
                for (cut, out), (_, seconds) in zip(sample.pairs, spans):
                    found = quality.measure(out, cut, seconds, info.bit_depth, threads,
                                            should_cancel=sample.stop.is_set)
                    if not found:
                        values = []
                        break
                    values += found
        except Exception:
            log.exception("could not score the sample of %s", sample.path)
            values = []
        if values:
            mean = sum(values) / len(values)
            sample.quality = round(mean, 1)
            sample.rating = quality.rating(mean, min(values))

    # ---- looking ----------------------------------------------------------
    def _check(self, sample: _Sample) -> None:
        """A sample is void once its original is no longer what was sampled."""
        if sample.status == "ready" and _stamp(sample.path) != sample.stamp:
            sample.stop.set()  # ends any picture or clip being made from it
            if self._copying.acquire(blocking=False):  # otherwise removed on leaving
                try:
                    shutil.rmtree(sample.folder, ignore_errors=True)
                finally:
                    self._copying.release()
            sample.status, sample.reason = "void", CHANGED
            sample.expected_size = None

    def state(self) -> dict | None:
        with self._lock:
            s = self._current
            if s is None:
                return None
            self._check(s)
            ready = s.status == "ready"
            return {"id": s.id, "path": s.path.as_posix(), "name": s.path.name,
                    "status": s.status, "progress": s.progress, "reason": s.reason,
                    "current_size": s.current_size, "expected_size": s.expected_size,
                    "quality": s.quality, "rating": s.rating,
                    "audio_lufs": s.audio_lufs, "audio_boost": s.audio_boost,
                    "audio_note": s.audio_note, "hdr": s.hdr,
                    "moments": [{"index": n, "seconds": seconds}
                                for n, seconds in enumerate(s.moments)] if ready else []}

    def result_for(self, path, codec: str, encoder_id: str,
                   options: ConvertOptions) -> int | None:
        """The sampled size of this file for these choices, while it still stands."""
        with self._lock:
            s = self._current
            if s is None:
                return None
            self._check(s)
            if (s.status != "ready" or s.path != Path(path)
                    or s.key != _choices(codec, encoder_id, options)):
                return None
            return s.expected_size

    def sampled(self, path, codec: str, chip: bool, speed: str | None,
                quality_choice: str) -> int | None:
        """The sample's figure for the file list, which knows only these choices."""
        with self._lock:
            s = self._current
            if s is None or s.status != "ready" or s.path != Path(path):
                return None
            made_codec, encoder_id, made_speed, made_quality = s.key[:4]
            if (made_codec != codec or (encoder_id != "cpu") != chip
                    or (speed is not None and made_speed != speed)
                    or made_quality != quality_choice or s.key[-2:] != (None, None)):
                return None
            self._check(s)
            return s.expected_size

    def _ready(self, number: int, index: int) -> _Sample:
        with self._lock:
            s = self._current
            if s is not None and s.id == number:
                self._check(s)
                if s.status == "ready" and 0 <= index < len(s.pairs):
                    return s
        raise SampleError(_AGAIN)

    def compare_path(self, number: int, index: int, side: str, kind: str) -> Path:
        """A still picture (made when first asked for) or a clip made earlier."""
        if side not in compare.SIDES or kind not in compare.KINDS:
            raise SampleError("That picture is not available.")
        sample = self._ready(number, index)
        with self._copying:
            out = sample.folder / f"{index}-{side}.{kind}"
            if not out.is_file():
                if kind != "png":
                    raise SampleError("Make the clip first.")
                self._copy(sample, index, side, out)
            return out

    def clip(self, number: int, index: int) -> None:
        sample = self._ready(number, index)
        with self._copying:
            for side in compare.SIDES:
                out = sample.folder / f"{index}-{side}.mp4"
                if not out.is_file():
                    self._copy(sample, index, side, out)

    def _copy(self, sample: _Sample, index: int, side: str, out: Path) -> None:
        if sample.stop.is_set() or not sample.folder.is_dir():
            raise SampleError(_AGAIN)
        original, new = sample.pairs[index]
        # a clip starts at the beginning of the sample, a picture shows its middle
        start = 0.0 if out.suffix == ".mp4" else sample.moments[index]
        try:
            skip = compare.skip_frames(sample.offsets, index, original, new,
                                       sample.moments[index], side, sample.stop.is_set)
            compare.make_copy((original, new)[compare.SIDES.index(side)], start, skip,
                              sample.hdr, out, sample.stop.is_set)
        except compare.CompareError as e:
            raise SampleError(str(e)) from None
