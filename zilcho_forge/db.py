"""SQLite store for scanned library files."""
import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import MediaInfo, Track

State = Literal["pending", "queued", "done", "failed"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    mtime REAL NOT NULL,
    video_codec TEXT NOT NULL,
    duration_s REAL NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    bit_depth INTEGER NOT NULL,
    hdr INTEGER NOT NULL,
    dolby_vision INTEGER NOT NULL,
    audio_tracks INTEGER NOT NULL,
    subtitle_tracks INTEGER NOT NULL,
    nlink INTEGER NOT NULL,
    state TEXT NOT NULL,
    fail_reason TEXT NOT NULL DEFAULT ''
)
"""

_JOBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    codec TEXT NOT NULL,
    encoder_id TEXT NOT NULL,
    delete_original INTEGER NOT NULL,
    device TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    warnings TEXT NOT NULL DEFAULT '[]',
    bytes_saved INTEGER NOT NULL DEFAULT 0,
    original_size INTEGER NOT NULL DEFAULT 0,
    new_size INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    options TEXT NOT NULL DEFAULT '{}',
    archived INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    quality REAL,
    quality_note TEXT NOT NULL DEFAULT '',
    audio_note TEXT NOT NULL DEFAULT '',
    repair_note TEXT NOT NULL DEFAULT '',
    subs_state TEXT NOT NULL DEFAULT '',
    subs_id TEXT NOT NULL DEFAULT '',
    subs_path TEXT NOT NULL DEFAULT '',
    subs_note TEXT NOT NULL DEFAULT '',
    subs_since REAL,
    subs_tries INTEGER NOT NULL DEFAULT 0,
    redo_item_id INTEGER,
    redo_publish TEXT NOT NULL DEFAULT ''
)
"""

# when rules first saw each library file, and whether it has been dealt with
_RULE_SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_files (
    path TEXT PRIMARY KEY,
    size_bytes INTEGER,
    mtime REAL,
    first_seen REAL,
    since REAL,
    handled INTEGER NOT NULL DEFAULT 0
)
"""

_REVIEW_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    final_path TEXT NOT NULL,
    held_path TEXT NOT NULL,
    original_size INTEGER NOT NULL DEFAULT 0,
    new_size INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    note TEXT NOT NULL DEFAULT '',
    job_id INTEGER,
    linked INTEGER NOT NULL DEFAULT 0,
    marker_id TEXT NOT NULL DEFAULT '',
    sidecars TEXT NOT NULL DEFAULT '[]',
    renamed TEXT NOT NULL DEFAULT '[]',
    closed_at REAL,
    locked INTEGER NOT NULL DEFAULT 0
)
"""

# what finished conversions and samples produced, for the size estimate
_SIZE_SCHEMA = """
CREATE TABLE IF NOT EXISTS size_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_family TEXT NOT NULL,
    target TEXT NOT NULL,
    speed TEXT NOT NULL,
    quality TEXT NOT NULL,
    chip INTEGER NOT NULL,
    density REAL NOT NULL,
    ratio REAL NOT NULL,
    kind TEXT NOT NULL,
    job_id INTEGER,
    created_at REAL NOT NULL
)
"""

# notification messages waiting to be sent
_OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS notify_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    tries INTEGER NOT NULL DEFAULT 0,
    due REAL NOT NULL
)
"""

# people who can sign in; ids are never reused, so an old job cannot change owner
_ACCOUNT_SCHEMA = ("""
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    email TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    message_address TEXT NOT NULL DEFAULT '',
    password TEXT NOT NULL,
    must_change INTEGER NOT NULL DEFAULT 0,
    temp_expires REAL,
    totp_secret TEXT NOT NULL DEFAULT '',
    totp_on INTEGER NOT NULL DEFAULT 0,
    totp_step INTEGER NOT NULL DEFAULT 0,
    backup_codes TEXT NOT NULL DEFAULT '[]',
    events TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    last_sign_in REAL
)
""",
    "CREATE UNIQUE INDEX IF NOT EXISTS users_email ON users(email) WHERE email != ''",
    """
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    last_used REAL NOT NULL,
    pending INTEGER NOT NULL DEFAULT 0
)
""", """
CREATE TABLE IF NOT EXISTS reset_links (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires REAL NOT NULL
)
""", """
CREATE TABLE IF NOT EXISTS sign_in_failures (
    account TEXT NOT NULL,
    address TEXT NOT NULL,
    at REAL NOT NULL
)
""",
    "CREATE INDEX IF NOT EXISTS failures_account ON sign_in_failures(account, at)",
    "CREATE INDEX IF NOT EXISTS failures_address ON sign_in_failures(address, at)")

_USER_COLUMNS = {"username", "name", "role", "enabled", "email", "message_address", "password",
                 "must_change", "temp_expires", "totp_secret", "totp_on", "totp_step",
                 "backup_codes", "events", "created_at", "last_sign_in"}

_HEALTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS health_checks (
    path TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    mtime REAL NOT NULL,
    result TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    checked_at REAL NOT NULL
)
"""

_AUDIO_SCHEMA = """
CREATE TABLE IF NOT EXISTS audio_checks (
    path TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    mtime REAL NOT NULL,
    lufs REAL,
    true_peak REAL,
    recommended_gain REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    checked_at REAL NOT NULL
)
"""

