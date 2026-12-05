"""Convert one file safely: encode to a temp file, verify it, then replace the original.

Safety rule: the original is never touched until the new file has been encoded,
probed, checked against the original, decode-tested and staged next to the original.
convert_file never touches the database; the caller handles state.
"""
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from .audio import (analyze_loudness, default_audio_track_index,
                    format_audio_note, source_audio_track_index)
from .ffmpeg_cmd import build_command, can_read_on_chip
from .options import ConvertOptions
from .probe import MediaInfo, ProbeError, probe
from .quality import Score, score_new_video
from .runner import NO_WINDOW as _NO_WINDOW, EncodeOutcome, run_ffmpeg
from .safemove import (NEW_MARK, TEMP_MARK, HOLD_MARK, HoldRecordError, inside, mirror_path,
                       move_to_review)
from .tracks import (SUBTITLE_TAIL_S, Sidecar, TrackPlan, find_sidecars, plan_tracks,
                     shares_subtitles)

OLD_MARK = ".forge-old"

# Final paths being produced by a job in this process (two sources can map to one .mkv name).
_IN_PROGRESS: set[str] = set()
_IN_PROGRESS_LOCK = threading.Lock()


def _claim_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))
log = logging.getLogger(__name__)

_DV_WARNING = ("This video has a Dolby Vision layer. Dolby Vision's extra layer is dropped; "
               "the normal HDR picture stays when the file has one.")
_DV_REFUSE = ("This file uses a Dolby Vision format with no regular HDR layer. Converting it "
              "would give wrong colours, so it was left alone.")
_HARDLINK_WARNING = ("This file is hard-linked to another copy, so deleting it frees no "
                     "space until the other copy is gone.")
_BOTH_KEPT_WARNING = "Both copies are kept, so no space is freed yet."
_HELD_WARNING = "The old video is in your waiting folder; space is freed when you delete it."
_SUBS_NOT_MOVED = ("The subtitle files were left where they are, because the old video did not "
                   "go to a waiting folder.")
_SUBS_CHANGED = "A subtitle file changed while converting, so nothing was replaced."
_PLAYBACK_FAILURE = "The new video failed the playback check. The original was left alone."
_DURATION_MISMATCH = "The new file is a different length from the original."
_DURATION_TOLERANCE = 1.0
_TIMELINE_TOLERANCE = 0.25
_SOURCE_DAMAGE = ("The original file contains damaged video data. Replace it with a clean "
                  "copy, then try again. The original was left alone.")
_TIMESTAMP_FAILURE = ("FFmpeg reported a timestamp error while processing this file. "
                      "The original was left alone.")
_DAMAGED_VIDEO_PACKET = re.compile(r"invalid nal unit (?:size|length)", re.IGNORECASE)
_TIMESTAMP_ERROR = re.compile(
    r"non[- ]?monoton\w*(?: increasing)? (?:dts|pts)|invalid (?:dts|pts)\b|"
    r"timestamps? (?:are )?(?:unset|out of order)|\bdts\b[^\n]*out of order|"
    r"\bpts\s*\([^)]*\)\s*<\s*dts\b",
    re.IGNORECASE,
)
_MAX_SUBTITLE_BYTES = 20 * 1024 * 1024
# the start time of one timed line
_SRT_CUE = re.compile(r"^\s*(\d+):(\d+):(\d+(?:[,.]\d+)?)\s*-->", re.MULTILINE)
_ASS_CUE = re.compile(r"^Dialogue:[^,\n]*,\s*(\d+):(\d+):(\d+(?:\.\d+)?)\s*,", re.MULTILINE)


@dataclass
class ConvertResult:
    ok: bool
    reason: str
    new_path: Path | None = None
    bytes_saved: int = 0
    warnings: list[str] = field(default_factory=list)
    detail: str = ""
    held_path: Path | None = None      # where the old video waits (hold mode)
    original_path: Path | None = None  # the library path the original had
    original_size: int = 0
    linked: bool = False  # the original is hard-linked elsewhere (deleting frees nothing)
    quality: Score | None = None  # picture score of the new video, when asked for
    audio_note: str = ""          # measured loudness / auto-boost summary
    repair_note: str = ""         # verified recovery from a conversion problem
    audio_lufs: float | None = None
    audio_true_peak: float | None = None
    audio_gain_db: float = 0.0
    audio_leveled: bool = False
    skipped: bool = False         # True when audio-only check needed no file rewrite


@dataclass(frozen=True)
class RedoOutput:
    target: Path
    sidecars: list[Sidecar]
    publish: Callable[[Path, ConvertResult], None]


def _ffmpeg_detail(stderr: str) -> str:
    lines = stderr.strip().splitlines()
    if len(lines) > 12:
        lines = lines[:6] + ["…"] + lines[-6:]
    return "\n".join(line[:500] for line in lines)


