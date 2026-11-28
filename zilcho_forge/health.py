"""Library health: a quick report from the scan records, and an optional damage check that
reads whole files. Everything here only reports; nothing in the library is changed."""
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import naming
from .config import Settings
from .db import Database, FileRow
from .runner import run_ffmpeg
from .tracks import find_sidecars, folder_entries

log = logging.getLogger(__name__)

LIMIT = 200          # entries listed per section; the counts are always complete
# A file did not play through when it stops this far (part of its length, and at least a
# second) before its stated end. Sound or subtitles often run slightly past the picture.
_SHORT = 0.1
_NOISE = ("set_mempolicy:",)
UNPLAYABLE = "unplayable"
ERRORS = "errors"
OK = "ok"


def _section(entries: list[dict]) -> dict:
    return {"count": len(entries), "files": entries[:LIMIT]}


def _languages(row: FileRow, kind: str) -> set[str]:
    return {t.language for t in row.tracks or [] if t.kind == kind}


def report(db: Database, roots: list[Path], audio_langs: list[str] | None,
           sub_langs: list[str] | None) -> dict:
    """`audio_langs`/`sub_langs` are the languages the user keeps; empty or None means that
    check is not made. A video counts as missing a language only when it has none of them."""
    rows = {r.path: r for root in roots for r in db.files_under(root)}
    unreadable, no_audio, missing_audio, missing_subs = [], [], [], []
    formats: dict[str, list[int]] = {}
    same: dict[str, list[FileRow]] = {}
    folders: dict[Path, list] = {}
    unscanned = 0
    for row in rows.values():
        if row.video_codec == "unknown":
            unreadable.append({"path": row.path, "note": row.fail_reason})
            continue
        count = formats.setdefault(row.video_codec, [0, 0])
        count[0] += 1
        count[1] += row.size_bytes
        key = naming.identity(Path(row.path).stem)
        if key:
            same.setdefault(key, []).append(row)
        if row.tracks is None:
            unscanned += 1
            continue
        audio = _languages(row, "audio")
        if not any(t.kind == "audio" for t in row.tracks):
            no_audio.append({"path": row.path, "note": ""})
        elif audio_langs and not audio & set(audio_langs) and audio != {"und"}:
            missing_audio.append({"path": row.path, "note": ", ".join(sorted(audio))})
        if sub_langs:
            subs = _languages(row, "subtitle")
            if subs & set(sub_langs) or "und" in subs:
                continue
            video = Path(row.path)
            if video.parent not in folders:
                folders[video.parent] = folder_entries(video.parent)
            beside = {s.language for s in find_sidecars(video, folders[video.parent])}
            if beside & set(sub_langs) or "und" in beside:
                continue
            missing_subs.append({"path": row.path, "note": ", ".join(sorted(subs | beside))})
    groups = []
    for key, found in sorted(same.items()):
        if len(found) > 1:
            groups.append({"name": Path(found[0].path).stem,
                           "files": [{"path": r.path, "size": r.size_bytes} for r in found]})
    for section in (unreadable, no_audio, missing_audio, missing_subs):
        section.sort(key=lambda e: e["path"].lower())
    return {
        "total": len(rows), "unscanned": unscanned,
        "unreadable": _section(unreadable), "no_audio": _section(no_audio),
        "missing_audio": _section(missing_audio), "missing_subtitles": _section(missing_subs),
        "duplicates": {"count": len(groups), "groups": groups[:LIMIT]},
        "formats": [{"format": f, "files": n, "bytes": size} for f, (n, size)
                    in sorted(formats.items(), key=lambda kv: (-kv[1][0], kv[0]))],
        "languages": {"audio": list(audio_langs or []), "subtitles": list(sub_langs or [])},
    }


