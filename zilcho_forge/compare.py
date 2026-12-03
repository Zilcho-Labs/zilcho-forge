"""Pictures and short clips for comparing a waiting original with its new video.

Everything made here is a temporary copy under the temp folder. The two videos are only read.
"""
import logging
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import quality
from .convert import _colour_tags, check_output_depth
from .ffmpeg_cmd import build_command
from .probe import ProbeError, probe
from .runner import run_ffmpeg

log = logging.getLogger(__name__)

MOMENTS = (0.1, 0.3, 0.5, 0.7, 0.9)
CLIP_S = 10
SIDES = ("original", "new")
KINDS = ("png", "mp4")
# HDR pictures look grey and flat on a normal screen without this; the result is approximate
_HDR = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
        "zscale=t=bt709:m=bt709:r=tv")


class CompareError(Exception):
    """A plain-words reason shown to the user."""


class Comparer:
    def __init__(self, temp_dir: Path, review):
        self._root = Path(temp_dir) / "compare"
        self._review = review
        self._lock = threading.RLock()  # one piece of work at a time
        self._open: dict[int, dict] = {}
        self._previewing = False

    def wipe(self) -> None:
        """Remove every temporary copy (at start-up)."""
        with self._lock:
            self._open.clear()
            shutil.rmtree(self._root, ignore_errors=True)

    def close(self, item_id: int) -> None:
        with self._lock:
            self._open.pop(item_id, None)
            shutil.rmtree(self._root / str(int(item_id)), ignore_errors=True)

    def open(self, item_id: int) -> dict:
        with self._lock:
            self.close(item_id)
            original, new = self._files(item_id)
            try:
                info = probe(new)
                version = self._versions(original, new)
            except (ProbeError, OSError):
                raise CompareError("The new video could not be read.") from None
            if not info.duration_s > 0:
                raise CompareError("The length of this video could not be read.")
            moments = [round(info.duration_s * p, 3) for p in MOMENTS]
            self._open[item_id] = {"moments": moments, "offsets": {},
                                   "hdr": info.hdr or info.dolby_vision,
                                   "files": (original, new), "version": version}
            return {"moments": [{"index": n, "seconds": s} for n, s in enumerate(moments)],
                    "hdr": self._open[item_id]["hdr"], "clip_seconds": CLIP_S}

    def _files(self, item_id: int) -> tuple[Path, Path]:
        """The original and new video of an item that is really waiting."""
        original, new, problem = self._review.files(item_id)
        if problem:
            raise CompareError(problem)
        return original, new

    def _session(self, item_id: int, index: int) -> dict:
        session = self._open.get(item_id)
        if session is None or not 0 <= index < len(session["moments"]):
            raise CompareError("Open the comparison again.")
        files = self._files(item_id)
        try:
            version = self._versions(*files)
        except OSError:
            raise CompareError("These videos changed. Open the comparison again.") from None
        if files != session["files"] or version != session["version"]:
            raise CompareError("These videos changed. Open the comparison again.")
        return session

    @staticmethod
    def _versions(*files: Path):
        return tuple((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
                     for s in (p.stat() for p in files))

    def path(self, item_id: int, index: int, side: str, kind: str) -> Path:
        """A still picture (made when first asked for) or a clip made earlier."""
        if side not in (*SIDES, "test") or kind not in KINDS:
            raise CompareError("That picture is not available.")
        with self._lock:
            session = self._session(item_id, index)
            out = self._root / str(int(item_id)) / f"{index}-{side}.{kind}"
            if side == "test" and (session.get("test_index") != index or not out.is_file()):
                raise CompareError("Make a test encode for this moment first.")
            if not out.is_file():
                if kind != "png":
                    raise CompareError("Make the clip first.")
                self._make(session, index, side, out)
            return out

    def preview(self, item_id: int, index: int, codec, encoder, device, options, threads) -> str:
        """Start one picture-only test from the held original."""
        with self._lock:
            session = self._session(item_id, index)
            if self._previewing:
                raise CompareError("Another test encode is running. Try again when it finishes.")
            self._root.mkdir(parents=True, exist_ok=True)
            self._previewing = True
            preview_id = uuid.uuid4().hex
            session["preview"] = {"id": preview_id, "status": "running"}
            threading.Thread(target=self._encode_preview,
                             args=(item_id, index, session, codec, encoder, device, options, threads),
                             name="forge-review-test", daemon=True).start()
            return preview_id

    def preview_state(self, item_id: int) -> dict:
        with self._lock:
            session = self._open.get(item_id)
            if session is None or "preview" not in session:
                raise CompareError("Make a test encode for this moment first.")
            return session["preview"].copy()

    def _encode_preview(self, item_id, index, session, codec, encoder, device, options, threads):
        try:
            original, current = session["files"]
            start = session["moments"][index]
            cancelled = lambda: self._open.get(item_id) is not session
            with tempfile.TemporaryDirectory(prefix="test-", dir=self._root) as tmp:
                work = Path(tmp)
                encoded = work / "encoded.mkv"
                info = probe(original)
                try:
                    check_output_depth(info, codec, options)
                except ValueError as e:
                    raise CompareError(str(e)) from None
                cmd = build_command(original, encoded, codec, encoder, threads, device,
                                    bit_depth=info.bit_depth, options=options,
                                    colour=_colour_tags(original) if info.hdr else None,
                                    start=start, seconds=CLIP_S, picture_only=True)
                began = time.monotonic()
                result = run_ffmpeg(cmd, CLIP_S, should_cancel=cancelled, timeout=180)
                elapsed = time.monotonic() - began
                if result.returncode or result.cancelled or result.timed_out:
                    log.info("compare test encode: %s", result.stderr[-400:])
                    raise CompareError("The test encode could not finish with those settings.")
                if options.output_bit_depth is not None and probe(encoded).bit_depth != options.output_bit_depth:
                    raise CompareError(f"The test encoder did not produce {options.output_bit_depth}-bit video.")
                skip = skip_frames(session["offsets"], index, original, current, start, "original",
                                   cancelled)
                copies = [work / f"{index}-test.{kind}" for kind in KINDS]
                for copy in copies:
                    make_copy(encoded, 0, skip, info.hdr or info.dolby_vision, copy, cancelled)
                with self._lock:
                    if cancelled() or self._session(item_id, index) is not session:
                        raise CompareError("Open the comparison again.")
                    folder = self._root / str(item_id)
                    folder.mkdir(parents=True, exist_ok=True)
                    for copy in copies:
                        copy.replace(folder / copy.name)
                    old_index = session.get("test_index")
                    if old_index is not None and old_index != index:
                        for kind in KINDS:
                            (folder / f"{old_index}-test.{kind}").unlink(missing_ok=True)
                    session["test_index"] = index
                    session["preview"].update(status="ready", seconds=round(elapsed, 1),
                                              bytes=encoded.stat().st_size)
        except CompareError as e:
            with self._lock:
                session["preview"].update(status="failed", reason=str(e))
        except Exception as e:
            log.warning("compare test encode could not be prepared: %s", e)
            with self._lock:
                session["preview"].update(status="failed", reason="The test encode could not be prepared.")
        finally:
            with self._lock:
                self._previewing = False

    def clip(self, item_id: int, index: int) -> None:
        with self._lock:
            session = self._session(item_id, index)
            for side in SIDES:
                out = self._root / str(int(item_id)) / f"{index}-{side}.mp4"
                if not out.is_file():
                    self._make(session, index, side, out)

    def _make(self, session: dict, index: int, side: str, out: Path) -> None:
        original, new = session["files"]
        start = session["moments"][index]
        skip = skip_frames(session["offsets"], index, original, new, start, side)
        make_copy(session["files"][SIDES.index(side)], start, skip, session["hdr"], out)


def skip_frames(offsets: dict, index: int, original: Path, new: Path, start: float,
                side: str, should_cancel=None) -> int:
    """Frames to drop from this side so both show the same picture. `offsets` remembers what
    was found for each moment."""
    if index not in offsets:
        try:
            found = quality.best_offset(new, original, start, should_cancel)
            if should_cancel and should_cancel():
                return 0  # not remembered: nothing was really measured
            offsets[index] = found or 0
        except OSError:  # no comparing tool: take both as they are
            offsets[index] = 0
    return max(0, offsets[index] if side == "new" else -offsets[index])


def make_copy(source: Path, start: float, skip: int, hdr: bool, out: Path,
              should_cancel=None) -> None:
    """A still picture (.png) or short clip (.mp4) of `source` from `start` seconds."""
    clip = out.suffix == ".mp4"
    chain = [f"trim=start_frame={skip}", "setpts=PTS-STARTPTS"]
    if clip:
        chain.append("scale='min(1280,iw)':-2")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name("part-" + out.name)
    # without the HDR step if this ffmpeg cannot do it: a flat picture beats none
    for extra in ([[_HDR], []] if hdr else [[]]):
        filters = ",".join([*chain, *extra, "format=yuv420p" if clip else "format=rgb24"])
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-v", "error",
               "-ss", f"{start:.3f}"]
        if clip:
            cmd += ["-t", str(CLIP_S + 1)]
        cmd += ["-i", str(source), "-map", "0:V:0", "-vf", filters]
        if clip:
            cmd += ["-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-c:a", "aac", "-ac", "2", "-t", str(CLIP_S), "-movflags", "+faststart"]
        else:
            cmd += ["-frames:v", "1"]
        try:
            done = run_ffmpeg([*cmd, str(part)], 0, should_cancel=should_cancel,
                              timeout=600)
        except OSError:
            done = None
        if done and done.returncode == 0 and part.is_file() and part.stat().st_size:
            part.replace(out)
            return
        log.info("compare: %s", done.stderr[-400:] if done else "ffmpeg did not start")
        part.unlink(missing_ok=True)
        if should_cancel and should_cancel():
            break
    raise CompareError("That part of the video could not be prepared.")