ReviewStatus = Literal["waiting", "deleted", "restored", "missing", "superseded", "dismissed"]
_REVIEW_COLUMNS = {"status", "note", "held_path", "final_path", "new_size", "linked",
                   "marker_id", "sidecars", "renamed", "closed_at", "locked"}


@dataclass(frozen=True)
class ReviewRow:
    id: int
    source_path: str
    final_path: str
    held_path: str
    original_size: int
    new_size: int
    created_at: float
    status: ReviewStatus
    note: str
    job_id: int | None
    linked: bool = False
    marker_id: str = ""
    # subtitle files moved into the waiting folder with this video:
    # [{"source": library path, "held": waiting path, "size": bytes}]
    sidecars: list[dict] = field(default_factory=list)
    # names changed after the conversion: [{"from": path, "to": path}], the video first
    renamed: list[dict] = field(default_factory=list)
    closed_at: float | None = None  # when it stopped waiting (deleted, restored, ...)
    locked: bool = False


def _renamed(text: str | None) -> list[dict]:
    try:
        data = json.loads(text or "[]")
    except (ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict) and isinstance(d.get("from"), str)
            and isinstance(d.get("to"), str)]


def _sidecars(text: str | None) -> list[dict]:
    """Saved subtitle records; anything unusable is left out, so it is never acted on."""
    try:
        data = json.loads(text or "[]")
    except (ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict) and isinstance(d.get("source"), str)
            and isinstance(d.get("held"), str) and isinstance(d.get("size"), int)]


def _review_row(r) -> "ReviewRow":
    d = dict(r)
    d["linked"] = bool(d.get("linked"))
    d["locked"] = bool(d.get("locked"))
    d["sidecars"] = _sidecars(d.get("sidecars"))
    d["renamed"] = _renamed(d.get("renamed"))
    return ReviewRow(**d)


JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]

# Columns update_job may change (names are fixed here, never taken from user data).
_JOB_COLUMNS = {"status", "progress", "reason", "detail", "warnings", "bytes_saved",
                "new_size", "original_size", "started_at", "finished_at", "delete_original",
                "archived", "stage", "quality", "quality_note", "audio_note", "repair_note", "subs_state",
                "subs_id", "subs_path", "subs_note", "subs_since", "subs_tries", "redo_publish"}


@dataclass(frozen=True)
class JobRow:
    id: int
    path: str
    codec: str
    encoder_id: str
    delete_original: bool
    device: str | None
    priority: int
    status: JobStatus
    progress: float
    reason: str
    detail: str
    warnings: list[str]
    bytes_saved: int
    original_size: int
    new_size: int
    created_at: float
    started_at: float | None
    finished_at: float | None
    options: ConvertOptions = ConvertOptions()
    archived: bool = False  # cleared from the queue; listed in History
    stage: str = ""          # what a running job is doing: converting, checking, ...
    quality: float | None = None  # picture score of the new video (VMAF), when measured
    quality_note: str = ""   # its rating, or why there is no score
    audio_note: str = ""     # measured audio loudness / auto-boost summary
    repair_note: str = ""    # explanation for a verified recovery
    subs_state: str = ""     # "", "waiting", "done" or "failed" (Zilcho Subs)
    subs_id: str = ""
    subs_path: str = ""      # the finished video subtitles were asked for ("now")
    subs_note: str = ""
    subs_since: float | None = None
    subs_tries: int = 0
    user_id: int | None = None  # who added it; None: a rule, or before sign-in existed
    user_name: str = ""
    redo_item_id: int | None = None
    redo_publish: str = ""


@dataclass(frozen=True)
class FileRow:
    path: str
    size_bytes: int
    mtime: float
    video_codec: str
    duration_s: float
    width: int
    height: int
    bit_depth: int
    hdr: bool
    dolby_vision: bool
    audio_tracks: int
    subtitle_tracks: int
    nlink: int
    state: State
    fail_reason: str
    tracks: list[Track] | None = None  # None: not yet recorded (scanned by 0.1)


def _key(path) -> str:
    return Path(path).as_posix()


def _job_row(r: sqlite3.Row) -> JobRow:
    d = dict(r)
    d["delete_original"] = bool(d["delete_original"])
    d["warnings"] = json.loads(d["warnings"])
    d["options"] = ConvertOptions.from_json(d.get("options"))
    d["archived"] = bool(d.get("archived"))
    return JobRow(**d)


def _tracks(text: str | None) -> list[Track] | None:
    """Saved track list; None when missing or unreadable, so a scan records it again."""
    if text is None:
        return None
    try:
        data = json.loads(text)
        if not isinstance(data, list):
            return None
        return [Track(**t) for t in data]
    except (ValueError, TypeError):
        return None


_FILE_COLS_NO_TRACKS = (
    "path, size_bytes, mtime, video_codec, duration_s, width, height, bit_depth, "
    "hdr, dolby_vision, audio_tracks, subtitle_tracks, nlink, state, fail_reason"
)


