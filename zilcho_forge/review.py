"""The waiting-to-delete folder: old videos wait here until the user deletes or restores them.

Everything is driven by item ids from the database. The service only ever removes the
recorded held file (after proving it sits inside the waiting folder) and only ever writes
inside a library folder when putting an original back.
"""
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .db import Database, JobRow, ReviewRow
from .probe import ProbeError, probe
from . import rename, safemove
from .safemove import (NEW_MARK, TEMP_MARK, copy_verified, inside, prune_empty_dirs,
                       publish_exclusive, remove_quiet, strictly_inside)
from .tracks import SIDECAR_EXTENSIONS, find_sidecars, sidecar_from_name

log = logging.getLogger(__name__)

NOT_FOUND = "That item was not found."
NOT_WAITING = "That video is no longer waiting, so nothing was changed."
NOT_CONFIGURED = "No waiting folder is set up, so nothing was changed."
HELD_MISSING = "The old video is no longer in the waiting folder."
HELD_UNSAFE = "That file is not inside the waiting folder, so it was not touched."
NEW_NOT_THERE = ("The new video is not where it was left (it may have been renamed or removed). "
                 "Check it first. If you are sure it is safe, use 'Delete Anyway'.")
ROOT_ERROR = "The waiting folder cannot be your media folder."
NOT_AVAILABLE = "The waiting folder is not available right now (is the drive connected?)"
STARTING = "Still starting up. Try again in a moment."
NOT_OURS = ("The video in your library is not the one Forge made (it may have been replaced "
            "or upgraded). Nothing was changed. Move the upgraded video out of that folder first "
            "if you want the original back, or copy the original out of the waiting folder "
            "by hand.")
HELD_CHANGED = "The held copy changed size since it was moved, so it was not touched."
NOT_MISSING = "Only a video marked Missing can be removed from the list."
BACK_AGAIN = "The old video is back in the waiting folder, so it stays in the list."
DELETE_REAPPEARED = ("A file with the original’s name and size was found after deletion. "
                     "Forge locked it for review. Compare it, then unlock it to retry deletion.")
REMOVED = "Removed from the list. No files were touched."
ORPHAN_NOTE = "found in the waiting folder"
MARKER_NAME = ".forge-waiting-folder"
MARKER_META = "review_marker"
MARKER_WARNING = ("The waiting folder looks empty or different from before (is the drive "
                  "connected? Is it another Forge's folder?). Forge will not move or delete "
                  "anything until it is back. If you deliberately chose this folder, press "
                  "'Reset Waiting Folder Check' to take it over.")
FOREIGN_WARNING = ("The waiting folder already has files in it that Forge did not put there. "
                   "Choose an empty folder for it.")
RESET_BLOCKED = ("This folder already has things in it (waiting videos, a Forge marker or other "
                 "files). If you deliberately chose it, confirm 'Reset Waiting Folder Check' to "
                 "take it over. Forge will only add its marker and will never touch the files that are already there.")
NOT_MOUNTED = ("The waiting folder is not connected to a folder on your server, so it would be "
               "lost when the container restarts. Add the path mapping for it in the template.")
_IS_WINDOWS = os.name == "nt"


def _device_of(path) -> int:
    return os.stat(path).st_dev


def mount_ok(review: Path) -> bool:
    """For REVIEW_REQUIRE_MOUNT: the folder must be a real mount (or on another device than
    "/"), never part of the container's own layer. Not checked on Windows."""
    if _IS_WINDOWS:
        return True
    try:
        return os.path.ismount(review) or _device_of(review) != _device_of("/")
    except OSError:
        return False


STATUS_TTL = 60.0  # seconds a readiness check is reused by list calls (spares sleeping disks)
_CACHE: dict[tuple, tuple[float, object]] = {}
_CACHE_LOCK = threading.Lock()


_JUNK_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
_JUNK_DIRS = {"@eadir"}
DIFFERENT_FOLDER = ("This old video belongs to a different waiting folder, so Forge will not "
                    "touch it.")
NOT_RECORDED = ("Forge does not know which video this belongs to, so it will not touch it.")
CHANGED_NOTE = "The waiting folder was changed."


def _is_own_name(name: str) -> bool:
    """Forge's own bookkeeping and operating-system junk: never counted as "files in there"."""
    return (name == MARKER_NAME or name.startswith(".forge-write-test") or TEMP_MARK in name
            or name.lower() in _JUNK_NAMES)