def check_file(path: Path, duration_s: float, threads: int, on_progress=None,
               should_cancel=None) -> tuple[str, str] | None:
    """Read all of the picture and sound. Returns (result, detail), or None when no verdict
    was reached (cancelled or out of time)."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-progress", "pipe:1", "-threads", str(threads),
           "-i", str(path), "-map", "0:V:0", "-map", "0:a?", "-enc_time_base:v", "1:1000000",
           "-f", "null", "-"]
    done = run_ffmpeg(cmd, duration_s, on_progress, should_cancel,
                      timeout=max(900, int(duration_s * 4)))
    if done.cancelled or done.timed_out:
        return None
    lines = [line for line in done.stderr.strip().splitlines()
             if not line.startswith(_NOISE)]
    detail = "\n".join(lines[-5:])
    short = duration_s > 0 and duration_s - done.seconds > max(1.0, duration_s * _SHORT)
    if done.returncode != 0 or done.frames == 0 or short:
        return UNPLAYABLE, detail or "It stops before the end."
    return (ERRORS, detail) if lines else (OK, "")


def _readable(path: Path) -> bool:
    """False when the file cannot be opened, for example because its drive is away."""
    try:
        with open(path, "rb") as f:
            return bool(f.read(1))
    except OSError:
        return False


class DamageCheck:
    """One damage check at a time, in a background thread. It waits while a conversion runs,
    and remembers what it has checked so a later run carries on."""

    def __init__(self, db: Database, settings: Settings,
                 busy: Callable[[], bool] | None = None, check=check_file,
                 wait_s: float = 2.0, hold: Callable[[], str] | None = None):
        self._hold = hold  # a non-empty answer (the schedule) says why to wait
        self._db = db
        self._settings = settings
        self._busy = busy or (lambda: db.count_jobs("running") > 0)
        self._check = check
        self._wait_s = wait_s
        self._lock = threading.Lock()
        self._paused = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._progress = self._blank(False)

    @staticmethod
    def _blank(running: bool) -> dict:
        return {"running": running, "paused": False, "waiting": False, "hold_reason": "",
                "cancelled": False,
                "current": "", "file_progress": 0.0, "total": 0, "done": 0, "skipped": 0,
                "problems": 0, "started": time.time() if running else None, "finished": None}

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
            self._thread = threading.Thread(target=self._run, args=(list(paths), again, stop),
                                            name="forge-damage-check", daemon=True)
        self._thread.start()
        return True

    def pause(self) -> bool:
        """Takes effect after the file being checked."""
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
                    if row.video_codec != "unknown":  # already listed as unreadable
                        rows.setdefault(row.path, row)
            self._set(total=len(rows))
            done = skipped = problems = 0
            for row in rows.values():
                while not stop.is_set():
                    busy = self._busy()
                    held = "" if busy or self._hold is None else self._hold()
                    self._set(waiting=busy and not self._paused,
                              hold_reason="" if self._paused else held)
                    if not busy and not held and not self._paused:
                        break
                    stop.wait(self._wait_s)
                if stop.is_set():
                    break
                self._set(current=row.path, file_progress=0.0)
                try:
                    result = self._one(row, again, stop)
                except Exception:
                    log.exception("could not check %s", row.path)
                    result = None
                if stop.is_set():
                    break
                done += 1
                skipped += result is None
                problems += result in (ERRORS, UNPLAYABLE)
                self._set(done=done, skipped=skipped, problems=problems)
        finally:
            self._set(running=False, paused=False, waiting=False, hold_reason="", current="",
                      file_progress=0.0, cancelled=stop.is_set(), finished=time.time())

    def _one(self, row: FileRow, again: bool, stop: threading.Event) -> str | None:
        """Check one file and record the verdict. None: skipped or no verdict."""
        path = Path(row.path)
        try:
            before = path.stat()
        except OSError:
            return None
        old = self._db.check_for(row.path)
        if not again and old and (old["size_bytes"], old["mtime"]) == (before.st_size,
                                                                       before.st_mtime):
            return None
        verdict = self._check(path, row.duration_s, self._settings.threads,
                              lambda f: self._set(file_progress=f), stop.is_set)
        if verdict is None:
            return None
        try:
            after = path.stat()
        except OSError:
            return None  # gone while being read: say nothing about it
        if (after.st_size, after.st_mtime) != (before.st_size, before.st_mtime):
            return None
        if verdict[0] != OK and not _readable(path):
            return None
        self._db.save_check(row.path, after.st_size, after.st_mtime, *verdict)
        return verdict[0]

    def results(self) -> dict:
        checked, problems = self._db.check_counts()
        return {"checked": checked, "problem_count": problems,
                "problems": [{"path": c["path"], "result": c["result"], "detail": c["detail"],
                              "checked_at": c["checked_at"]}
                             for c in self._db.problem_checks(LIMIT)]}