def _source_video_damage(path: Path, should_cancel=None) -> str:
    """Check the original video packets for structural damage without decoding the movie."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_packets",
           "-show_entries", "packet=stream_index", "-of", "csv=p=0", str(path)]
    try:
        done = run_ffmpeg(cmd, 0, should_cancel=should_cancel, timeout=30)
    except OSError:
        return ""
    if done.cancelled:
        return ""
    errors = [line for line in done.stderr.splitlines() if _DAMAGED_VIDEO_PACKET.search(line)]
    return "\n".join(line[:500] for line in errors[:4])


def check_output_depth(src: MediaInfo, codec: str, options: ConvertOptions) -> None:
    if codec != "copy" and options.output_bit_depth == 8 and (src.hdr or src.dolby_vision):
        raise ValueError("8-bit output would drop HDR precision. Choose Match Source or 10-bit.")


def verify(src: MediaInfo, out: MediaInfo, target_codec: str,
           plan: TrackPlan | None = None, output_depth: int | None = None) -> list[str]:
    """Plain-words reasons the output is not good enough (empty list = passed). Without a
    `plan` no track may be lost; with one the track counts must be exactly the planned ones."""
    bad = []
    if out.size_bytes <= 0 or not out.video_codec:
        bad.append("The new file is empty or has no picture.")
    if abs(out.duration_s - src.duration_s) > _DURATION_TOLERANCE:
        bad.append(_DURATION_MISMATCH)
    if plan is None:
        if out.audio_tracks < src.audio_tracks:
            bad.append("The new file is missing one or more audio tracks.")
        if out.subtitle_tracks < src.subtitle_tracks:
            bad.append("The new file is missing one or more subtitle tracks.")
    else:
        if out.audio_tracks != plan.expected_audio:
            bad.append("The new file does not have the expected audio tracks.")
        if out.subtitle_tracks != plan.expected_subtitles:
            bad.append("The new file does not have the expected subtitle tracks.")
    if target_codec != "copy" and out.video_codec and out.video_codec != target_codec:
        bad.append("The new file is not in the video format that was asked for.")
    if target_codec != "copy" and output_depth is not None and out.bit_depth != output_depth:
        bad.append(f"The encoder did not produce the requested {output_depth}-bit picture.")
    return bad


@dataclass
class _PacketTimeline:
    packets: int = 0
    start: float = math.inf
    end: float = -math.inf


def _packet_timelines(path: Path, streams: str, should_cancel) -> dict[int, _PacketTimeline]:
    """Measure packet presentation times without decoding or buffering the file."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", streams, "-show_packets",
           "-show_entries", "packet=stream_index,pts_time,duration_time", "-of", "csv=p=0", str(path)]
    timelines: dict[int, _PacketTimeline] = {}
    invalid = False

    def collect(line):
        nonlocal invalid
        if not line.strip():
            return
        try:
            index, pts, duration, *_ = line.strip().split(",")
            stream = int(index)
            timestamp = float(pts)
            length = float(duration) if duration != "N/A" else 0.0
        except ValueError:
            invalid = True
            return
        if not math.isfinite(timestamp + length) or length < 0:
            invalid = True
            return
        timeline = timelines.setdefault(stream, _PacketTimeline())
        timeline.packets += 1
        timeline.start = min(timeline.start, timestamp)
        timeline.end = max(timeline.end, timestamp + length)

    try:
        result = run_ffmpeg(cmd, 0, should_cancel=should_cancel, timeout=120, on_output=collect)
    except OSError:
        return {}
    if (result.returncode or result.cancelled or result.timed_out or result.stderr.strip()
            or invalid):
        return {}
    return timelines


def _matching_timeline(before: _PacketTimeline, after: _PacketTimeline, *, count_packets: bool = True) -> bool:
    return ((not count_packets or before.packets == after.packets)
            and abs(before.start - after.start) <= _TIMELINE_TOLERANCE
            and abs(before.end - after.end) <= _TIMELINE_TOLERANCE)


def _recover_dropped_track_tail(src: MediaInfo, out: MediaInfo, plan: TrackPlan | None,
                                should_cancel) -> str:
    """Accept a shorter container only when omitted tracks explain its length and playback is intact."""
    if plan is None or src.duration_s <= out.duration_s:
        return ""
    kept = {track.index for track in plan.audio + plan.subtitles}
    dropped_audio = {track.index for track in src.tracks if track.kind == "audio" and track.index not in kept}
    dropped_subs = {track.index for track in src.tracks if track.kind == "subtitle" and track.index not in kept}
    if not dropped_audio and not dropped_subs:
        return ""
    original = _packet_timelines(src.path, "V", should_cancel)
    if not original:
        return ""
    video_end = max(track.end for track in original.values())
    if abs(video_end - out.duration_s) > _DURATION_TOLERANCE:
        return ""
    audio = _packet_timelines(src.path, "a", should_cancel) if src.audio_tracks else {}
    subtitles = _packet_timelines(src.path, "s", should_cancel) if dropped_subs else {}
    tails = [(kind, timeline.end) for kind, tracks, indices in (
        ("audio", audio, dropped_audio), ("subtitle", subtitles, dropped_subs),
    ) for index, timeline in tracks.items() if index in indices
        and abs(timeline.end - src.duration_s) <= _DURATION_TOLERANCE
        and timeline.end - video_end > _DURATION_TOLERANCE]
    if not tails:
        return ""
    picture = _packet_timelines(out.path, "V", should_cancel)
    if len(picture) != len(original) or any(
        not _matching_timeline(original[before], picture[after])
        for before, after in zip(sorted(original), sorted(picture))
    ):
        return ""
    if plan.audio:
        output_audio = _packet_timelines(out.path, "a", should_cancel)
        selected = plan.audio + ([plan.effect] if plan.effect is not None else [])
        if len(output_audio) != len(selected):
            return ""
        for position, (track, index) in enumerate(zip(selected, sorted(output_audio))):
            before = audio.get(track.index)
            if before is None or not _matching_timeline(
                before, output_audio[index], count_packets=position < len(plan.audio),
            ):
                return ""
    kind, end = max(tails, key=lambda tail: tail[1])
    track_name = "An audio track" if kind == "audio" else "A subtitle track"
    return (f"{track_name} excluded by your settings added {end - video_end:.1f} seconds "
            "after the picture. Forge accepted the shorter file after verifying the full picture "
            "and the timing of all selected audio tracks.")


