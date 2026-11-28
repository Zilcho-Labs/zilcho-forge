"""Rules that queue new files for conversion by themselves.

A file is queued by a rule at most once. Only files first seen after a rule was made count,
unless the rule includes files already there, and a file must have stayed unchanged for the
rule's waiting period. Rules never delete anything: originals go to Waiting to Delete.
"""
import json
import logging
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from .config import Settings
from .db import Database, FileRow
from .jobqueue import JobOptions
from .options import ConvertOptions
from .review import review_status

log = logging.getLogger(__name__)

_META = "rules"
_SEEN_READY = "rules_baseline"
_LAST = "rules_last"
EVERY_S = 3600
MAX_PER_RUN = 200
PREVIEW = 200
DEFAULT_FREE_GB = 50
DEFAULT_WAIT_DAYS = 7
CODECS = ("hevc", "h264", "av1", "copy")
FORMATS = ("h264", "hevc", "av1", "mpeg2video", "mpeg4", "vc1", "other")
_KNOWN = set(FORMATS) - {"other"}
_OPTIONS = ("speed", "quality", "audio_langs", "sub_langs", "pack_subtitles", "level_audio",
            "boost", "rename", "unmonitor", "subs")


def clean_rule(raw: dict, now: float) -> dict:
    """A rule as saved, or ValueError with a plain sentence."""
    name = str(raw.get("name") or "").strip()[:60]
    if not name:
        raise ValueError("Give every rule a name.")
    codec = raw.get("codec", "hevc")
    encoder = raw.get("encoder", "gpu")
    formats = raw.get("formats") or []
    try:
        min_gb = float(raw.get("min_gb") or 0)
        wait = int(raw.get("wait_days", DEFAULT_WAIT_DAYS))
        options = ConvertOptions(**{k: raw[k] for k in _OPTIONS if raw.get(k) is not None})
    except (ValueError, TypeError):
        raise ValueError(f"One of the choices in {name} is not available.") from None
    if codec not in CODECS or encoder not in ("gpu", "cpu") or not isinstance(formats, list) \
            or any(f not in FORMATS for f in formats):
        raise ValueError(f"One of the choices in {name} is not available.")
    if not 0 <= min_gb <= 100000 or not 0 <= wait <= 365:
        raise ValueError(f"{name}: the size or waiting period is out of range.")
    saved = json.loads(options.to_json())
    return {"id": str(raw.get("id") or uuid.uuid4().hex[:8])[:32], "name": name,
            "enabled": raw.get("enabled") is True,
            "folder": str(raw.get("folder") or ""), "min_gb": min_gb, "formats": formats,
            "wait_days": wait, "include_existing": raw.get("include_existing") is True,
            "created": float(raw.get("created") or now), "codec": codec, "encoder": encoder,
            **{k: saved[k] for k in _OPTIONS}}


def load(db: Database) -> dict:
    try:
        data = json.loads(db.get_meta(_META) or "{}")
        return {"rules": list(data.get("rules", [])),
                "min_free_gb": float(data.get("min_free_gb", DEFAULT_FREE_GB))}
    except (ValueError, TypeError, AttributeError):
        return {"rules": [], "min_free_gb": float(DEFAULT_FREE_GB)}


def matches(rule: dict, row: FileRow) -> bool:
    """Folder, size and format; says nothing about waiting or earlier work."""
    if row.video_codec == "unknown" or row.state == "failed":
        return False
    if rule["folder"] and not row.path.startswith(rule["folder"].rstrip("/") + "/"):
        return False
    if row.size_bytes < rule["min_gb"] * 1e9:
        return False
    formats = rule["formats"]
    if formats and row.video_codec not in formats and not (
            "other" in formats and row.video_codec not in _KNOWN):
        return False
    return rule["codec"] == "copy" or row.video_codec != rule["codec"]