def _row(r: sqlite3.Row) -> FileRow:
    d = dict(r)
    d["hdr"] = bool(d["hdr"])
    d["dolby_vision"] = bool(d["dolby_vision"])
    d["tracks"] = _tracks(d.get("tracks"))
    return FileRow(**d)


def _row_no_tracks(r: sqlite3.Row) -> FileRow:
    return FileRow(
        r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7],
        bool(r[8]), bool(r[9]), r[10], r[11], r[12], r[13], r[14], None,
    )


class Database:
    def __init__(self, path: Path | str):
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute(_SCHEMA)
            self._conn.execute(_JOBS_SCHEMA)
            self._conn.execute(_REVIEW_SCHEMA)
            self._conn.execute(_HEALTH_SCHEMA)
            self._conn.execute(_AUDIO_SCHEMA)
            self._conn.execute(_RULE_SCHEMA)
            self._conn.execute(_SIZE_SCHEMA)
            self._conn.execute(_OUTBOX_SCHEMA)
            for statement in _ACCOUNT_SCHEMA:
                self._conn.execute(statement)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS arr_links (job_id INTEGER PRIMARY KEY, "
                "pending INTEGER NOT NULL, data TEXT NOT NULL)")
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(files)")}
            if "tracks" not in cols:
                self._conn.execute("ALTER TABLE files ADD COLUMN tracks TEXT")
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(jobs)")}
            if "options" not in cols:
                self._conn.execute(
                    "ALTER TABLE jobs ADD COLUMN options TEXT NOT NULL DEFAULT '{}'")
            if "archived" not in cols:
                self._conn.execute(
                    "ALTER TABLE jobs ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            if "stage" not in cols:
                self._conn.execute(
                    "ALTER TABLE jobs ADD COLUMN stage TEXT NOT NULL DEFAULT ''")
            if "quality" not in cols:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN quality REAL")
            if "quality_note" not in cols:
                self._conn.execute(
                    "ALTER TABLE jobs ADD COLUMN quality_note TEXT NOT NULL DEFAULT ''")
            for name, kind in (("audio_note", "TEXT NOT NULL DEFAULT ''"),
                               ("repair_note", "TEXT NOT NULL DEFAULT ''"),
                               ("subs_state", "TEXT NOT NULL DEFAULT ''"),
                               ("subs_id", "TEXT NOT NULL DEFAULT ''"),
                               ("subs_path", "TEXT NOT NULL DEFAULT ''"),
                               ("subs_note", "TEXT NOT NULL DEFAULT ''"),
                               ("subs_since", "REAL"),
                               ("subs_tries", "INTEGER NOT NULL DEFAULT 0"),
                               ("user_id", "INTEGER"),
                               ("user_name", "TEXT NOT NULL DEFAULT ''"),
                               ("redo_item_id", "INTEGER"),
                               ("redo_publish", "TEXT NOT NULL DEFAULT ''")):
                if name not in cols:  # names come from this list only
                    self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS active_review_redos ON jobs(redo_item_id) "
                "WHERE redo_item_id IS NOT NULL AND status IN ('queued','running')")
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(review_items)")}
            if "linked" not in cols:
                self._conn.execute(
                    "ALTER TABLE review_items ADD COLUMN linked INTEGER NOT NULL DEFAULT 0")
            if "marker_id" not in cols:
                self._conn.execute(
                    "ALTER TABLE review_items ADD COLUMN marker_id TEXT NOT NULL DEFAULT ''")
            if "sidecars" not in cols:
                self._conn.execute(
                    "ALTER TABLE review_items ADD COLUMN sidecars TEXT NOT NULL DEFAULT '[]'")
            if "renamed" not in cols:
                self._conn.execute(
                    "ALTER TABLE review_items ADD COLUMN renamed TEXT NOT NULL DEFAULT '[]'")
            if "closed_at" not in cols:
                self._conn.execute("ALTER TABLE review_items ADD COLUMN closed_at REAL")
            if "locked" not in cols:
                self._conn.execute(
                    "ALTER TABLE review_items ADD COLUMN locked INTEGER NOT NULL DEFAULT 0")
            # one-off: rows from earlier dev versions that never knew their converted file
            self._conn.execute(
                "UPDATE review_items SET status='missing', "
                "note='Recorded by an earlier test version, so Forge ignores it.' "
                "WHERE final_path='' AND status='waiting'")
            self._conn.commit()

    def upsert_file(self, info: MediaInfo, state: str = "pending",
                    mtime: float | None = None) -> None:
        """Insert or update a file. An existing row keeps its state unless
        size/mtime changed, which resets it to pending (unless queued)."""
        key = _key(info.path)
        if mtime is None:
            mtime = Path(info.path).stat().st_mtime
        with self._lock:
            old = self.get(key)
            if old is not None:
                changed = old.size_bytes != info.size_bytes or old.mtime != mtime
                if not changed:
                    state = old.state
                    reason = old.fail_reason
                else:
                    state = "queued" if old.state == "queued" else "pending"
                    reason = ""
            else:
                reason = ""
            self._conn.execute(
                "INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, info.size_bytes, mtime, info.video_codec, info.duration_s,
                 info.width, info.height, info.bit_depth, int(info.hdr),
                 int(info.dolby_vision), info.audio_tracks, info.subtitle_tracks,
                 info.nlink, state, reason,
                 json.dumps([asdict(t) for t in info.tracks])))
            self._conn.commit()

    def mark_failed(self, path: Path, size_bytes: int, mtime: float, reason: str) -> None:
        with self._lock:
            old = self.get(path)
            if old is not None and old.state == "queued":
                return  # a worker may be mid-job; keep the row as is
            self._conn.execute(
                "INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                (_key(path), size_bytes, mtime, "unknown", 0.0, 0, 0, 0, 0, 0,
                 0, 0, 0, "failed", reason))
            self._conn.commit()

    def set_state(self, path, state: str, reason: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE files SET state=?, fail_reason=? WHERE path=?",
                (state, reason, _key(path)))
            self._conn.commit()

    def get(self, path) -> FileRow | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM files WHERE path=?", (_key(path),)).fetchone()
        return _row(r) if r else None

    def files_under(self, prefix: Path | str, *, with_tracks: bool = True) -> list[FileRow]:
        base = _key(prefix).rstrip("/")
        lo, hi = base + "/", base + "0"
        cols = "*" if with_tracks else _FILE_COLS_NO_TRACKS
        with self._lock:
            rs = self._conn.execute(
                f"SELECT {cols} FROM files WHERE path=? OR (path >= ? AND path < ?) ORDER BY path",
                (base, lo, hi)).fetchall()
        return [_row(r) for r in rs] if with_tracks else [_row_no_tracks(r) for r in rs]

    def direct_file_paths(self, prefix: Path | str) -> set[str]:
        """Paths of files directly inside `prefix` (not in subfolders)."""
        base = _key(prefix).rstrip("/")
        lo, hi = base + "/", base + "0"
        offset = len(lo) + 1  # SQLite substr() is 1-based
        with self._lock:
            rs = self._conn.execute(
                "SELECT path FROM files WHERE path >= ? AND path < ? "
                "AND instr(substr(path, ?), '/') = 0",
                (lo, hi, offset)).fetchall()
        return {r[0] for r in rs}

    def paths_matching(self, names: list[str], folders: list[str]) -> list[str]:
        """Library paths with one of these file names, or inside a folder of one of these
        names (ignoring the case of plain letters)."""
        def plain(text: str) -> str:
            return text.replace("!", "!!").replace("%", "!%").replace("_", "!_")

        wanted = [f"%/{plain(n)}" for n in names] + [f"%/{plain(f)}/%" for f in folders]
        found: set[str] = set()
        with self._lock:
            for pattern in wanted:
                found.update(r[0] for r in self._conn.execute(
                    "SELECT path FROM files WHERE path LIKE ? ESCAPE '!'", (pattern,)))
        return sorted(found)

    def remove_missing(self, root: Path, seen: set[str], known: set[str] | None = None) -> int:
        removed = 0
        with self._lock:
            for row in self.files_under(root):
                if row.path not in seen and (known is None or row.path in known):
                    self._conn.execute("DELETE FROM files WHERE path=?", (row.path,))
                    removed += 1
            self._conn.commit()
        return removed

    def delete_file(self, path) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM files WHERE path=?", (_key(path),))
            self._conn.commit()

    def count_files(self, state: str | None = None) -> int:
        with self._lock:
            if state is None:
                r = self._conn.execute("SELECT COUNT(*) FROM files").fetchone()
            else:
                r = self._conn.execute(
                    "SELECT COUNT(*) FROM files WHERE state=?", (state,)).fetchone()
        return r[0]

    def add_job(self, path, codec: str, encoder_id: str, delete_original: bool,
                device: str | None, priority: int, original_size: int,
                options: ConvertOptions | None = None, user_id: int | None = None,
                user_name: str = "", redo_item_id: int | None = None) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO jobs (path, codec, encoder_id, delete_original, device, "
                "priority, status, original_size, created_at, options, user_id, user_name, "
                "redo_item_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (_key(path), codec, encoder_id, int(delete_original), device, priority,
                 "queued", original_size, time.time(),
                 (options or ConvertOptions()).to_json(), user_id, user_name, redo_item_id))
            self._conn.commit()
            return int(cur.lastrowid)

    def update_job(self, job_id: int, **fields) -> None:
        bad = set(fields) - _JOB_COLUMNS
        if bad:
            raise ValueError(f"cannot update job columns: {sorted(bad)}")
        if not fields:
            return
        if "warnings" in fields:
            fields["warnings"] = json.dumps(list(fields["warnings"]))
        names = list(fields)  # validated against _JOB_COLUMNS above
        sql = "UPDATE jobs SET " + ", ".join(f"{n}=?" for n in names) + " WHERE id=?"
        with self._lock:
            self._conn.execute(sql, [fields[n] for n in names] + [job_id])
            self._conn.commit()

    def job(self, job_id: int) -> JobRow | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _job_row(r) if r else None

    def jobs(self, status: str | None = None) -> list[JobRow]:
        """Jobs in run order: higher priority first, then oldest first."""
        with self._lock:
            if status is None:
                rs = self._conn.execute(
                    "SELECT * FROM jobs ORDER BY priority DESC, id ASC").fetchall()
            else:
                rs = self._conn.execute(
                    "SELECT * FROM jobs WHERE status=? ORDER BY priority DESC, id ASC",
                    (status,)).fetchall()
        return [_job_row(r) for r in rs]

    def next_queued_jobs(self, limit: int, offset: int = 0) -> list[JobRow]:
        """A page of queued jobs in run order (priority desc, then oldest first)."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT * FROM jobs WHERE status='queued' "
                "ORDER BY priority DESC, id ASC LIMIT ? OFFSET ?",
                (limit, offset)).fetchall()
        return [_job_row(r) for r in rs]

    def queue_jobs(self, limit: int) -> list[JobRow]:
        """What the queue shows: running jobs, the next `limit` waiting ones in run order,
        then the newest failed or cancelled jobs that have not been cleared."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT * FROM jobs WHERE status='running' ORDER BY id").fetchall()
            rs += self._conn.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, id LIMIT ?",
                (limit,)).fetchall()
            rs += self._conn.execute(
                "SELECT * FROM jobs WHERE status IN ('failed','cancelled') AND archived=0 "
                "ORDER BY finished_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [_job_row(r) for r in rs]

    def history_jobs(self, limit: int) -> list[JobRow]:
        """Finished and cleared jobs, newest first."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT * FROM jobs WHERE status='done' OR archived=1 "
                "ORDER BY finished_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [_job_row(r) for r in rs]

    def count_history(self) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status='done' OR archived=1").fetchone()[0]

    def set_priorities(self, ordered_ids: list[int]) -> None:
        """Give waiting jobs this run order. Every priority ends above 0, so jobs added
        later (priority 0) go after them."""
        top = len(ordered_ids)
        with self._lock:
            self._conn.executemany(
                "UPDATE jobs SET priority=? WHERE id=? AND status='queued'",
                [(top - n, job_id) for n, job_id in enumerate(ordered_ids)])
            self._conn.commit()

    def review_status_by_job(self, job_ids: list[int]) -> dict[int, str]:
        """For each job that held its old video: that item's latest status."""
        wanted = set(job_ids)
        with self._lock:
            rs = self._conn.execute(
                "SELECT job_id, status FROM review_items WHERE job_id IS NOT NULL "
                "ORDER BY id").fetchall()
        return {r[0]: r[1] for r in rs if r[0] in wanted}

    def count_jobs(self, status: str) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status=?", (status,)).fetchone()[0]

    def active_job_paths(self) -> set[str]:
        """Paths that have a queued or running job."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT path FROM jobs WHERE status IN ('queued','running')").fetchall()
        return {r[0] for r in rs}

    def finished_job_totals(self) -> tuple[int, int, int]:
        """(bytes saved, original size, new size) summed over done jobs.

        The size sums only include jobs that have both sizes recorded."""
        with self._lock:
            r = self._conn.execute(
                "SELECT COALESCE(SUM(bytes_saved),0), "
                "COALESCE(SUM(CASE WHEN original_size>0 AND new_size>0 "
                "THEN original_size END),0), "
                "COALESCE(SUM(CASE WHEN original_size>0 AND new_size>0 "
                "THEN new_size END),0) "
                "FROM jobs WHERE status='done'").fetchone()
        return r[0], r[1], r[2]

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            r = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)",
                               (key, value))
            self._conn.commit()

    def subs_after_jobs(self) -> list[JobRow]:
        """Finished jobs still waiting for the subtitles asked for afterwards."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT * FROM jobs WHERE status='done' AND subs_state='waiting' "
                "ORDER BY id").fetchall()
        return [_job_row(r) for r in rs]

    def jobs_finished_since(self, when: float) -> list[JobRow]:
        with self._lock:
            rs = self._conn.execute(
                "SELECT * FROM jobs WHERE status IN ('done','failed','cancelled') AND "
                "finished_at>=?", (when,)).fetchall()
        return [_job_row(r) for r in rs]

    # ---- size results ------------------------------------------------------
    def add_size_result(self, **row) -> None:
        names = ("source_family", "target", "speed", "quality", "chip", "density", "ratio",
                 "kind", "job_id", "created_at")
        with self._lock:
            if row["kind"] == "sample":  # trying the same thing again counts once
                self._conn.execute(
                    "DELETE FROM size_results WHERE kind='sample' AND source_family=? AND "
                    "target=? AND speed=? AND quality=? AND chip=? AND density=?",
                    tuple(row[n] for n in names[:6]))
            self._conn.execute(
                f"INSERT INTO size_results ({', '.join(names)}) "
                f"VALUES ({', '.join('?' * len(names))})", tuple(row[n] for n in names))
            self._conn.commit()

    def size_results(self, limit: int = 5000) -> list[dict]:
        """The newest results first."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT * FROM size_results ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rs]

    # ---- notification messages ---------------------------------------------
    def add_outbox(self, recipient: str, title: str, body: str, due: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO notify_outbox (recipient, title, body, due) VALUES (?,?,?,?)",
                (recipient, title, body, due))
            self._conn.commit()

    def due_outbox(self, now: float) -> list[dict]:
        with self._lock:
            rs = self._conn.execute(
                "SELECT * FROM notify_outbox WHERE due<=? ORDER BY id LIMIT 100",
                (now,)).fetchall()
        return [dict(r) for r in rs]

    def retry_outbox(self, number: int, tries: int, due: float) -> None:
        with self._lock:
            self._conn.execute("UPDATE notify_outbox SET tries=?, due=? WHERE id=?",
                               (tries, due, number))
            self._conn.commit()

    def delete_outbox(self, number: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM notify_outbox WHERE id=?", (number,))
            self._conn.commit()

    def drop_outbox(self, recipient: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM notify_outbox WHERE recipient=?", (recipient,))
            self._conn.commit()

    # ---- accounts ------------------------------------------------------------
    def _change(self, sql: str, values=()) -> None:
        with self._lock:
            self._conn.execute(sql, values)
            self._conn.commit()

    def _one(self, sql: str, values) -> dict | None:
        with self._lock:
            r = self._conn.execute(sql, values).fetchone()
        return dict(r) if r else None

    def _all(self, sql: str, values=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, values).fetchall()]

    def add_user(self, **fields) -> int:
        bad = set(fields) - _USER_COLUMNS
        if bad:
            raise ValueError(f"unknown account columns: {sorted(bad)}")
        names = list(fields)  # validated against _USER_COLUMNS above
        sql = (f"INSERT INTO users ({', '.join(names)}) "
               f"VALUES ({', '.join('?' for _ in names)})")
        with self._lock:
            try:
                cur = self._conn.execute(sql, [fields[n] for n in names])
            except sqlite3.IntegrityError:
                self._conn.rollback()
                raise
            self._conn.commit()
            return int(cur.lastrowid)

    def update_user(self, number: int, **fields) -> None:
        bad = set(fields) - _USER_COLUMNS
        if bad:
            raise ValueError(f"cannot update account columns: {sorted(bad)}")
        if not fields:
            return
        names = list(fields)  # validated against _USER_COLUMNS above
        sql = "UPDATE users SET " + ", ".join(f"{n}=?" for n in names) + " WHERE id=?"
        with self._lock:
            try:
                self._conn.execute(sql, [fields[n] for n in names] + [number])
            except sqlite3.IntegrityError:
                self._conn.rollback()
                raise
            self._conn.commit()

    def user(self, number: int) -> dict | None:
        return self._one("SELECT * FROM users WHERE id=?", (number,))

    def user_by_name(self, username: str) -> dict | None:
        return self._one("SELECT * FROM users WHERE username=?", (username,))

    def user_by_email(self, email: str) -> dict | None:
        return self._one("SELECT * FROM users WHERE email=? AND email != ''", (email,))

    def users(self) -> list[dict]:
        return self._all("SELECT * FROM users ORDER BY id")

    def delete_user(self, number: int) -> None:
        with self._lock:
            for sql in ("DELETE FROM sessions WHERE user_id=?",
                        "DELETE FROM reset_links WHERE user_id=?",
                        "UPDATE jobs SET user_id=NULL WHERE user_id=?",
                        "DELETE FROM users WHERE id=?"):
                self._conn.execute(sql, (number,))
            self._conn.commit()

    def add_session(self, token_hash: str, user_id: int, now: float, pending: bool) -> None:
        self._change("INSERT INTO sessions VALUES (?,?,?,?,?)",
                     (token_hash, user_id, now, now, int(pending)))

    def session(self, token_hash: str) -> dict | None:
        return self._one("SELECT * FROM sessions WHERE token_hash=?", (token_hash,))

    def touch_session(self, token_hash: str, now: float) -> None:
        self._change("UPDATE sessions SET last_used=? WHERE token_hash=?", (now, token_hash))

    def confirm_session(self, token_hash: str) -> None:
        self._change("UPDATE sessions SET pending=0 WHERE token_hash=?", (token_hash,))

    def delete_session(self, token_hash: str) -> None:
        self._change("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def delete_user_sessions(self, user_id: int, keep: str = "") -> None:
        self._change("DELETE FROM sessions WHERE user_id=? AND token_hash != ?",
                     (user_id, keep))

    def prune_sessions(self, unused_since: float, pending_since: float) -> None:
        self._change("DELETE FROM sessions WHERE last_used < ? OR (pending=1 AND created_at < ?)",
                     (unused_since, pending_since))

    def add_reset_link(self, token_hash: str, user_id: int, now: float, expires: float) -> None:
        self._change("INSERT INTO reset_links VALUES (?,?,?,?)",
                     (token_hash, user_id, now, expires))

    def reset_link(self, token_hash: str) -> dict | None:
        return self._one("SELECT * FROM reset_links WHERE token_hash=?", (token_hash,))

    def expire_reset_links(self, user_id: int) -> None:
        self._change("UPDATE reset_links SET expires=0 WHERE user_id=?", (user_id,))

    def delete_reset_links(self, user_id: int) -> None:
        self._change("DELETE FROM reset_links WHERE user_id=?", (user_id,))

    def count_reset_links(self, user_id: int, since: float) -> int:
        return self._one("SELECT COUNT(*) AS n FROM reset_links WHERE user_id=? AND created_at>?",
                         (user_id, since))["n"]

    def add_failure(self, account: str, address: str, at: float) -> None:
        self._change("INSERT INTO sign_in_failures VALUES (?,?,?)", (account, address, at))

    def failures(self, account: str, since: float) -> list[dict]:
        return self._all("SELECT * FROM sign_in_failures WHERE account=? AND at>=? ORDER BY at",
                         (account, since))

    def clear_failures(self, account: str, address: str | None = None) -> None:
        if address is None:
            self._change("DELETE FROM sign_in_failures WHERE account=?", (account,))
        else:
            self._change("DELETE FROM sign_in_failures WHERE account=? AND address=?",
                         (account, address))

    def failures_from(self, address: str, since: float) -> int:
        return self._one("SELECT COUNT(*) AS n FROM sign_in_failures WHERE address=? AND at>?",
                         (address, since))["n"]

    def forget_failure(self, account: str, address: str, at: float) -> None:
        self._change("DELETE FROM sign_in_failures WHERE rowid = (SELECT rowid FROM "
                     "sign_in_failures WHERE account=? AND address=? AND at=? LIMIT 1)",
                     (account, address, at))

    def prune_failures(self, before: float) -> None:
        self._change("DELETE FROM sign_in_failures WHERE at<?", (before,))

    # ---- rules -------------------------------------------------------------
    def note_seen(self, rows: list[FileRow], now: float) -> None:
        """New files are first seen `now`; a changed file starts its waiting again. With
        `now` 0 (the first look) files count as already there, waiting from their own date."""
        with self._lock:
            old = {r[0]: (r[1], r[2]) for r in self._conn.execute(
                "SELECT path, size_bytes, mtime FROM rule_files")}
            for row in rows:
                if row.path not in old:
                    self._conn.execute(
                        "INSERT INTO rule_files (path, size_bytes, mtime, first_seen, since) "
                        "VALUES (?,?,?,?,?)",
                        (row.path, row.size_bytes, row.mtime, now, now or row.mtime))
                elif old[row.path] == (None, None):  # marked as handled before it was seen
                    self._conn.execute(
                        "UPDATE rule_files SET size_bytes=?, mtime=?, first_seen=?, since=? "
                        "WHERE path=?",
                        (row.size_bytes, row.mtime, now, now or row.mtime, row.path))
                elif old[row.path] != (row.size_bytes, row.mtime):
                    self._conn.execute(
                        "UPDATE rule_files SET size_bytes=?, mtime=?, since=? WHERE path=?",
                        (row.size_bytes, row.mtime, now, row.path))
            self._conn.commit()

    def seen_files(self) -> dict[str, tuple[float, float]]:
        with self._lock:
            rs = self._conn.execute(
                "SELECT path, first_seen, since FROM rule_files "
                "WHERE first_seen IS NOT NULL").fetchall()
        return {r[0]: (r[1], r[2]) for r in rs}

    def mark_handled(self, path) -> None:
        """Rules never queue this file again."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO rule_files (path, handled) VALUES (?, 1) "
                "ON CONFLICT(path) DO UPDATE SET handled=1", (_key(path),))
            self._conn.commit()

    def handled_paths(self) -> set[str]:
        """Files a rule queued, any job's source or result: all dealt with."""
        with self._lock:
            done = {r[0] for r in self._conn.execute(
                "SELECT path FROM rule_files WHERE handled=1")}
            done |= {r[0] for r in self._conn.execute("SELECT path FROM jobs")}
        return done

    def done_jobs(self) -> list[JobRow]:
        return self.jobs("done")

    # ---- damage check ----------------------------------------------------
    def save_check(self, path, size_bytes: int, mtime: float, result: str,
                   detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO health_checks VALUES (?,?,?,?,?,?)",
                (_key(path), size_bytes, mtime, result, detail, time.time()))
            self._conn.commit()

    def check_for(self, path) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM health_checks WHERE path=?", (_key(path),)).fetchone()
        return dict(r) if r else None

    # results that still describe the file in the library
    _CURRENT = ("FROM health_checks h JOIN files f ON f.path=h.path "
                "AND f.size_bytes=h.size_bytes AND f.mtime=h.mtime")

    def check_counts(self) -> tuple[int, int]:
        """(files checked, files with problems)."""
        with self._lock:
            r = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(h.result<>'ok'),0) " + self._CURRENT).fetchone()
        return r[0], r[1]

    def problem_checks(self, limit: int) -> list[dict]:
        """Files with problems, those that cannot be played first."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT h.* " + self._CURRENT + " WHERE h.result<>'ok' "
                "ORDER BY h.result<>'unplayable', lower(h.path) LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rs]

    # ---- quiet audio checks ----------------------------------------------
    _AUDIO_CURRENT = ("FROM audio_checks a JOIN files f ON f.path=a.path "
                      "AND f.size_bytes=a.size_bytes AND f.mtime=a.mtime")

    def save_audio_check(self, path, size_bytes: int, mtime: float,
                         lufs: float | None, true_peak: float | None,
                         recommended_gain: float, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO audio_checks "
                "(path, size_bytes, mtime, lufs, true_peak, recommended_gain, status, checked_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (_key(path), int(size_bytes), float(mtime), lufs, true_peak,
                 float(recommended_gain), status, time.time()))
            self._conn.commit()

    def audio_check_for(self, path) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM audio_checks WHERE path=?", (_key(path),)).fetchone()
        return dict(r) if r else None

    def audio_check_counts(self) -> tuple[int, int]:
        """(files checked, quiet files)."""
        with self._lock:
            r = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(a.status='quiet'),0) "
                + self._AUDIO_CURRENT).fetchone()
        return r[0], r[1]

    def quiet_audio_checks(self, limit: int) -> list[dict]:
        """Quiet files, quietest (lowest LUFS) first."""
        with self._lock:
            rs = self._conn.execute(
                "SELECT a.* " + self._AUDIO_CURRENT + " WHERE a.status='quiet' "
                "ORDER BY a.lufs ASC, lower(a.path) LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rs]

    # ---- Sonarr / Radarr -------------------------------------------------
    def save_arr_link(self, link: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO arr_links (job_id, pending, data) VALUES (?,?,?)",
                (link["job_id"], int(bool(link.get("pending"))), json.dumps(link)))
            self._conn.commit()

    def arr_link(self, job_id: int) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT data FROM arr_links WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(r[0]) if r else None

    def arr_links(self) -> list[dict]:
        with self._lock:
            rs = self._conn.execute("SELECT data FROM arr_links ORDER BY job_id").fetchall()
        return [json.loads(r[0]) for r in rs]

    def pending_arr_links(self) -> list[dict]:
        with self._lock:
            rs = self._conn.execute(
                "SELECT data FROM arr_links WHERE pending=1 ORDER BY job_id").fetchall()
        return [json.loads(r[0]) for r in rs]

    # ---- waiting-to-delete items ----------------------------------------
    def add_review_item(self, source_path, final_path, held_path, original_size: int,
                        new_size: int, job_id: int | None = None,
                        linked: bool = False, marker_id: str | None = None) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO review_items (source_path, final_path, held_path, original_size, "
                "new_size, created_at, status, note, job_id, linked, marker_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (str(source_path), str(final_path), str(held_path), int(original_size),
                 int(new_size), time.time(), "waiting", "", job_id, int(linked),
                 marker_id if marker_id is not None else (self.get_meta("review_marker") or "")))
            self._conn.commit()
            return int(cur.lastrowid)

    def review_items(self, status: str | None = None) -> list[ReviewRow]:
        with self._lock:
            if status is None:
                rs = self._conn.execute(
                    "SELECT * FROM review_items ORDER BY id ASC").fetchall()
            else:
                rs = self._conn.execute(
                    "SELECT * FROM review_items WHERE status=? ORDER BY id ASC",
                    (status,)).fetchall()
        return [_review_row(r) for r in rs]

    def review_item(self, item_id: int) -> ReviewRow | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM review_items WHERE id=?", (item_id,)).fetchone()
        return _review_row(r) if r else None

    def active_review_redos(self) -> dict[int, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT redo_item_id, status FROM jobs "
                "WHERE redo_item_id IS NOT NULL AND status IN ('queued','running')").fetchall()
        return dict(map(tuple, rows))

    def finish_review_redo(self, job_id: int, item_id: int, size: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE review_items SET job_id=?, new_size=? WHERE id=?",
                (job_id, size, item_id))
            self._conn.execute(
                "UPDATE jobs SET status='done', progress=1, finished_at=?, redo_publish='' WHERE id=?",
                (time.time(), job_id))

    def review_item_by_held(self, held_path,
                            statuses: tuple[str, ...] = ("waiting", "missing")) -> ReviewRow | None:
        marks = ",".join("?" for _ in statuses)  # only placeholders are built into the SQL
        with self._lock:
            r = self._conn.execute(
                f"SELECT * FROM review_items WHERE held_path=? AND status IN ({marks})",
                (str(held_path), *statuses)).fetchone()
        return _review_row(r) if r else None

    def update_review_item(self, item_id: int, **fields) -> None:
        bad = set(fields) - _REVIEW_COLUMNS
        if bad:
            raise ValueError(f"cannot update review columns: {sorted(bad)}")
        if not fields:
            return
        if "status" in fields:
            fields.setdefault("closed_at",
                              None if fields["status"] == "waiting" else time.time())
        for name in ("sidecars", "renamed"):
            if name in fields:
                fields[name] = json.dumps(list(fields[name]))
        names = list(fields)  # validated against _REVIEW_COLUMNS above
        sql = "UPDATE review_items SET " + ", ".join(f"{n}=?" for n in names) + " WHERE id=?"
        with self._lock:
            self._conn.execute(sql, [fields[n] for n in names] + [item_id])
            self._conn.commit()

    def count_review(self, status: str = "waiting") -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM review_items WHERE status=?", (status,)).fetchone()[0]

    def sum_review_bytes(self, status: str = "waiting") -> int:
        """Total size of the old videos with this status (what deleting them would free)."""
        with self._lock:
            return self._conn.execute(
                "SELECT COALESCE(SUM(original_size),0) FROM review_items WHERE status=?",
                (status,)).fetchone()[0]

    def review_bytes_saved(self) -> int:
        """Space really freed: old size minus new size, only for items already deleted."""
        with self._lock:
            return self._conn.execute(
                "SELECT COALESCE(SUM(original_size - new_size),0) FROM review_items "
                "WHERE status='deleted' AND linked=0 AND final_path<>''").fetchone()[0]