def _decode_problem(path: Path, start: float | None, seconds: float | None, timeout: int,
                    duration_s: float = 0, on_progress=None, should_cancel=None, *, check_audio=False) -> str:
    """Decode the first video stream and optionally all audio, failing on any error."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-progress", "pipe:1"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    if seconds is not None:
        cmd += ["-t", f"{seconds:.3f}"]
    # The null output counts time in whole frames unless told otherwise. ffmpeg 5.1 then rounds
    # two neighbouring frames of a sound-offset 23.976 or 24 fps video to the same number and
    # reports a good file as broken. Microseconds keep them apart.
    cmd += ["-i", str(path), "-map", "0:V:0"]
    if check_audio:
        cmd += ["-map", "0:a?"]
    cmd += ["-enc_time_base:v", "1:1000000", "-f", "null", "-"]
    try:
        done = run_ffmpeg(cmd, duration_s, on_progress, should_cancel, timeout=timeout)
    except OSError as e:
        return f"Could not start the video check: {e}"
    if done.cancelled:
        return "The video check was cancelled."
    if done.timed_out:
        return "The video check timed out."
    detail = _ffmpeg_detail(done.stderr)
    if detail:
        return detail
    if done.returncode != 0:
        return f"FFmpeg exited with code {done.returncode} during the video check."
    return "" if done.frames > 0 else "The video check found no picture frames."


def playback_ok(path: Path, duration_s: float | None = None, full: bool = False,
                on_progress=None, should_cancel=None) -> bool:
    """Decode test of the first and last ~30 s (or the whole file when full)."""
    return not _playback_problem(path, duration_s, full, on_progress, should_cancel)


def _playback_problem(path: Path, duration_s: float | None, full: bool,
                      on_progress=None, should_cancel=None, *, check_audio=False) -> str:
    path = Path(path)
    if duration_s is None:
        try:
            duration_s = probe(path).duration_s
        except ProbeError as e:
            return str(e)
    if full:
        return _decode_problem(path, None, None, max(600, int(duration_s * 4)), duration_s,
                               on_progress, should_cancel, check_audio=check_audio)
    problem = _decode_problem(path, 0, 30, 300, should_cancel=should_cancel)
    if problem:
        return f"Start of video:\n{problem}"
    if duration_s > 30:
        problem = _decode_problem(path, duration_s - 30, 30, 300, should_cancel=should_cancel)
        if problem:
            return f"End of video:\n{problem}"
    return ""


def _colour_tags(path: Path) -> dict | None:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=color_primaries,color_transfer,color_space", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, creationflags=_NO_WINDOW)
        s = json.loads(proc.stdout)["streams"][0]
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError):
        return None
    tags = {"color_primaries": s.get("color_primaries"), "color_trc": s.get("color_transfer"),
            "colorspace": s.get("color_space")}
    tags = {k: v for k, v in tags.items() if v and v != "unknown"}
    return tags or None


def _remove(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _snapshot(path: Path):
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns


@dataclass(frozen=True)
class _Packed:
    """A subtitle file being packed into the new video, as it was before the encode."""
    sidecar: Sidecar
    snapshot: tuple
    runs_past_end: bool  # it has lines the new video does not hold
    lines: int  # timed lines found in the file


def _sidecar_snapshot(path: Path) -> tuple:
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise OSError("not a regular file")
    return st.st_size, st.st_mtime_ns, st.st_ino


def _read_subtitle(path: Path) -> tuple[list[float], str]:
    """The start time in seconds of each timed line in a subtitle file, and a checksum of the
    file. ffmpeg silently accepts rubbish, so this raises ValueError for anything that is not
    subtitle text."""
    with open(path, "rb") as f:
        data = f.read(_MAX_SUBTITLE_BYTES + 1)
    if len(data) > _MAX_SUBTITLE_BYTES:
        raise ValueError("the file is far too large to be subtitles")
    utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    text = data.decode("utf-16" if utf16 else "utf-8-sig")  # UnicodeDecodeError is a ValueError
    if "\x00" in text:
        raise ValueError("the file is not text")
    pattern = _SRT_CUE if path.suffix.lower() == ".srt" else _ASS_CUE
    starts = [int(h) * 3600 + int(m) * 60 + float(s.replace(",", "."))
              for h, m, s in pattern.findall(text.replace("\r", "\n"))]
    if not starts:
        raise ValueError("the file has no subtitle lines")
    return starts, hashlib.sha256(data).hexdigest()


def _subtitle_packets(path: Path) -> list[int]:
    """How many lines each subtitle track of a video holds, in track order ([] if unknown)."""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "s", "-count_packets",
             "-show_entries", "stream=nb_read_packets", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=600, creationflags=_NO_WINDOW)
        if proc.returncode != 0:
            return []
        streams = json.loads(proc.stdout)["streams"]
        return [int(s.get("nb_read_packets") or 0) for s in streams]
    except (subprocess.SubprocessError, OSError, ValueError, TypeError, KeyError,
            AttributeError):
        return []


def _changes_tracks(options: ConvertOptions) -> bool:
    return (options.audio_langs is not None or options.sub_langs is not None
            or options.pack_subtitles or options.level_audio or options.boost != "off")


def _fail(reason: str, detail: str = "", warnings=None) -> ConvertResult:
    return ConvertResult(False, reason, None, 0, list(warnings or []), detail)


def convert_file(
    src: Path,
    codec: str,
    encoder_id: str,
    temp_dir: Path,
    delete_original: bool,
    threads: int,
    device: str | None = None,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    run_encode: Callable[..., EncodeOutcome] = run_ffmpeg,
    full_check: bool = False,
    review_dir: Path | None = None,
    library_roots: list[Path] | None = None,
    on_held: Callable[[Path, Path, Path, int], None] | None = None,
    held_is_ours: Callable[[Path], bool] | None = None,
    options: ConvertOptions | None = None,
    on_sidecar: Callable[[Path, Path, Path, int], None] | None = None,
    on_stage: Callable[[str], None] | None = None,
    hw_read: bool = False,
    score_quality: bool = False,
    tags: dict[str, str] | None = None,
    wait_to_replace: Callable[[], str] | None = None,
    wait_poll_s: float = 15.0,
    analyze_audio=analyze_loudness,
    redo: RedoOutput | None = None,
) -> ConvertResult:
    """`wait_to_replace` is asked once the new video is ready: while it answers with a
    reason, the original is left alone and it is asked again every `wait_poll_s` seconds.
    `on_stage` is told "converting", "checking", "scoring", "saving" and "waiting" as each
    begins;
    `on_progress` then reports that stage's own progress. `hw_read` lets the graphics chip read
    the original, falling back to the processor if anything then fails. `on_sidecar(held_video, subtitle_path, held_subtitle, size)` records a subtitle file
    moving to the waiting folder; without it none is moved."""
    src, temp_dir = Path(src), Path(temp_dir)
    tag = uuid.uuid4().hex[:8]
    temp_file = temp_dir / f"{src.stem}.{tag}{TEMP_MARK}.mkv"
    final = redo.target if redo else src.with_suffix(".mkv")
    # Unique per job, so two jobs that map to the same final name cannot clobber each other.
    staged = final.with_name(f"{final.name}.{tag}{TEMP_MARK}")
    kept_name = src.with_name(src.name + ".original")
    hold_mode = review_dir is not None and not delete_original
    aside = src.with_name(f"{src.name}.{tag}{HOLD_MARK if hold_mode else OLD_MARK}")
    owned = {"staged": False}  # only delete a staged file this job created itself
    key = _claim_key(final)
    with _IN_PROGRESS_LOCK:
        if key in _IN_PROGRESS:
            return _fail("Another conversion is already making that file.")
        _IN_PROGRESS.add(key)
    try:
        result = _convert(src, codec, encoder_id, temp_dir, delete_original, threads, device,
                        on_progress, should_cancel, run_encode, full_check,
                        temp_file, staged, final, kept_name, aside, owned,
                        Path(review_dir) if review_dir else None, library_roots or [], on_held,
                        held_is_ours, options or ConvertOptions(), on_sidecar,
                        on_stage or (lambda name: None), hw_read, score_quality, tags,
                        wait_to_replace, wait_poll_s, analyze_audio, redo)
        result.quality = owned.get("score")
        if not result.skipped:
            if owned.get("audio_note"):
                result.audio_note = owned["audio_note"]
            if result.ok and owned.get("repair_note"):
                result.repair_note = owned["repair_note"]
            if owned.get("audio_lufs") is not None:
                result.audio_lufs = owned["audio_lufs"]
            if owned.get("audio_true_peak") is not None:
                result.audio_true_peak = owned["audio_true_peak"]
            if owned.get("audio_gain_db"):
                result.audio_gain_db = owned["audio_gain_db"]
            if owned.get("audio_leveled"):
                result.audio_leveled = owned["audio_leveled"]
        if result.ok and redo:
            redo.publish(staged, result)
        return result
    finally:
        _remove(temp_file)
        if owned["staged"]:
            _remove(staged)
        with _IN_PROGRESS_LOCK:
            _IN_PROGRESS.discard(key)


def _copy(read, write, total: int, on_progress) -> None:
    if on_progress is None:
        shutil.copyfileobj(read, write, 1024 * 1024)
        return
    copied = 0
    while chunk := read.read(1024 * 1024):
        write.write(chunk)
        copied += len(chunk)
        if on_progress and total > 0:
            on_progress(min(1.0, copied / total))


def _copy_permissions(src: Path, staged: Path) -> None:
    """Best effort: give the staged file the original's mode and (as root) owner/group,
    so media servers keep read access. Never raises; unsupported platforms are skipped."""
    try:
        shutil.copymode(src, staged)
        os.chmod(staged, stat.S_IMODE(os.stat(staged).st_mode) & 0o777)
    except (OSError, NotImplementedError):
        pass
    try:
        if hasattr(os, "geteuid") and os.geteuid() == 0 and hasattr(os, "chown"):
            st = os.stat(src)
            os.chown(staged, st.st_uid, st.st_gid)
    except (OSError, NotImplementedError):
        pass


def _publish(staged: Path, final: Path) -> None:
    """Put staged at final without ever overwriting an existing file where possible.

    A hard link is an exclusive create (fails if final exists); if links are not supported
    we re-check final.exists() and fall back to os.replace.
    """
    try:
        os.link(staged, final)
    except FileExistsError:
        raise
    except OSError:
        if final.exists():
            raise FileExistsError(str(final))
        os.replace(staged, final)
        return
    _remove(staged)


def _restore(moved: Path, src: Path) -> str:
    """Move the original back to its own name. Returns "" or a plain sentence on failure."""
    try:
        os.replace(moved, src)
        return ""
    except OSError:
        return f" The original is now saved as {moved}."


def _convert(src, codec, encoder_id, temp_dir, delete_original, threads, device,
             on_progress, should_cancel, run_encode, full_check,
             temp_file, staged, final, kept_name, aside, owned,
             review_dir=None, library_roots=(), on_held=None,
             held_is_ours=None, options=ConvertOptions(), on_sidecar=None,
             on_stage=lambda name: None, hw_read=False, score_quality=False,
             tags=None, wait_to_replace=None, wait_poll_s=15.0,
             analyze_audio=analyze_loudness, redo: RedoOutput | None = None) -> ConvertResult:
    hold = review_dir is not None and not delete_original
    cancelled = lambda: bool(should_cancel and should_cancel())  # noqa: E731

    # (1) probe and snapshot
    try:
        src_info = probe(src)
        snap = _snapshot(src)
    except (ProbeError, OSError) as e:
        return _fail("This file could not be read, so it was left alone.", str(e))

    try:
        check_output_depth(src_info, codec, options)
    except ValueError as e:
        return _fail(str(e))

    if src_info.dolby_vision and (src_info.dv_profile == 5 or src_info.dv_bl_compat_id == 0):
        return _fail(_DV_REFUSE)
    warnings: list[str] = []
    if src_info.dolby_vision:
        warnings.append(_DV_WARNING)

    def fail(reason: str, detail: str = "") -> ConvertResult:
        return _fail(reason, detail, warnings)

    def gone() -> ConvertResult:
        return fail("Cancelled.")

    # never overwrite some other file
    if not redo and final != src and final.exists():
        return fail(f"A different file named {final.name} already exists, so nothing was changed.")
    if not redo and not delete_original and not hold and kept_name.exists():
        return fail(f"A backup named {kept_name.name} already exists, so nothing was changed.")

    # which tracks to keep; a job that leaves the tracks alone needs no plan
    plan = None
    packed: list[_Packed] = []
    if _changes_tracks(options):
        sidecars = (redo.sidecars if redo else find_sidecars(src)) if options.pack_subtitles else []
        audio_tracks = [t for t in src_info.tracks if t.kind == "audio"]
        originals = [t for t in audio_tracks if not t.forge]
        already_adjusted = any(t.forge for t in audio_tracks)
        audio_report = None
        auto_gain = 0.0
        auto_level = False
        if options.boost == "auto" and audio_tracks:
            on_stage("checking_audio")
            default_idx = default_audio_track_index(src_info.tracks)
            source_idx = source_audio_track_index(src_info.tracks)
            if already_adjusted and not options.level_audio:
                # Check the active Forge track first; if it is already loud enough, skip work.
                audio_report = analyze_audio(
                    src, src_info.duration_s,
                    track_index=default_idx,
                    threads=threads, on_progress=on_progress, should_cancel=should_cancel,
                )
                if cancelled():
                    return gone()
                if audio_report is None:
                    warnings.append("Audio loudness could not be measured, so the original sound was kept.")
                elif audio_report.quiet and originals and source_idx != default_idx:
                    # Still quiet: measure the untouched original so we rebuild cleanly without stacking.
                    orig_report = analyze_audio(
                        src, src_info.duration_s,
                        track_index=source_idx,
                        threads=threads, on_progress=on_progress, should_cancel=should_cancel,
                    )
                    if cancelled():
                        return gone()
                    if orig_report is not None:
                        audio_report = orig_report
                if audio_report is not None:
                    auto_gain = audio_report.recommended_gain_db
                    auto_level = audio_report.needs_leveling
                    owned["audio_lufs"] = audio_report.lufs
                    owned["audio_true_peak"] = audio_report.true_peak
            elif originals or not already_adjusted:
                audio_report = analyze_audio(
                    src, src_info.duration_s,
                    track_index=source_idx,
                    threads=threads, on_progress=on_progress, should_cancel=should_cancel,
                )
                if cancelled():
                    return gone()
                if audio_report is None:
                    warnings.append("Audio loudness could not be measured, so the original sound was kept.")
                else:
                    auto_gain = audio_report.recommended_gain_db
                    auto_level = audio_report.needs_leveling
                    owned["audio_lufs"] = audio_report.lufs
                    owned["audio_true_peak"] = audio_report.true_peak
        plan = plan_tracks(src_info.tracks, sidecars, options,
                           auto_boost_db=auto_gain, auto_level=auto_level)
        warnings.extend(plan.warnings)
        if options.boost == "auto":
            applied = plan.boost_db if plan.effect is not None else 0.0
            leveled = bool(plan.effect is not None and (options.level_audio or plan.auto_level))
            owned["audio_gain_db"] = applied
            owned["audio_leveled"] = leveled
            owned["audio_note"] = format_audio_note(audio_report, applied, leveled=leveled)
        inside_already = {t.forge for t in plan.subtitles if t.forge}
        for car in plan.packed:
            try:
                before = _sidecar_snapshot(car.path)
                starts, digest = _read_subtitle(car.path)
            except (OSError, ValueError) as e:
                return fail(f"The subtitle file {car.path.name} could not be read as subtitle "
                            "text (it must be saved as UTF-8), so nothing was changed.", str(e))
            if digest in inside_already:  # an earlier run packed exactly this file
                left = (" It was left where it is." if options.move_subtitles else "")
                warnings.append(f"The subtitle file {car.path.name} is already inside this "
                                f"video, so it was not added again.{left}")
                continue
            packed.append(_Packed(replace(car, digest=digest), before,
                                  max(starts) >= src_info.duration_s + SUBTITLE_TAIL_S,
                                  len(starts)))
        plan = replace(plan, packed=[p.sidecar for p in packed])
        if packed and not src_info.duration_s > 0:
            return fail("The length of this video could not be read, so subtitle files cannot "
                        "be added to it. Nothing was changed.")
        # Smart skip: audio-only / track-copy pass that found no boost or track changes needed
        if (codec == "copy" and options.boost == "auto"
                and src.suffix.lower() == ".mkv"
                and plan.effect is None and not packed
                and len(plan.audio) == src_info.audio_tracks
                and len(plan.subtitles) == src_info.subtitle_tracks):
            note = format_audio_note(audio_report, 0.0, skipped_rewrite=True)
            if not note and already_adjusted:
                note = "Audio already adjusted by Forge (file left untouched)"
            return ConvertResult(
                True, "No audio boost needed.", src, 0, warnings,
                original_path=src, original_size=src_info.size_bytes,
                audio_note=note,
                audio_lufs=audio_report.lufs if audio_report else None,
                audio_true_peak=audio_report.true_peak if audio_report else None,
                audio_gain_db=0.0, skipped=True,
            )

    # (2) free space
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
        temp_free = shutil.disk_usage(temp_dir).free
        lib_free = shutil.disk_usage(final.parent).free
    except OSError as e:
        return fail("Could not check the free disk space, so nothing was changed.", str(e))
    if temp_free < src_info.size_bytes or lib_free < src_info.size_bytes * 0.9:
        return fail("Not enough free disk space to convert this file safely.")

    # (3) encode and (4) verify the output
    colour = _colour_tags(src) if src_info.hdr else None
    chip = hw_read and can_read_on_chip(encoder_id, codec, src_info.video_codec,
                                        src_info.bit_depth)

    def produce(use_chip: bool, check_full: bool):
        """Encode into temp_file and check it. Returns (failure or None, what was made)."""
        subtitle_mode = "copy"
        outcome = None
        on_stage("converting")
        for _attempt in range(2):
            try:
                cmd = build_command(src, temp_file, codec, encoder_id, threads, device,
                                    bit_depth=src_info.bit_depth, colour=colour,
                                    subtitle_mode=subtitle_mode, options=options, plan=plan,
                                    duration_s=src_info.duration_s,
                                    subtitle_codecs=[t.codec for t in src_info.tracks
                                                     if t.kind == "subtitle"],
                                    hw_read=use_chip, tags=tags,
                                    metadata_source=final if redo else None)
            except ValueError as e:
                return fail(str(e) if "10-bit" in str(e) else
                            "That conversion setting is not available for this file.",
                            str(e)), None
            try:
                outcome = run_encode(cmd, src_info.duration_s, on_progress, should_cancel)
            except Exception as e:  # e.g. ffmpeg missing: never let this touch the original
                return fail("The converter could not be started, so the original was left alone.",
                            f"{type(e).__name__}: {e}"), None
            if outcome.cancelled or cancelled():
                return gone(), None
            if (outcome.returncode != 0 and subtitle_mode == "copy"
                    and "not currently supported in container" in outcome.stderr):
                _remove(temp_file)
                subtitle_mode = "srt"
                continue
            break
        if outcome.returncode != 0:
            reason = "The conversion did not finish, so the original was left alone."
            if _TIMESTAMP_ERROR.search(outcome.stderr):
                reason = _TIMESTAMP_FAILURE
            elif encoder_id == "qsv" and "could not open encoder" in outcome.stderr.lower():
                reason = "The Intel Quick Sync encoder could not start. The original was left alone."
            detail = _ffmpeg_detail(outcome.stderr) or f"FFmpeg exited with code {outcome.returncode}."
            return fail(reason, detail), None
        try:
            made = probe(temp_file)
        except ProbeError as e:
            return fail("The new file could not be read back, so the original was left alone.",
                        str(e)), None
        problems = verify(src_info, made, codec, plan, options.output_bit_depth)
        repair = ""
        if _DURATION_MISMATCH in problems:
            if len(problems) == 1:
                on_stage("checking")
                repair = _recover_dropped_track_tail(src_info, made, plan, should_cancel)
                if cancelled():
                    return gone(), None
            if not repair:
                detail = (f"Original file length: {src_info.duration_s:.2f} seconds.\n"
                          f"New file length: {made.duration_s:.2f} seconds.")
                return fail(" ".join(problems) + " Forge could not verify that the full picture "
                            "was preserved. The original was left alone.", detail), None
            problems = []
        if problems:
            return fail(" ".join(problems)), None
        if cancelled():
            return gone(), None
        on_stage("checking")
        notes = [repair] if repair else []
        if subtitle_mode == "srt" and made.subtitle_tracks:
            notes.append("The output could not copy the original subtitle format. "
                         "Forge converted the selected subtitles to SRT.")
        problem = _playback_problem(temp_file, made.duration_s, full=check_full or bool(notes),
                                    on_progress=on_progress, should_cancel=should_cancel,
                                    check_audio=bool(repair))
        if cancelled():
            return gone(), None
        if problem:
            reason = _TIMESTAMP_FAILURE if _TIMESTAMP_ERROR.search(problem) else _PLAYBACK_FAILURE
            return fail(reason, problem), None
        if notes:
            owned["repair_note"] = " ".join(notes)
        return None, made

    failure, out_info = produce(chip, full_check)
    if failure is not None and chip and not cancelled():
        log.info("graphics reading failed for %s (%s %s); using the processor",
                 src.name, failure.reason, failure.detail[-300:])
        _remove(temp_file)
        picture_retry = (failure.reason in (_PLAYBACK_FAILURE, _TIMESTAMP_FAILURE)
                         or _DURATION_MISMATCH in failure.reason)
        failure, out_info = produce(False, full_check or picture_retry)
        if failure is None and picture_retry:
            note = ("The first attempt ran into a playback or timing problem. Forge reread the "
                    "original with the processor and the new file passed verification.")
            owned["repair_note"] = f"{note} {owned.get('repair_note', '')}".strip()
    if failure is not None:
        if (failure.reason in (_PLAYBACK_FAILURE, _TIMESTAMP_FAILURE)
                or _DURATION_MISMATCH in failure.reason
                or _DAMAGED_VIDEO_PACKET.search(failure.detail)):
            damage = _source_video_damage(src, should_cancel)
            if cancelled():
                return gone()
            if damage:
                return replace(failure, reason=_SOURCE_DAMAGE,
                               detail=f"Original file:\n{damage}\n\nFFmpeg error:\n{failure.detail}")
        return failure
    good_size = out_info.size_bytes
    # A known difference here already passed the explicit audio-tail recovery above.
    verified_source = src_info
    if abs(out_info.duration_s - src_info.duration_s) > _DURATION_TOLERANCE:
        verified_source = replace(src_info, duration_s=out_info.duration_s)

    score = None
    if score_quality:
        on_stage("scoring")
        score = score_new_video(src, temp_file, verified_source, codec, threads,
                                on_progress, should_cancel)
        if cancelled():
            return gone()
        owned["score"] = score

    # (5) stage next to the original (same filesystem); exclusive create so we can never
    # truncate another job's staged file
    on_stage("saving")
    try:
        with open(staged, "xb") as w:
            owned["staged"] = True
            with open(temp_file, "rb") as r:
                _copy(r, w, good_size, on_progress)
            w.flush()
            os.fsync(w.fileno())
    except OSError as e:
        return fail("The new file could not be copied next to the original.", str(e))
    _copy_permissions(final if redo else src, staged)
    # check the STAGED bytes before anything is replaced, in every mode
    try:
        staged_info = probe(staged)
    except ProbeError as e:
        return fail("The copied file could not be read back, so the original was left alone.", str(e))
    problems = verify(verified_source, staged_info, codec, plan, options.output_bit_depth)
    if problems or staged_info.size_bytes != good_size:
        return fail("The copy of the new file did not check out, so the original was left alone.")
    _remove(temp_file)
    if cancelled():
        return gone()

    # never replace a file that is being watched: wait, with the original untouched
    if wait_to_replace is not None and wait_to_replace():
        on_stage("waiting")
        while True:
            until = time.monotonic() + wait_poll_s
            while time.monotonic() < until:
                if cancelled():
                    return gone()
                time.sleep(min(0.5, wait_poll_s))
            if not wait_to_replace():
                break
        on_stage("saving")

    # (6) the original must be exactly as it was.
    # (A tiny window remains between this check and the rename below; it cannot be closed
    # without OS-level locking, and the moved-aside original is kept until the very end.)
    try:
        changed = _snapshot(src) != snap
    except OSError:
        changed = True
    if changed:
        return fail("The original changed while converting, so nothing was replaced.")
    if not redo and ((final != src and final.exists()) or (not delete_original and not hold
                                                           and kept_name.exists())):
        return fail("A file appeared where the new one was going, so nothing was changed.")
    for item in packed:
        try:
            same = _sidecar_snapshot(item.sidecar.path) == item.snapshot
        except OSError:
            same = False
        if not same:
            return fail(_SUBS_CHANGED, item.sidecar.path.name)
    if redo:
        return ConvertResult(True, "Re-encoded from the held original.", final,
                             warnings=warnings, original_path=src,
                             original_size=src_info.size_bytes)

    # (7) replace. The original is moved aside (never overwritten) whenever its name is reused.
    moved: Path | None = None
    if hold:
        moved = aside  # the old video is only ever renamed in its own folder first
    elif not delete_original:
        moved = kept_name
    elif final == src:
        moved = aside
    if moved is not None:
        try:
            os.replace(src, moved)
        except OSError as e:
            return fail("The original could not be renamed, so nothing was changed.", str(e))
    try:
        _publish(staged, final)
    except OSError as e:
        note = _restore(moved, src) if moved else ""
        return fail("The new file could not be put in place, so the original was kept." + note, str(e))

    # (8) check what is now at the final path against the verified file
    try:
        final_info = probe(final)
        bad = verify(verified_source, final_info, codec, plan, options.output_bit_depth)
        if final_info.size_bytes != good_size:
            bad.append("The new file changed after it was checked.")
        detail = " ".join(bad)
    except ProbeError as e:
        bad, detail = ["unreadable"], str(e)
    if bad:
        _remove(final)
        note = _restore(moved, src) if moved else ""
        return fail("The new file did not check out, so the original was kept." + note, detail)

    movable = packed if options.move_subtitles else []
    if hold:
        return _finish_hold(src, final, moved, review_dir, library_roots, src_info,
                            final_info, warnings, on_held, held_is_ours, movable, on_sidecar,
                            len(plan.subtitles) if movable else 0)
    if movable:
        warnings.append(_SUBS_NOT_MOVED)

    both_remain = not delete_original
    if delete_original:
        old = moved if moved is not None else src
        try:
            os.remove(old)
        except OSError as e:
            both_remain = True
            if moved is not None:
                warnings.append(f"The original could not be deleted and is saved as {moved}.")
            else:
                warnings.append("The original could not be deleted and is still there.")
            warnings.append(str(e))
    if not delete_original:
        warnings.append(_BOTH_KEPT_WARNING)
    elif src_info.nlink > 1 and not both_remain:
        warnings.append(_HARDLINK_WARNING)
    if both_remain or src_info.nlink > 1:
        saved = 0
    else:
        saved = src_info.size_bytes - final_info.size_bytes
    return ConvertResult(True, "Converted.", final, saved, warnings,
                         original_path=src, original_size=src_info.size_bytes)


_LINKED_WARNING = ("This file is linked to another copy, so deleting it will not free space "
                   "until the other copy is gone.")


def _move_sidecars(packed, src, final, held_video, review_dir, library_roots, on_sidecar,
                   warnings, first_track) -> None:
    """Move the packed subtitle files to the waiting folder, each recorded before it leaves
    its place. One that cannot move stays, with a warning; nothing here fails the job."""
    shared = shares_subtitles(src, (final.name,))
    counts = _subtitle_packets(final)  # the packed tracks follow the kept ones, in order
    for track, item in enumerate(packed, start=first_track):
        path = item.sidecar.path
        left = f"The subtitle file {path.name} was left where it is"
        if on_sidecar is None:
            warnings.append(f"{left}, because the move could not be recorded.")
        elif shared:
            warnings.append(f"{left}, because another video with the same name uses it.")
        elif item.runs_past_end:
            warnings.append(f"{left}, because it has lines after the video ends that are not "
                            "in the new video.")
        elif track >= len(counts) or counts[track] < item.lines:
            warnings.append(f"{left}, because not all of its lines could be found in the new "
                            "video.")
        else:
            try:
                if _sidecar_snapshot(path) != item.snapshot:
                    warnings.append(f"{left}, because it changed after it was copied into the "
                                    "new video.")
                    continue
                size = item.snapshot[0]

                def record(placed: Path, path=path, size=size) -> None:
                    try:
                        on_sidecar(held_video, path, placed, size)
                    except Exception as err:
                        raise HoldRecordError(str(err)) from err

                held, removed = move_to_review(
                    path, mirror_path(review_dir, library_roots, path), before_remove=record)
                if not removed:
                    warnings.append(f"A copy of {path.name} is in the waiting folder, but the "
                                    "file could not be removed from its old place.")
            except Exception as e:
                warnings.append(f"{left}, because it could not be moved to the waiting folder "
                                f"({e}).")


def _finish_hold(src, final, aside, review_dir, library_roots, src_info, final_info,
                 warnings, on_held=None, held_is_ours=None, movable=(),
                 on_sidecar=None, first_track=0) -> ConvertResult:
    """Last step of hold mode: the aside goes to the waiting folder. If that fails the old
    video is renamed to "<name>.original" beside the new one, so nothing is ever lost."""
    linked = src_info.nlink > 1

    def record(placed: Path) -> None:
        # runs after the copy is verified and BEFORE the aside is removed, so a crash can
        # never leave a held file that nothing knows about
        if on_held is None:
            return
        try:
            on_held(src, placed, final, src_info.size_bytes)
        except Exception as err:
            raise HoldRecordError(str(err)) from err

    try:
        held, removed = move_to_review(aside, mirror_path(review_dir, library_roots, src),
                                       before_remove=record, is_ours=held_is_ours)
    except HoldRecordError as e:
        # nothing was removed: make the old video safe at once as "<name>.original"
        warnings.append(str(e))
        if movable:
            warnings.append(_SUBS_NOT_MOVED)
        kept = src.with_name(src.name + ".original")
        if os.path.lexists(kept):
            kept = aside.with_name(aside.name.replace(HOLD_MARK, ".original"))
        try:
            os.replace(aside, kept)
        except OSError:
            kept = aside  # still a ".forge-hold" file: start-up never deletes it
        return ConvertResult(False, "The old video could not be recorded, so it was left next "
                             f"to the new one as {kept.name}.", final, 0, warnings,
                             original_path=src, original_size=src_info.size_bytes)
    except Exception as e:
        kept = src.with_name(src.name + ".original")
        try:
            if os.path.lexists(kept):
                raise FileExistsError(str(kept))
            os.replace(aside, kept)
            where = kept
        except OSError:
            where = aside
        if where == kept:
            warnings.append("The old video could not be moved to the waiting folder, so it was "
                            f"left next to the new one as {kept.name}.")
        else:
            warnings.append("The old video could not be moved to the waiting folder, so it was "
                            f"left next to the new one as {aside.name}.")
        warnings.append(str(e))
        if movable:
            warnings.append(_SUBS_NOT_MOVED)
        return ConvertResult(True, "Converted.", final, 0, warnings,
                             original_path=src, original_size=src_info.size_bytes)
    warnings.append(_HELD_WARNING)
    if linked:
        warnings.append(_LINKED_WARNING)
    if not removed:
        warnings.append(f"A second copy of the old video could not be removed from {aside}.")
    if movable:
        _move_sidecars(movable, src, final, held, review_dir, library_roots, on_sidecar,
                       warnings, first_track)
    return ConvertResult(True, "Converted.", final, 0, warnings, held_path=held,
                         original_path=src, original_size=src_info.size_bytes, linked=linked)


VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".wmv", ".webm", ".mpg"}


def path_key(path) -> str:
    return os.path.normcase(os.path.realpath(path))


ROOT_SKIP_DIRS = {"appdata", "system", "domains", "isos"}


def skip_dir(name: str, at_root: bool) -> bool:
    """Cheap guard for huge roots like /mnt/user: hidden folders always, server folders at root."""
    return name.startswith(".") or (at_root and name.lower() in ROOT_SKIP_DIRS)


def cleanup_stale_temp(temp_dir: Path, library_roots: list[Path],
                       report: list[str] | None = None,
                       restore_for: set[str] | None = None,
                       review_dir: Path | None = None,
                       on_held: Callable[[Path, Path, Path, int], None] | None = None,
                       hold_old: bool = False,
                       is_ours: Callable[[Path], bool] | None = None) -> int:
    """Remove leftover ".forge-tmp" files from earlier runs. Returns how many were removed.

    Call at start-up ONLY, before any job runs (it would delete a running job's files).
    ".forge-old" files (an original moved aside during a replace) are removed only when the
    converted file exists and probes OK; if the original's name is free they are renamed
    back instead. With `review_dir` they are MOVED into the waiting folder instead of being
    deleted and reported through on_held(original_path, held_path, final_path, size_old).
    Otherwise they are left alone and described in `report`.
    A kept "X.ext.original" is renamed back to X.ext only when X.ext is in `restore_for`
    (path_key of sources whose job was running when the app stopped); default: never.
    The waiting folder is never treated as library: when it sits inside a library folder it
    is skipped there, and only its stale ".forge-tmp" files are removed.
    """
    removed = 0
    review = Path(review_dir) if review_dir else None
    scan_roots = [(Path(temp_dir), "temp")] + [(Path(r), "library") for r in library_roots]
    if review is not None:
        scan_roots.append((review, "review"))
    for root, kind in scan_roots:
        if not root.is_dir():
            continue
        for dirpath, dirs, files in os.walk(root):
            if kind != "review":
                dirs[:] = [d for d in dirs
                           if not skip_dir(d, kind == "library" and Path(dirpath) == root)
                           and not (review is not None and inside(Path(dirpath) / d, review))]
            for name in files:
                full = Path(dirpath) / name
                if kind == "review":
                    if TEMP_MARK in name:
                        removed += _remove_counted(full)
                    continue
                if name.endswith(".original") and OLD_MARK not in name and TEMP_MARK not in name:
                    _restore_kept_original(full, report, restore_for)
                elif TEMP_MARK in name:
                    removed += _remove_counted(full)
                elif HOLD_MARK in name:
                    _settle_hold(full, report, None if hold_old else review, library_roots,
                                 on_held, is_ours)
                elif OLD_MARK in name:
                    removed += _settle_old(full, report)
                elif name.endswith(NEW_MARK):
                    _settle_new(full, report)
    return removed


def _remove_counted(path: Path) -> int:
    try:
        os.remove(path)
        return 1
    except OSError:
        return 0


def _settle_new(aside: Path, report: list[str] | None) -> None:
    """A crash while putting an original back leaves the converted file as "X.<tag>.forge-new".
    Give it its own name back when that name is free; otherwise leave it and say so."""
    orig = aside.with_name(aside.name[: -len(NEW_MARK)].rsplit(".", 1)[0])
    if not orig.exists():
        try:
            os.replace(aside, orig)
            if report is not None:
                report.append(f"Put the converted video back as {orig}.")
            return
        except OSError:
            pass
    if report is not None:
        report.append(f"Left {aside} alone: it may be the converted video.")


def _restore_kept_original(kept: Path, report: list[str] | None,
                           restore_for: set[str] | None = None) -> None:
    """A crash between the two renames in keep mode leaves only "X.ext.original".

    Only restored for a video name whose job was running at start-up; anything else
    (other files, or a movie another tool renamed or deleted) is left alone.
    """
    orig = kept.with_name(kept.name[: -len(".original")])
    restorable = (orig.suffix.lower() in VIDEO_EXTENSIONS
                  and bool(restore_for) and path_key(orig) in restore_for
                  and not orig.exists() and not orig.with_suffix(".mkv").exists())
    if restorable:
        try:
            os.replace(kept, orig)
        except OSError:
            return
        if report is not None:
            report.append(f"Put the original back as {orig}.")
    elif report is not None and orig.suffix.lower() in VIDEO_EXTENSIONS and not orig.exists() \
            and not orig.with_suffix(".mkv").exists():
        report.append(f"Left {kept} alone: no conversion was running for it.")


def _settle_old(old: Path, report: list[str] | None, *_ignored) -> int:
    """A delete-mode aside ("<name>.<tag>.forge-old"): removed once the converted file probes
    OK; if the original's name is free it is renamed back instead; else left alone."""
    # name is "<original name>.<tag>.forge-old"
    orig = old.with_name(old.name.split(OLD_MARK)[0].rsplit(".", 1)[0])
    final = orig.with_suffix(".mkv")
    final_ok = _probe_ok(final)
    try:
        if final_ok:
            os.remove(old)
            return 1
        if not orig.exists():
            os.replace(old, orig)
            if report is not None:
                report.append(f"Put the original back as {orig}.")
            return 0
    except OSError:
        pass
    if report is not None:
        report.append(f"Left {old} alone: it may be the only copy of the original.")
    return 0


def _probe_ok(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        probe(path)
        return True
    except ProbeError:
        return False


def _settle_hold(old: Path, report: list[str] | None, review_dir: Path | None = None,
                 library_roots=(), on_held=None, is_ours=None) -> None:
    """A hold-mode aside ("<name>.<tag>.forge-hold") is NEVER deleted. With a ready waiting
    folder it is moved in (recorded before it is removed); in any other state, or if that
    fails, it is renamed to "<name>.original" (or "<name>.<tag>.original" if taken)."""
    orig = old.with_name(old.name.split(HOLD_MARK)[0].rsplit(".", 1)[0])
    final = orig.with_suffix(".mkv")
    final_ok = _probe_ok(final)
    try:
        if not final_ok:
            if not orig.exists():
                os.replace(old, orig)
                if report is not None:
                    report.append(f"Put the original back as {orig}.")
                return
        elif review_dir is not None:
            size_old = os.path.getsize(old)

            def record(placed: Path) -> None:
                if on_held is None:
                    return
                try:
                    on_held(orig, placed, final, size_old)
                except Exception as e:
                    raise HoldRecordError(str(e)) from e

            held, removed = move_to_review(old, mirror_path(review_dir, library_roots, orig),
                                           before_remove=record, is_ours=is_ours)
            if report is not None:
                if removed:
                    report.append(f"Moved the old video to the waiting folder as {held}.")
                else:
                    report.append(f"Copied the old video to the waiting folder as {held}, but "
                                  f"{old} could not be removed; it is kept and tried again at "
                                  "the next start.")
            return
    except Exception:
        pass
    if not old.exists():
        return
    kept = orig.with_name(orig.name + ".original")
    if os.path.lexists(kept):
        kept = old.with_name(old.name.replace(HOLD_MARK, ".original"))
    try:
        os.replace(old, kept)
        if report is not None:
            report.append(f"Kept the old video next to the new one as {kept.name}.")
    except OSError:
        if report is not None:
            report.append(f"Left {old} alone: it may be the only copy of the original.")