class RuleRunner:
    def __init__(self, db: Database, settings: Settings, queue, scans,
                 encoder_for: Callable[[str, str, ConvertOptions], tuple | None],
                 clock=time.time, free_bytes=lambda p: shutil.disk_usage(p).free):
        self._db = db
        self._settings = settings
        self._queue = queue
        self._scans = scans
        # (choice, codec, options) -> (encoder id, device, options), or None if not possible
        self._encoder_for = encoder_for
        self._clock = clock
        self._free = free_bytes
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.message = ""

    # ---- settings ----------------------------------------------------------
    def save(self, raw_rules: list[dict], min_free_gb: float) -> dict:
        now = self._clock()
        if len(raw_rules) > 50:
            raise ValueError("At most 50 rules can be saved.")
        if not 0 <= min_free_gb <= 100000:
            raise ValueError("The free space to keep is out of range.")
        with self._lock:
            old = {r["id"]: r for r in load(self._db)["rules"]}
            rules = []
            for raw in raw_rules:
                known = old.get(raw.get("id"))
                rule = clean_rule({**raw, "created": known["created"] if known else None}, now)
                if rule["folder"]:
                    rule["folder"] = Path(rule["folder"]).as_posix()
                rules.append(rule)
            if len({r["id"] for r in rules}) != len(rules):
                raise ValueError("Two rules share the same identity. Reload the page.")
            data = {"rules": rules, "min_free_gb": min_free_gb}
            self._db.set_meta(_META, json.dumps(data))
            return data

    def state(self) -> dict:
        return {**load(self._db), "message": self.message,
                "last_run": float(self._db.get_meta(_LAST) or 0) or None,
                "ready": bool(self._db.get_meta(_SEEN_READY))}

    # ---- which files -----------------------------------------------------
    def _roots(self) -> list[Path]:
        return [Path(r) for r in self._settings.library_roots]

    def observe(self) -> None:
        """Remember when each library file was first seen and when it last changed. The very
        first time, everything there counts as already there."""
        with self._lock:
            first_time = not self._db.get_meta(_SEEN_READY)
            now = 0.0 if first_time else self._clock()
            rows = [r for root in self._roots() for r in self._db.files_under(root)]
            self._db.note_seen(rows, now)
            if first_time:
                self._db.set_meta(_SEEN_READY, "1")

    def candidates(self, rules: list[dict]) -> list[tuple[dict, FileRow, float]]:
        """(first matching rule, file, when it may be queued) for files not yet handled."""
        # before the first real look (after a scan) everything counts as already there
        seen = self._db.seen_files() if self._db.get_meta(_SEEN_READY) else None
        handled = self._db.handled_paths()
        out = []
        for root in self._roots():
            for row in self._db.files_under(root):
                note = (0.0, row.mtime) if seen is None else seen.get(row.path)
                if row.path in handled or note is None:
                    continue
                first, since = note
                for rule in rules:
                    if not matches(rule, row):
                        continue
                    if not rule["include_existing"] and first < rule["created"]:
                        continue
                    out.append((rule, row, since + rule["wait_days"] * 86400))
                    break
        return out

    def preview(self, raw: dict) -> dict:
        """What a rule would take, without queuing anything."""
        now = self._clock()
        rule = clean_rule(raw, now)
        known = next((r for r in load(self._db)["rules"] if r["id"] == rule["id"]), None)
        rule["created"] = known["created"] if known else now
        if rule["folder"]:
            rule["folder"] = Path(rule["folder"]).as_posix()
        found = self.candidates([rule])
        files = [{"path": row.path, "size": row.size_bytes, "from": when if when > now else None}
                 for _, row, when in found[:PREVIEW]]
        matching_now = sum(1 for root in self._roots() for row in self._db.files_under(root)
                           if matches(rule, row))
        return {"count": len(found), "files": files, "matching_in_library": matching_now}

    # ---- queueing ------------------------------------------------------------
    def evaluate(self) -> int:
        """Queue what is due. Returns how many files were added."""
        with self._lock:
            data = load(self._db)
            rules = [r for r in data["rules"] if r["enabled"]]
            self.message = ""
            if not rules:
                return 0
            state, why = review_status(self._settings, self._db)
            if state != "ready":
                self.message = ("Rules are waiting: the waiting folder is not ready. "
                                + (why or "Set one up first.")).strip()
                return 0
            keep = data["min_free_gb"] * 1e9
            try:
                spare = self._free(self._settings.review_dir) - keep
            except OSError:
                self.message = "Rules are waiting: the free space could not be read."
                return 0
            spare -= sum(j.original_size for status in ("queued", "running")
                         for j in self._db.jobs(status))
            now = self._clock()
            added = 0
            for rule, row, when in self.candidates(rules):
                if when > now:
                    continue
                if added >= MAX_PER_RUN:
                    break
                if row.size_bytes > spare:
                    self.message = ("Rules are waiting: the waiting folder's drive would have "
                                    f"less than {data['min_free_gb']:g} GB free.")
                    break
                options = ConvertOptions(**{k: rule[k] for k in _OPTIONS})
                chosen = self._encoder_for(rule["encoder"], rule["codec"], options)
                if chosen is None:
                    self.message = f"{rule['name']}: this server cannot make that format yet."
                    continue
                encoder, device, options = chosen
                try:
                    ids = self._queue.enqueue(
                        [Path(row.path)], JobOptions(rule["codec"], encoder, device, options))
                except ValueError:
                    continue
                self._db.mark_handled(row.path)
                if ids:
                    added += 1
                    spare -= row.size_bytes
            return added

    def run(self, wait_for_scan: float = 6 * 3600) -> int:
        """Look for new files (a library scan), then queue what is due."""
        started = self._scans.start(self._roots())
        deadline = time.monotonic() + wait_for_scan
        while self._scans.progress()["running"]:
            if self._stop.wait(1.0) or time.monotonic() > deadline:
                return 0
        if started and self._scans.progress()["cancelled"]:
            return 0
        self.observe()
        added = self.evaluate()
        self._db.set_meta(_LAST, str(self._clock()))
        return added

    # ---- background -------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._loop, name="forge-rules", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(60):
            try:
                if not any(r["enabled"] for r in load(self._db)["rules"]):
                    continue
                if self._clock() - float(self._db.get_meta(_LAST) or 0) >= EVERY_S:
                    self.run()
            except Exception:
                log.exception("running the rules failed")