def _other_files(review: Path):
    """Regular files in the waiting folder that are not Forge's own or junk (a generator)."""
    for dirpath, dirs, files in os.walk(review):
        dirs[:] = [d for d in dirs if d.lower() not in _JUNK_DIRS]
        for name in files:
            if not _is_own_name(name):
                yield Path(dirpath) / name


def _has_other_files(review: Path) -> bool:
    return next(_other_files(review), None) is not None


def invalidate_status_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _marker_state(db: Database, review: Path) -> str:
    """"ok", "marker" (not the folder Forge knows) or "foreign" (a non-empty folder Forge
    never set up). A marker is created only in an empty folder with nothing recorded."""
    marker = review / MARKER_NAME
    recorded = db.get_meta(MARKER_META)
    try:
        on_disk = marker.read_text(encoding="utf-8").strip() if marker.is_file() else ""
    except OSError:
        on_disk = ""
    if recorded is not None:
        return "ok" if on_disk and on_disk == recorded else "marker"
    if on_disk:
        return "marker"  # another Forge's marker is never adopted
    if db.count_review("waiting") + db.count_review("missing") > 0:
        return "marker"
    if _has_other_files(review):
        return "foreign"
    return "ok" if _write_marker(db, review) else "marker"


def _write_marker(db: Database, review: Path) -> bool:
    new_id = uuid.uuid4().hex
    try:
        (review / MARKER_NAME).write_text(new_id, encoding="utf-8")
    except OSError:
        return False
    db.set_meta(MARKER_META, new_id)
    return True


def review_status(settings: Settings, db: Database, use_cache: bool = False) -> tuple[str, str]:
    """(state, plain warning). State: "off" (not configured), "unwritable" (old .original
    behaviour applies), "marker" / "foreign" (not the folder Forge knows: do nothing) or
    "ready". `use_cache` lets list calls reuse a check made within STATUS_TTL seconds; anything
    that changes or deletes files always checks afresh."""
    if settings.review_dir is None:
        return "off", ""
    if not settings.review_ready:
        return "unwritable", settings.review_warning
    review = Path(settings.review_dir)
    key = (str(review), id(db))
    if use_cache and STATUS_TTL > 0:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
        if hit is not None and time.monotonic() - hit[0] < STATUS_TTL:
            return hit[1]
    if check_writable(review):
        result = ("unwritable", NOT_AVAILABLE)
    elif settings.review_require_mount and not mount_ok(review):
        result = ("unwritable", NOT_MOUNTED)
    else:
        st = _marker_state(db, review)
        result = {"ok": ("ready", ""), "marker": ("marker", MARKER_WARNING),
                  "foreign": ("foreign", FOREIGN_WARNING)}[st]
    if use_cache:
        with _CACHE_LOCK:
            _CACHE[key] = (time.monotonic(), result)
    return result


def check_writable(review: Path) -> str:
    """"" when the folder exists, is a folder and a small file can be written; else a reason."""
    probe_file = review / f".forge-write-test-{uuid.uuid4().hex[:8]}"
    try:
        if not review.is_dir():
            return "The folder does not exist."
        with open(probe_file, "xb") as w:
            w.write(b"ok")
            w.flush()
            os.fsync(w.fileno())
        probe_file.unlink()
    except OSError as e:
        remove_quiet(probe_file)
        return e.strerror or "error"
    return ""


def configure_review_dir(settings: Settings) -> None:
    """Validate and prepare settings.review_dir once at start-up.

    Raises ValueError when the folder is (or contains) a library folder. When the folder is
    merely unusable (cannot be created or written), review_ready stays False with a plain
    review_warning and the old keep-beside-the-file behaviour applies.
    """
    settings.review_ready = False
    settings.review_warning = ""
    if settings.review_dir is None:
        return
    if not Path(settings.review_dir).is_absolute():
        raise ValueError(f"REVIEW_DIR must be a full folder path (got {str(settings.review_dir)!r}).")
    try:
        review = Path(settings.review_dir).resolve()
    except (OSError, RuntimeError, ValueError):
        review = Path(settings.review_dir)
    settings.review_dir = review
    for root in settings.library_roots:
        try:
            r = Path(root).resolve()
        except (OSError, RuntimeError, ValueError):
            r = Path(root)
        if r == review or r.is_relative_to(review):
            raise ValueError(ROOT_ERROR)
    try:
        review.mkdir(parents=True, exist_ok=True)
        why = check_writable(review)
    except OSError as e:
        why = e.strerror or "error"
    if not why and settings.review_require_mount and not mount_ok(review):
        settings.review_warning = NOT_MOUNTED
        return
    if why:
        settings.review_warning = (
            f"The waiting folder ({review}) cannot be written to ({why}), so "
            "old videos are kept next to the new ones as .original files instead.")
        return
    settings.review_ready = True


