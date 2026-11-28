"""Walks a library folder and records its video files in the database."""
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from zilcho_forge.convert import VIDEO_EXTENSIONS, skip_dir
from zilcho_forge.db import Database
from zilcho_forge.probe import ProbeError, probe

log = logging.getLogger(__name__)

SETTLE_S = 60        # unasked reading leaves a file written this recently for later
FOLDER_LIMIT = 20    # most files read while someone waits for a folder to open


@dataclass(frozen=True)
class ScanResult:
    files: int
    skipped: int
    errors: int
    cancelled: bool = False


def _is_candidate(name: str) -> bool:
    low = name.lower()
    if low.startswith(".") or ".forge-tmp" in low or ".forge-old" in low or ".forge-hold" in low or low.endswith((".tmp", ".original")):
        return False
    return os.path.splitext(low)[1] in VIDEO_EXTENSIONS


def _read(path: Path, st: os.stat_result, db: Database) -> str:
    """Bring one file's record up to date: "read", "skipped" or "error"."""
    old = db.get(path)
    unchanged = bool(old and old.size_bytes == st.st_size and old.mtime == st.st_mtime)
    # Rows from 0.1 have no track list and are read once more. Unreadable files
    # (codec "unknown") have nothing to add until they change.
    if unchanged and (old.tracks is not None or old.video_codec == "unknown"):
        return "skipped"
    info = error = None
    try:
        info = probe(path)
    except (ProbeError, OSError) as e:
        error = e
    # A conversion may have replaced the file while it was being read. What was read
    # is then out of date and must not overwrite the record the converter just made.
    try:
        now = path.stat()
    except OSError:
        return "error"
    if (now.st_size, now.st_mtime) != (st.st_size, st.st_mtime):
        return "skipped"
    if info is None:
        log.warning("could not read %s: %s", path, error)
        if not unchanged:  # else only the track list was wanted: keep what is known
            db.mark_failed(path, st.st_size, st.st_mtime,
                           "This file could not be read. It may be damaged.")
        return "error"
    db.upsert_file(info, mtime=st.st_mtime)
    return "read"


def refresh_folder(folder: Path, db: Database, limit: int = FOLDER_LIMIT) -> None:
    """Bring the videos directly in one folder up to date, as it is opened. Files with a
    job are never removed; at most `limit` files are read, the rest on a later visit."""
    folder = Path(folder)
    base = folder.as_posix().rstrip("/")
    known = {r.path for r in db.files_under(folder) if "/" not in r.path[len(base) + 1:]}
    try:
        with os.scandir(folder) as entries:
            found = sorted((e for e in entries if _is_candidate(e.name) and e.is_file()),
                           key=lambda e: e.name.lower())
    except OSError:
        return
    seen, read = set(), 0
    for entry in found:
        path = folder / entry.name
        seen.add(path.as_posix())
        try:
            st = path.stat()
        except OSError:
            continue
        if read >= limit or time.time() - st.st_mtime < SETTLE_S:
            continue
        if _read(path, st, db) != "skipped":
            read += 1
    for gone in known - seen - db.active_job_paths():
        db.delete_file(gone)


def scan(root: Path, db: Database, on_progress: Callable[[str], None] | None = None,
         exclude: list[Path] | None = None,
         keep_going: Callable[[], bool] | None = None,
         unattended: bool = False) -> ScanResult:
    """Record the videos under root. Folders in `exclude` (e.g. the waiting folder when it
    sits inside the library) are never entered; they are matched by resolved path.

    `keep_going` is asked before each video. It may block (a paused scan); False stops the
    scan, keeping what was read and removing nothing.

    An `unattended` scan leaves files that were just written, keeps files that have a job,
    and removes nothing when the folder suddenly has no videos at all."""
    root = Path(root).resolve()
    skip = {os.path.normcase(os.path.realpath(p)) for p in exclude or []}
    if not root.is_dir():
        return ScanResult(files=0, skipped=0, errors=1)
    files = skipped = errors = walk_errors = 0
    seen: set[str] = set()
    # only these may be dropped: a conversion can add files while a scan runs or is paused
    known = {r.path for r in db.files_under(root)}

    def _on_walk_error(_err: OSError) -> None:
        nonlocal walk_errors
        walk_errors += 1

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=_on_walk_error):
        at_root = Path(dirpath) == root
        dirnames[:] = sorted(
            d for d in dirnames if not skip_dir(d, at_root)
            and os.path.normcase(os.path.realpath(os.path.join(dirpath, d))) not in skip)
        for name in sorted(filenames):
            if not _is_candidate(name):
                continue
            if keep_going is not None and not keep_going():
                return ScanResult(files, skipped, errors + walk_errors, cancelled=True)
            path = Path(dirpath) / name
            key = path.as_posix()
            if on_progress:
                on_progress(str(path))
            try:
                st = path.stat()
            except OSError:
                errors += 1
                continue
            files += 1
            seen.add(key)
            if unattended and time.time() - st.st_mtime < SETTLE_S:
                skipped += 1
                continue
            outcome = _read(path, st, db)
            if outcome == "skipped":
                skipped += 1
            elif outcome == "error":
                errors += 1
    if walk_errors:
        # Incomplete walk: removing "missing" rows could wipe real entries.
        errors += walk_errors
    elif not unattended or seen:
        if unattended:
            known -= db.active_job_paths()
        db.remove_missing(root, seen, known)
    return ScanResult(files=files, skipped=skipped, errors=errors)