@dataclass
class ReviewResult:
    ok: bool
    reason: str = ""
    code: str = ""  # "", "not_found", "status", "blocked"


class RedoError(Exception):
    pass


def _identity(path: Path) -> tuple[int, int, int, int]:
    st = path.lstat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


_LOCKS: dict[int, threading.Lock] = {}
_GUARD = threading.Lock()


def _item_lock(item_id: int) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(item_id, threading.Lock())


def record_sidecar(db: Database, held_video: Path, source: Path, held: Path,
                   size: int) -> None:
    """Note on a waiting video that a subtitle file is moving in with it. Raises when that
    video is no longer waiting, so the subtitle file then stays where it was."""
    item = db.review_item_by_held(held_video, ("waiting",))
    if item is None:
        raise LookupError("The old video is not listed as waiting.")
    with _item_lock(item.id):
        item = db.review_item(item.id)
        if item is None or item.status != "waiting":
            raise LookupError(NOT_WAITING)
        cars = [c for c in item.sidecars if c["held"] != str(held)]
        cars.append({"source": str(source), "held": str(held), "size": int(size)})
        db.update_review_item(item.id, sidecars=cars)


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _norm(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _untracked_paths(db: Database, review: Path, use_cache: bool = False) -> frozenset[Path]:
    """Files in the waiting folder without an active review entry."""
    key = ("untracked", str(review), id(db))
    if use_cache and STATUS_TTL > 0:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
        if hit is not None and time.monotonic() - hit[0] < STATUS_TTL:
            return hit[1]
    known = {_norm(p) for i in db.review_items() if i.status in ("waiting", "missing")
             for p in (i.held_path, *(c["held"] for c in i.sidecars))}
    paths = frozenset(f for f in _other_files(review)
                      if not os.path.islink(f) and _norm(f) not in known)
    if use_cache:
        with _CACHE_LOCK:
            _CACHE[key] = (time.monotonic(), paths)
    return paths


def count_untracked(db: Database, review: Path, use_cache: bool = False) -> int:
    return len(_untracked_paths(db, review, use_cache))


def _size(path) -> int | None:
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def _keep_owner_of_new(held: Path, final: Path, staged: Path) -> None:
    """Best effort. A held copy owned by root (as 0.1 left them) has lost the original's
    owner; the converted video was given it, so the file being put back takes that one."""
    try:
        if safemove.owner_of(held)[0] != 0 or os.path.islink(final):
            return
        owner = safemove.owner_of(final)
    except OSError:
        return
    if owner[0] != 0:
        safemove.set_owner(staged, owner)


class ReviewService:
    def __init__(self, db: Database, settings: Settings,
                 startup_done: threading.Event | None = None, on_restored=None):
        self._on_restored = on_restored  # on_restored(job_id) -> warnings
        self._db = db
        self._settings = settings
        self._startup_done = startup_done  # None: no background start-up to wait for

    # ---- helpers ---------------------------------------------------------
    @property
    def _review(self) -> Path | None:
        return Path(self._settings.review_dir) if self._settings.review_dir else None

    def _roots(self) -> list[Path]:
        return [Path(r) for r in self._settings.library_roots]

    def _in_library(self, path: Path) -> bool:
        return any(inside(path, r) for r in self._roots())

    def _status(self) -> tuple[str, str]:
        return review_status(self._settings, self._db)

    def _cached_status(self) -> tuple[str, str]:
        return review_status(self._settings, self._db, use_cache=True)

    def reset_marker(self, confirm: bool = False) -> ReviewResult:
        """Accept the current waiting folder as the right one (a fresh marker)."""
        if self._review is None or not self._settings.review_ready:
            return ReviewResult(False, NOT_CONFIGURED, "blocked")
        if check_writable(self._review):
            return ReviewResult(False, NOT_AVAILABLE, "blocked")
        waiting = self._db.count_review("waiting") + self._db.count_review("missing")
        occupied = (waiting or (self._review / MARKER_NAME).exists()
                    or _has_other_files(self._review))
        if occupied and not confirm:
            return ReviewResult(False, RESET_BLOCKED, "status")
        old_id = self._db.get_meta(MARKER_META) or "previous"
        ok = _write_marker(self._db, self._review)  # only ever writes the marker
        invalidate_status_cache()
        if not ok:
            return ReviewResult(False, NOT_AVAILABLE, "blocked")
        for row in self._db.review_items():
            with _item_lock(row.id):
                item = self._db.review_item(row.id)  # it may just have been handled
                if item is None or item.status not in ("waiting", "missing"):
                    continue
                # the old folder is not trusted any more: these videos belong to it
                fields = {"marker_id": item.marker_id or old_id}
                if item.status == "waiting":
                    fields.update(status="missing", note=CHANGED_NOTE)
                self._db.update_review_item(item.id, **fields)
        return ReviewResult(True, "The waiting folder is set up.")

    def _display_name(self, item: ReviewRow) -> str:
        src = Path(item.source_path) if item.source_path else Path(item.held_path)
        bases = self._roots() if item.source_path else ([self._review] if self._review else [])
        for r in bases:
            try:
                return src.relative_to(r).as_posix()
            except ValueError:
                continue
        return src.name

    def _held_state(self, item: ReviewRow) -> str:
        """"ok", "missing" or "unsafe" for the recorded held file."""
        return self._file_state(Path(item.held_path))

    def _file_state(self, held: Path) -> str:
        review = self._review
        if review is None:
            return "unsafe"
        if not os.path.lexists(held):
            return "missing"
        if os.path.islink(held) or not os.path.isfile(held) or not strictly_inside(held, review):
            return "unsafe"
        return "ok"

    def _get_waiting(self, item_id: int) -> tuple[ReviewRow | None, ReviewResult | None]:
        if self._startup_done is not None and not self._startup_done.is_set():
            return None, ReviewResult(False, STARTING, "starting")
        item = self._db.review_item(item_id)
        if item is None:
            return None, ReviewResult(False, NOT_FOUND, "not_found")
        if not item.final_path:
            return item, ReviewResult(False, NOT_RECORDED, "blocked")
        if item.marker_id and item.marker_id != (self._db.get_meta(MARKER_META) or ""):
            return item, ReviewResult(False, DIFFERENT_FOLDER, "blocked")
        if item.status != "waiting":
            return item, ReviewResult(False, NOT_WAITING, "status")
        if self._review is None:
            return item, ReviewResult(False, NOT_CONFIGURED, "blocked")
        state, warning = self._status()
        if state != "ready":
            return item, ReviewResult(False, warning or NOT_AVAILABLE, "blocked")
        state = self._held_state(item)
        if state == "missing":
            self._db.update_review_item(item.id, status="missing", note=HELD_MISSING)
            return item, ReviewResult(False, HELD_MISSING, "blocked")
        if state == "unsafe":
            return item, ReviewResult(False, HELD_UNSAFE, "blocked")
        if _size(item.held_path) != item.original_size:
            return item, ReviewResult(False, HELD_CHANGED, "blocked")
        return item, None

    def files(self, item_id: int) -> tuple[Path | None, Path | None, str]:
        """(waiting original, new video, "") for an item both of whose videos can be shown,
        otherwise (None, None, why)."""
        with _item_lock(item_id):
            item, err = self._get_waiting(item_id)
            if err is not None:
                return None, None, err.reason
            held, final = Path(item.held_path), Path(item.final_path)
            if not (self._in_library(final.parent) and final.is_file()
                    and not final.is_symlink()):
                return None, None, "The new video is not where it was left."
            return held, final, ""

    def set_locked(self, item_id: int, locked: bool) -> ReviewResult:
        with _item_lock(item_id):
            item, err = self._get_waiting(item_id)
            if err is not None:
                return err
            self._db.update_review_item(item.id, locked=int(locked))
            return ReviewResult(True)

    def _redo_item(self, item_id: int) -> ReviewRow:
        item, err = self._get_waiting(item_id)
        if err is not None:
            raise RedoError(err.reason)
        final = Path(item.final_path)
        if not (self._in_library(final.parent) and self._new_is_good(item)):
            raise RedoError(NEW_NOT_THERE)
        return item

    def queue_redo(self, item_id: int, enqueue) -> int:
        with _item_lock(item_id):
            item = self._redo_item(item_id)
            if item_id in self._db.active_review_redos():
                raise RedoError("A redo is already queued for this video.")
            return enqueue(item)

    def redo_inputs(self, job: JobRow):
        with _item_lock(job.redo_item_id):
            item = self._redo_item(job.redo_item_id)
            final = Path(item.final_path)
            if not _same(final, job.path):
                raise RedoError("The new video moved after the redo was queued.")
            source = Path(item.source_path)
            subtitles = {}
            if job.options.pack_subtitles:
                for path in dict.fromkeys((source, final)):
                    if self._in_library(path.parent) and (path == final or not path.exists()):
                        subtitles.update((car.path, car) for car in find_sidecars(path))
                for car in item.sidecars:
                    if self._sidecar_state(car) != "ok":
                        raise RedoError("A subtitle held with the original is missing or changed.")
                    path = Path(car["held"])
                    subtitles[path] = sidecar_from_name(source, Path(car["source"]), path)
            return Path(item.held_path), final, _identity(final), list(subtitles.values())

    def publish_redo(self, job: JobRow, staged: Path, final: Path, before: tuple,
                     result) -> None:
        with _item_lock(job.redo_item_id):
            item, err = self._get_waiting(job.redo_item_id)
            if err is not None:
                raise RedoError(err.reason)
            if (not _same(final, item.final_path) or not self._in_library(final.parent)
                    or final.is_symlink() or _identity(final) != before):
                raise RedoError("The current video changed during the redo. Forge left it in place.")
            identity = _identity(staged)
            self._db.update_job(job.id, redo_publish=json.dumps(identity), new_size=identity[2],
                                reason="Re-encoded from the held original.",
                                warnings=result.warnings, audio_note=result.audio_note,
                                repair_note=result.repair_note,
                                quality=result.quality.value if result.quality else None,
                                quality_note=result.quality.note if result.quality else "")
            os.replace(staged, final)  # either the current video or the checked redo is available
            self._db.finish_review_redo(job.id, item.id, identity[2])

    def recover_redo(self, job: JobRow) -> bool:
        """Finish recording a verified output if Forge stopped just after publishing it."""
        if not job.redo_publish:
            return False
        with _item_lock(job.redo_item_id):
            item = self._db.review_item(job.redo_item_id)
            final = Path(job.path)
            if (item is None or item.status != "waiting" or not _same(final, item.final_path)
                    or not self._in_library(final.parent) or final.is_symlink()):
                return False
            try:
                matches = _identity(final) == tuple(json.loads(job.redo_publish))
            except (OSError, ValueError, TypeError):
                return False
            if matches:
                self._db.finish_review_redo(job.id, item.id, job.new_size)
            return matches

    @staticmethod
    def _held_present(item: ReviewRow) -> bool:
        held = item.held_path
        return (os.path.isfile(held) and not os.path.islink(held)
                and _size(held) == item.original_size)

    # ---- listing ---------------------------------------------------------
    def _reopen_reappeared(self, rows: list[ReviewRow], paths: frozenset[Path],
                           marker_id: str) -> set[Path]:
        if not paths or not marker_id:
            return set()
        # Only the latest record for this path can reclaim it.
        latest = {Path(row.held_path): row for row in rows}
        candidates = [(p, latest[p]) for p in paths if p in latest
                      and latest[p].status == "deleted" and latest[p].marker_id == marker_id]
        if not candidates or self._status()[0] != "ready":
            return set()
        reopened = set()
        for path, row in candidates:
            with _item_lock(row.id):
                item = self._db.review_item(row.id)
                if (item != row or not item.final_path
                        or item.marker_id != self._db.get_meta(MARKER_META)
                        or not self._in_library(Path(item.final_path).parent)
                        or self._db.review_item_by_held(path) is not None):
                    continue
                active = self._db.active_job_paths()
                if any(Path(p).as_posix() in active for p in (item.source_path, item.final_path)):
                    continue
                if self._held_state(item) == "ok" and self._held_present(item):
                    self._db.update_review_item(item.id, status="waiting", locked=1,
                                                note=DELETE_REAPPEARED)
                    reopened.add(path)
        if reopened:
            invalidate_status_cache()
        return reopened

    def list_items(self) -> dict:
        """Waiting items (and ones whose old video vanished) with presence flags and totals.

        Nothing is marked missing while the waiting folder itself is unavailable (unplugged
        drive, empty mount); missing items come back to waiting when their file reappears."""
        state, warning = self._cached_status()
        available = state == "ready"
        review = self._review
        # the stat-only guard below also protects against a stale cached "ready"
        mounted = (available and review is not None and review.is_dir()
                   and (review / MARKER_NAME).is_file())
        items = []
        redos = self._db.active_review_redos()
        current_id = self._db.get_meta(MARKER_META) or ""
        rows = self._db.review_items()
        untracked = (_untracked_paths(self._db, review, use_cache=True)
                     if state in ("ready", "marker", "foreign") else frozenset())
        if mounted and (reopened := self._reopen_reappeared(rows, untracked, current_id)):
            untracked -= reopened
            rows = self._db.review_items()
        for row in rows:
            if row.status not in ("waiting", "missing"):
                continue
            present = False
            with _item_lock(row.id):
                # read again inside the lock: a delete or put-back may just have finished
                item = self._db.review_item(row.id)
                if item is None or item.status not in ("waiting", "missing"):
                    continue
                if mounted:
                    held = item.held_path
                    present = self._held_present(item)
                    if item.status == "waiting" and not os.path.lexists(held):
                        self._db.update_review_item(item.id, status="missing", note=HELD_MISSING)
                    elif (item.status == "missing" and present and item.final_path
                          and (not item.marker_id or item.marker_id == current_id)):
                        self._db.update_review_item(item.id, status="waiting", note="")
                    item = self._db.review_item(item.id) or item
            items.append({
                "id": item.id, "name": self._display_name(item),
                "source_path": item.source_path, "final_path": item.final_path,
                "held_path": item.held_path,
                "original_size": item.original_size, "new_size": item.new_size,
                "created_at": item.created_at, "status": item.status, "note": item.note,
                "held_present": present and item.status == "waiting",
                "new_present": os.path.isfile(item.final_path), "linked": item.linked,
                "locked": item.locked, "redo_status": redos.get(item.id, ""),
            })
        return {"items": items, "count": self._db.count_review("waiting"),
                "bytes_waiting": self._db.sum_review_bytes("waiting"),
                "ready": available, "warning": "" if available else warning,
                "untracked_files": len(untracked)}

    # ---- delete ----------------------------------------------------------
    def delete(self, item_id: int, force: bool = False) -> ReviewResult:
        with _item_lock(item_id):
            item, err = self._get_waiting(item_id)
            if err is not None:
                return err
            if item.locked:
                return ReviewResult(False, "Unlock this original before deleting it.", "blocked")
            if item.id in self._db.active_review_redos():
                return ReviewResult(False, "A redo is using this original.", "blocked")
            if not force and not self._new_is_good(item):
                return ReviewResult(False, NEW_NOT_THERE, "blocked")
            held = Path(item.held_path)
            try:
                os.remove(held)  # only ever the recorded held file
            except FileNotFoundError:
                pass
            except OSError as e:
                return ReviewResult(False, "The old video could not be deleted "
                                           f"({e.strerror or 'error'}).", "blocked")
            if os.path.lexists(held):
                note = (DELETE_REAPPEARED if self._held_present(item)
                        else "A file remained at the original’s path after deletion. Forge locked it for review.")
                self._db.update_review_item(item.id, locked=1, note=note)
                invalidate_status_cache()
                return ReviewResult(False, note, "blocked")
            prune_empty_dirs(held.parent, self._review)
            left, note = self._delete_sidecars(item)
            self._db.update_review_item(item.id, status="deleted", note=note, sidecars=left)
            invalidate_status_cache()
            return ReviewResult(True, f"The old video was deleted. {note}".strip())

    # ---- subtitle files held with a video ---------------------------------
    def _taken_elsewhere(self, item: ReviewRow) -> set[str]:
        """Waiting paths that belong to another live item: a held video, or a subtitle file
        recorded again by a newer item."""
        taken = set()
        for other in self._db.review_items():
            if other.id == item.id or other.status not in ("waiting", "missing"):
                continue
            taken.add(_norm(other.held_path))
            if other.id > item.id:
                taken.update(_norm(c["held"]) for c in other.sidecars)
        return taken

    def _sidecar_state(self, car: dict) -> str:
        """Like _held_state, for a recorded subtitle file; "changed" if its size differs."""
        held = Path(car["held"])
        state = self._file_state(held)
        if state != "ok":
            return state
        if held.suffix.lower() not in SIDECAR_EXTENSIONS:
            return "unsafe"
        return "ok" if _size(held) == car["size"] else "changed"

    def _delete_sidecars(self, item: ReviewRow) -> tuple[list[dict], str]:
        """Delete the item's recorded subtitle files. Returns the ones left and a note."""
        left, notes = [], []
        taken = self._taken_elsewhere(item)
        for car in item.sidecars:
            held = Path(car["held"])
            try:
                if _norm(held) in taken:
                    continue
                state = self._sidecar_state(car)
                if state == "missing":
                    continue
                if state == "ok":
                    os.remove(held)
                    prune_empty_dirs(held.parent, self._review)
                    continue
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                pass
            left.append(car)
            notes.append(f"The subtitle file {held.name} was not deleted because it could not "
                         "be safely removed (it may have changed).")
        return left, " ".join(notes)

    def _restore_sidecars(self, item: ReviewRow) -> tuple[list[dict], str]:
        """Put the item's subtitle files back, never overwriting. Returns the ones still
        held and a note about them."""
        left, notes = [], []
        taken = self._taken_elsewhere(item)
        for car in item.sidecars:
            held, source = Path(car["held"]), Path(car["source"])
            staged = None
            try:
                if _norm(held) in taken:
                    continue
                state = self._sidecar_state(car)
                if state == "missing":
                    notes.append(f"The subtitle file {source.name} is no longer in the waiting "
                                 "folder.")
                    continue
                if state != "ok":
                    why = "it changed or cannot be safely read"
                elif not (source.suffix.lower() in SIDECAR_EXTENSIONS
                          and self._in_library(source.parent) and source.parent.is_dir()):
                    why = "its folder is not in your library"
                elif os.path.lexists(source):
                    why = "a file with that name is already there"
                else:
                    staged = source.with_name(f"{source.name}.{uuid.uuid4().hex[:8]}{TEMP_MARK}")
                    copy_verified(held, staged)
                    publish_exclusive(staged, source)
                    try:
                        os.remove(held)
                    except OSError:
                        notes.append(f"{source.name} is back, but its copy could not be removed "
                                     "from the waiting folder.")
                    else:
                        prune_empty_dirs(held.parent, self._review)
                    continue
            except (OSError, ValueError) as e:
                why = getattr(e, "strerror", None) or "it could not be copied"
            finally:
                remove_quiet(staged)
            left.append(car)
            notes.append(f"The subtitle file {source.name} was not put back because {why}; it "
                         f"is still in the waiting folder as {held}.")
        return left, " ".join(notes)

    def _new_is_good(self, item: ReviewRow) -> bool:
        final = Path(item.final_path)
        try:
            if os.path.islink(final) or not final.is_file():
                return False
            info = probe(final)
        except (ProbeError, OSError):
            return False
        return bool(info.video_codec) and info.size_bytes == item.new_size

    def delete_many(self, ids: list[int], force: bool = False) -> list[ReviewResult]:
        return [self.delete(i, force) for i in ids]

    # ---- remove from list ------------------------------------------------
    def dismiss(self, item_id: int) -> ReviewResult:
        """Forget a Missing item. Only the record changes; no file is ever touched."""
        if self._startup_done is not None and not self._startup_done.is_set():
            return ReviewResult(False, STARTING, "starting")
        with _item_lock(item_id):
            item = self._db.review_item(item_id)
            if item is None:
                return ReviewResult(False, NOT_FOUND, "not_found")
            if item.status != "missing":
                return ReviewResult(False, NOT_MISSING, "status")
            # an old video that has turned up again is still manageable, so keep it listed
            if (self._status()[0] == "ready" and item.final_path
                    and item.marker_id in ("", self._db.get_meta(MARKER_META) or "")
                    and self._held_present(item)):
                self._db.update_review_item(item.id, status="waiting", note="")
                return ReviewResult(False, BACK_AGAIN, "status")
            self._db.update_review_item(item.id, status="dismissed",
                                        note="Removed from the list.")
            invalidate_status_cache()
            return ReviewResult(True, REMOVED)

    def dismiss_many(self, ids: list[int]) -> list[ReviewResult]:
        return [self.dismiss(i) for i in ids]

    def restore_many(self, ids: list[int]) -> list[ReviewResult]:
        return [self.restore(i) for i in ids]

    # ---- restore ---------------------------------------------------------
    def restore(self, item_id: int) -> ReviewResult:
        with _item_lock(item_id):
            item, err = self._get_waiting(item_id)
            if err is not None:
                return err
            if item.id in self._db.active_review_redos():
                return ReviewResult(False, "A redo is using this original.", "blocked")
            held, source, final = Path(item.held_path), Path(item.source_path), Path(item.final_path)
            if not (self._in_library(source.parent) and self._in_library(final.parent)
                    and source.parent.is_dir()):
                return ReviewResult(False, "The original's folder is no longer in your library, "
                                           "so nothing was changed.", "blocked")
            # never touch a video in the library that is not the one Forge made
            if os.path.lexists(final) and not self._new_is_good(item):
                return ReviewResult(False, NOT_OURS, "blocked")
            same = _same(source, final)
            if not same and os.path.lexists(source):
                return ReviewResult(False, f"A file named {source.name} is already there, so "
                                           "nothing was changed.", "blocked")
            held_size = _size(held)
            if held_size is None:
                return ReviewResult(False, HELD_CHANGED, "blocked")
            tag = uuid.uuid4().hex[:8]
            staged = source.with_name(f"{source.name}.{tag}{TEMP_MARK}")
            try:
                copy_verified(held, staged)
                _keep_owner_of_new(held, final, staged)
            except OSError as e:
                return ReviewResult(False, "The old video could not be copied back, so nothing "
                                           f"was changed ({e.strerror or e}).", "blocked")
            try:
                if same:
                    res = self._put_back_same(staged, source, held_size, tag, item.new_size)
                else:
                    res = self._put_back_other(staged, source, final, held_size, item.new_size)
            finally:
                remove_quiet(staged)
            if not res.ok:
                return res
            note = res.reason
            try:
                os.remove(held)
            except FileNotFoundError:
                pass
            except OSError:
                note = ("The old copy could not be removed from the waiting folder. " + note).strip()
            else:
                prune_empty_dirs(held.parent, self._review)
            left, car_note = self._restore_sidecars(item)
            name_notes = rename.undo_companions(item.renamed, self._in_library)
            note = " ".join([note, car_note, *name_notes]).strip()
            self._db.update_review_item(item.id, status="restored", note=note, sidecars=left)
            invalidate_status_cache()
            self._refresh_rows(source, final, same)
            if self._on_restored is not None:
                try:
                    note = " ".join([note, *self._on_restored(item.job_id)]).strip()
                except Exception:
                    log.exception("could not report the restore of %s", source)
            return ReviewResult(True, "The original is back." + (f" {note}" if note else ""))

    def _check_back(self, source: Path, held_size: int) -> bool:
        try:
            info = probe(source)
        except (ProbeError, OSError):
            return False
        return bool(info.video_codec) and info.size_bytes == held_size

    def _put_back_same(self, staged: Path, source: Path, held_size: int, tag: str,
                       new_size: int) -> ReviewResult:
        """Same name: converted file aside, original in, check, then drop the aside."""
        aside = source.with_name(f"{source.name}.{tag}{NEW_MARK}")
        moved = False
        if os.path.lexists(source):
            try:
                os.replace(source, aside)
                moved = True
            except OSError as e:
                return ReviewResult(False, "The new video could not be moved aside, so nothing "
                                           f"was changed ({e.strerror or e}).", "blocked")
        published = False
        try:
            if moved and os.path.getsize(aside) != new_size:
                raise OSError("The new video changed while it was being swapped.")
            publish_exclusive(staged, source)
            published = True
            if not self._check_back(source, held_size):
                raise OSError("The original did not check out after copying.")
        except Exception as e:
            if published:
                remove_quiet(source)
            if moved:
                try:
                    os.replace(aside, source)
                except OSError:
                    return ReviewResult(False, f"Putting the original back failed and the new "
                                               f"video is saved as {aside}.", "blocked")
            return ReviewResult(False, "The original could not be put back, so the new video "
                                       f"was left as it was ({e}).", "blocked")
        note = ""
        if moved:
            try:
                os.remove(aside)
            except OSError:
                note = f"The new video could not be removed and is saved as {aside.name}."
        return ReviewResult(True, note)

    def _put_back_other(self, staged: Path, source: Path, final: Path,
                        held_size: int, new_size: int) -> ReviewResult:
        """Different names (e.g. .mp4 -> .mkv): original in first, converted file out after."""
        published = False
        try:
            publish_exclusive(staged, source)
            published = True
            if not self._check_back(source, held_size):
                raise OSError("The original did not check out after copying.")
        except Exception as e:
            if published:
                remove_quiet(source)
            return ReviewResult(False, "The original could not be put back, so the new video "
                                       f"was left as it was ({e}).", "blocked")
        note = ""
        try:
            if os.path.lexists(final):
                if os.path.getsize(final) != new_size:
                    note = f"The video at {final.name} changed meanwhile, so it was left in place."
                else:
                    os.remove(final)
        except OSError:
            note = f"The new video could not be removed and is still at {final.name}."
        return ReviewResult(True, note)

    def _refresh_rows(self, source: Path, final: Path, same: bool) -> None:
        try:
            if not same and not os.path.lexists(final):
                self._db.delete_file(final)
            self._db.upsert_file(probe(source))
        except Exception:
            log.exception("could not refresh the library record after restoring %s", source)
