"""Job queue: persists conversion jobs and runs them on worker threads."""
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from zilcho_forge import estimate, naming, prefs, rename, tags
from zilcho_forge.config import Settings
from zilcho_forge.convert import ConvertResult, RedoOutput, cleanup_stale_temp, convert_file, path_key
from zilcho_forge.db import Database, JobRow, ReviewRow
from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import probe
from zilcho_forge.tracks import find_sidecars
from zilcho_forge.review import RedoError, ReviewService, record_sidecar, review_status

log = logging.getLogger(__name__)

_CANCELLED = "Cancelled."
_CRASH_REASON = "Something went wrong while converting this file."
_PROGRESS_INTERVAL_S = 1.0
_PAUSED_KEY = "queue_manually_paused"
_CLAIM_PAGE = 20
_MISSES = 3  # failed checks in a row before a waiting swap goes ahead without that server
_RECORD_WARNING = ("Converted, but the library record could not be updated. "
                   "Run a scan to refresh it.")


@dataclass(frozen=True)
class JobOptions:
    codec: str
    encoder_id: str
    device: str | None = None
    convert: ConvertOptions = ConvertOptions()


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _final_key(path) -> str:
    # lower() so names differing only by case collide on every OS, not just Windows
    return _norm(Path(path).with_suffix(".mkv")).lower()


def _real(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _under(path, root) -> bool:
    p, r = _real(path), _real(root)
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


class JobQueue:
    def __init__(self, db: Database, settings: Settings, convert=convert_file, arr=None,
                 gate: Callable[[], str] | None = None, subs=None, watching=None):
        # a StreamWatch: a file being watched is neither started nor replaced
        self._watching = watching
        self._subs = subs  # Zilcho Subs requests; None when not wanted (tests)
        # asked before a job starts; a non-empty answer says why it must wait
        self._gate = gate
        self.waiting_reason = ""
        self._arr = arr  # Sonarr/Radarr updates; None when not wanted (tests)
        self._db = db
        self._settings = settings
        self._convert = convert
        self._lock = threading.RLock()
        self._paused = db.get_meta(_PAUSED_KEY) == "1"
        self._running: dict[int, str] = {}  # job id -> final output key
        self._cancel: set[int] = set()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._starter: threading.Thread | None = None
        # Cleared by start() while the background start-up cleanup runs; set (= done) otherwise.
        self.startup_done = threading.Event()
        self.startup_done.set()
        self._review = ReviewService(db, settings, self.startup_done)

    # ---- control -------------------------------------------------------
    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self) -> None:
        with self._lock:
            self._db.set_meta(_PAUSED_KEY, "1")
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._db.set_meta(_PAUSED_KEY, "0")
            self._paused = False

    def enqueue(self, paths: list[Path], options: JobOptions, priority: int = 0,
                user_id: int | None = None, user_name: str = "") -> list[int]:
        rows = []
        for p in paths:
            row = self._db.get(p)
            if row is None:
                raise ValueError(f"Not a known library file: {p}")
            if not any(_under(p, root) for root in self._settings.library_roots):
                raise ValueError(f"Not inside a library folder: {p}")
            rows.append(row)
        ids: list[int] = []
        with self._lock:
            active = self._db.active_job_paths()
            for row in rows:
                if row.path in active:
                    continue
                active.add(row.path)
                ids.append(self._db.add_job(
                    row.path, options.codec, options.encoder_id, False,
                    options.device, priority, row.size_bytes, options.convert,
                    user_id=user_id, user_name=user_name))
                self._db.set_state(row.path, "queued")
        return ids

    def retry_failed(self, only_user: int | None = None) -> int:
        count = 0
        redos = []
        with self._lock:
            active = self._db.active_job_paths()
            for job in self._db.jobs("failed"):
                if job.archived or (only_user is not None and job.user_id != only_user):
                    continue
                if job.redo_item_id is not None:
                    if only_user is None:
                        redos.append(job)
                    continue
                row = self._db.get(job.path)
                if row is None or row.state != "failed" or job.path in active:
                    continue
                active.add(job.path)
                self._db.update_job(job.id, status="queued", progress=0.0, reason="",
                                    detail="", finished_at=None, started_at=None,
                                    subs_state="", subs_id="", subs_note="", subs_tries=0,
                                    subs_since=None)
                self._db.set_state(job.path, "queued")
                count += 1
        for job in sorted(redos, key=lambda job: job.id, reverse=True):
            try:
                self._review.queue_redo(job.redo_item_id, lambda item: self._retry_redo(job, item))
            except (RedoError, OSError):
                continue
            count += 1
        return count

    def _check_redo_path(self, path: str) -> None:
        if any(_final_key(p) == _final_key(path) for p in self._db.active_job_paths()):
            raise RedoError("A conversion is already queued for this video.")

    def _retry_redo(self, job: JobRow, item: ReviewRow) -> int:
        with self._lock:
            current = self._db.job(job.id)
            if (current is None or current.status != "failed" or current.archived
                    or _norm(job.path) != _norm(item.final_path) or (item.job_id or 0) >= job.id):
                raise RedoError("A newer conversion is available for this video.")
            self._check_redo_path(item.final_path)
            self._db.update_job(job.id, status="queued", progress=0.0, reason="", detail="",
                                finished_at=None, started_at=None, redo_publish="")
            return job.id

    def enqueue_redo(self, item: ReviewRow, options: JobOptions,
                     user_id: int, user_name: str) -> int:
        with self._lock:
            self._check_redo_path(item.final_path)
            return self._db.add_job(item.final_path, options.codec, options.encoder_id, False,
                                    options.device, 0, item.original_size, options.convert,
                                    user_id=user_id, user_name=user_name, redo_item_id=item.id)

    def cancel(self, job_id: int) -> None:
        job = self._db.job(job_id)
        if job is not None and job.status == "queued":
            self._tell_arr(job, None)  # does nothing unless it had started before
        with self._lock:
            job = self._db.job(job_id)
            if job is None:
                return
            if job.status == "queued":
                self._db.update_job(job_id, status="cancelled", finished_at=time.time())
                if job.redo_item_id is None:
                    self._db.set_state(job.path, "pending")
            elif job.status == "running":
                self._cancel.add(job_id)

    def remove(self, job_ids: list[int], only_user: int | None = None) -> int:
        """Take waiting, failed or cancelled jobs off the queue (they stay in History).
        A job that is converting is left alone."""
        count = 0
        unfinished = []  # their monitoring is checked once more
        with self._lock:
            for job_id in dict.fromkeys(job_ids):
                job = self._db.job(job_id)
                if job is None or job.archived or job.status not in (
                        "queued", "failed", "cancelled"):
                    continue
                if only_user is not None and job.user_id != only_user:
                    continue
                if job.status == "queued":
                    self._db.update_job(job_id, status="cancelled", finished_at=time.time(),
                                        archived=1)
                    if job.redo_item_id is None:
                        self._db.set_state(job.path, "pending")
                else:
                    self._db.update_job(job_id, archived=1)
                unfinished.append(job_id)
                count += 1
        if self._arr is not None:
            for job_id in unfinished:
                try:
                    self._arr.check(job_id)
                except Exception:
                    log.exception("could not check monitoring for job %s", job_id)
        return count

    def clear(self) -> int:
        with self._lock:
            return self.remove([j.id for status in ("queued", "failed", "cancelled")
                                for j in self._db.jobs(status)])

    def move(self, job_ids: list[int], where: str, before: int | None = None) -> None:
        """Reorder waiting jobs: "top", "bottom", "up", "down" (one place each) or "before"
        another waiting job. Moved jobs keep their order among themselves."""
        if where not in ("top", "bottom", "up", "down", "before"):
            raise ValueError(f"unknown move: {where}")
        with self._lock:
            order = [j.id for j in self._db.jobs("queued")]
            chosen = set(job_ids) & set(order)
            if not chosen:
                return
            picked = [i for i in order if i in chosen]
            rest = [i for i in order if i not in chosen]
            if where == "top":
                order = picked + rest
            elif where == "bottom":
                order = rest + picked
            elif where == "before":
                if before not in rest:
                    return
                at = rest.index(before)
                order = rest[:at] + picked + rest[at:]
            else:
                up = where == "up"
                places = range(1, len(order)) if up else range(len(order) - 2, -1, -1)
                for n in places:
                    other = n - 1 if up else n + 1
                    if order[n] in chosen and order[other] not in chosen:
                        order[n], order[other] = order[other], order[n]
            self._db.set_priorities(order)

    # ---- running -------------------------------------------------------
    def _could_start(self) -> bool:
        return bool(not self._paused and len(self._running) < self._settings.max_jobs
                    and self._db.count_jobs("queued"))

    def _held(self) -> bool:
        """Ask the gate, outside the lock (it may ask other servers), and only when a job
        could otherwise start."""
        if self._gate is None:
            return False
        if not self._could_start():
            self.waiting_reason = ""
            return False
        try:
            self.waiting_reason = self._gate()
        except Exception:
            log.exception("could not tell whether a job may start")
            self.waiting_reason = ""
        return bool(self.waiting_reason)

    def _look(self):
        """What is being watched now, asked outside the lock; None if it cannot be told."""
        if self._watching is None or not self._could_start():
            return None
        try:
            return self._watching.look()
        except Exception:
            log.exception("could not tell what is being watched")
            return None

    def _claim(self) -> JobRow | None:
        if self._held():
            return None
        view = self._look()
        watched = ""  # why the first skipped file has to wait
        with self._lock:
            if self._paused or len(self._running) >= self._settings.max_jobs:
                return None
            busy = set(self._running.values())
            offset = 0
            while True:
                page = self._db.next_queued_jobs(_CLAIM_PAGE, offset)
                for job in page:
                    final = _final_key(job.path)
                    if (self._subs is not None and job.options.subs == "first"
                            and job.subs_state not in ("done", "failed")):
                        continue  # waiting for its subtitles; others carry on
                    if final in busy:
                        continue
                    why = view.reason_for(job.path) if view is not None else ""
                    if why:
                        watched = watched or why
                        continue
                    if view is not None:
                        self.waiting_reason = ""
                    self._running[job.id] = final
                    # a job queued by 0.1 may still ask to delete the original: from now
                    # on it runs like any other, so record that before it starts
                    self._db.update_job(job.id, status="running", progress=0.0,
                                        stage="", quality=None, quality_note="", audio_note="", repair_note="",
                                        started_at=time.time(), delete_original=0)
                    return job
                if len(page) < _CLAIM_PAGE:
                    if view is not None:
                        self.waiting_reason = watched
                    return None
                offset += _CLAIM_PAGE

    def _swap_wait(self, path: str, unchecked: set) -> Callable[[], str]:
        """Asked before a job replaces its original; a non-empty answer says to wait.
        `unchecked` collects servers that could not be asked when it was let through."""
        holders, misses, last = set(), 0, ""

        def wait() -> str:
            nonlocal holders, misses, last
            try:
                view = self._watching.look(fresh=True)
            except Exception:
                log.exception("could not tell whether %s is being watched", path)
                return ""
            why = view.reason_for(path)
            if why:
                holders, misses, last = view.holders(path), 0, why
                return why
            if holders & view.unreachable:  # one missed answer must not end the wait
                misses += 1
                if misses < _MISSES:
                    return last
            unchecked.update(view.unreachable)
            return ""

        return wait

    def run_once(self) -> bool:
        job = self._claim()
        if job is None:
            return False
        try:
            self._run(job)
        finally:
            with self._lock:
                self._running.pop(job.id, None)
                self._cancel.discard(job.id)
        return True

    def _run(self, job: JobRow) -> None:
        last = [0.0]

        def on_progress(frac: float) -> None:
            now = time.monotonic()
            if now - last[0] >= _PROGRESS_INTERVAL_S:
                last[0] = now
                self._db.update_job(job.id, progress=float(frac))

        def on_stage(name: str) -> None:
            last[0] = 0.0  # each stage starts from nothing and reports at once
            self._db.update_job(job.id, stage=name, progress=0.0)

        extra = {}
        unchecked: set[str] = set()
        if self._watching is not None:
            extra["wait_to_replace"] = self._swap_wait(job.path, unchecked)
        switches = prefs.load(self._db)
        if switches.gpu_decode:
            extra["hw_read"] = True
        if switches.quality_score:
            extra["score_quality"] = True
        if job.redo_item_id is not None:
            self._run_redo(job, on_progress, on_stage, unchecked, extra)
            return
        state, warning = review_status(self._settings, self._db)
        if state in ("marker", "foreign"):
            # wrong or empty waiting folder: never start in hold mode, never fall back silently
            self._fail(job, warning)
            return
        review = Path(self._settings.review_dir) if state == "ready" else None
        if review is not None:
            extra |= {"review_dir": review, "library_roots": list(self._settings.library_roots),
                     "on_held": lambda o, h, f, s: self._on_held(o, h, f, s, job.id),
                     "held_is_ours": self._is_ours}
        options = self._with_subtitles(job, review)
        if options != ConvertOptions():
            extra["options"] = options
            if review is not None and options.move_subtitles:
                extra["on_sidecar"] = lambda video, source, held, size: record_sidecar(
                    self._db, video, source, held, size)
        early: list[str] = []
        details, notes = None, []
        if self._arr is not None:
            early = self._arr.protect(job.id, job.path, job.options.unmonitor)
            details, notes = self._arr.details(job.id, job.path)
        inside = tags.build(details, switches.release_group)
        if inside:
            extra["tags"] = inside
        source = self._db.get(job.path)  # what it was, before anything replaces it
        try:
            result = self._convert(
                Path(job.path), job.codec, job.encoder_id, self._settings.temp_dir,
                False,  # originals are only ever deleted from the Waiting to Delete page
                self._settings.threads, job.device,
                on_progress=on_progress, should_cancel=lambda: job.id in self._cancel,
                full_check=True, on_stage=on_stage, **extra)
        except Exception as e:  # never let a job kill the worker
            self._fail(job, _CRASH_REASON, f"{type(e).__name__}: {e}")
            self._tell_arr(job, None)
            return
        if not result.ok:
            placed = result.new_path if result.reason != _CANCELLED else None
            if placed and Path(placed).exists():
                result.warnings.extend(self._tell_arr(job, placed))
            else:
                result.warnings.extend(self._tell_arr(job, None))
            self._finish_failed(job, result)
            return
        if getattr(result, "skipped", False):
            self._tell_arr(job, None)
            self._record_audio_ok(Path(job.path), result)
            self._db.set_state(job.path, "pending")
            self._db.update_job(
                job.id, status="done", progress=1.0, reason=result.reason,
                detail=result.detail, warnings=result.warnings,
                audio_note=getattr(result, "audio_note", ""),
                bytes_saved=0, new_size=result.original_size,
                finished_at=time.time(),
            )
            return
        if getattr(result, "held_path", None):
            self._register_held(job, result)
        score = getattr(result, "quality", None)
        if score is not None:
            self._db.update_job(job.id, quality=score.value, quality_note=score.note)
        result.warnings.extend(notes)
        result.warnings.extend(
            f"{name} could not be reached, so Forge replaced the file without knowing whether "
            "it was being watched there." for name in sorted(unchecked))
        if job.subs_note:
            result.warnings.append(job.subs_note)
        if job.options.rename:
            self._rename(job, result, switches, details)
        late = self._tell_arr(job, result.new_path)
        if late:  # an early problem that has since worked is not worth reporting
            result.warnings.extend(dict.fromkeys([*early, *late]))
        try:
            self._db.mark_handled(result.new_path)  # rules leave the new video alone
            self._finish_ok(job, result)
        except Exception as e:
            # The file really changed, so the job is done; only the record is stale.
            self._finish_ok_degraded(job, result, f"{type(e).__name__}: {e}")
        try:
            new_size = Path(result.new_path).stat().st_size
        except (OSError, TypeError):
            new_size = 0
        estimate.record(self._db, source, job.options, job.codec, job.encoder_id,
                        new_size, "job", job.id)
        if self._subs is not None and job.options.subs == "now":
            try:
                self._subs.after(job.id, result.new_path)
            except Exception:
                log.exception("could not ask for subtitles after job %s", job.id)

    def _run_redo(self, job: JobRow, on_progress, on_stage, unchecked, extra) -> None:
        def publish(staged, result):
            result.warnings.extend(
                f"{name} could not be reached before Forge replaced the video."
                for name in sorted(unchecked))
            self._review.publish_redo(job, staged, final, before, result)

        try:
            held, final, before, sidecars = self._review.redo_inputs(job)
            result = self._convert(
                held, job.codec, job.encoder_id, self._settings.temp_dir,
                False, self._settings.threads, job.device, options=job.options,
                on_progress=on_progress, on_stage=on_stage,
                should_cancel=lambda: job.id in self._cancel, full_check=True,
                redo=RedoOutput(final, sidecars, publish), **extra)
        except Exception as e:
            current = self._db.job(job.id)
            try:
                if current.status == "done" or self._review.recover_redo(current):
                    self._refresh_redo(job.path)
                    return
            except Exception:
                log.exception("Could not record published redo %s. It will be checked at startup.", job.id)
                return
            reason = str(e) if isinstance(e, RedoError) else "Forge could not finish the redo."
            result = ConvertResult(False, reason, detail="" if isinstance(e, RedoError) else str(e))
        if result.ok:
            self._refresh_redo(job.path)
            self._record_audio_ok(Path(job.path), result)
            return
        status = "cancelled" if result.reason == _CANCELLED or job.id in self._cancel else "failed"
        self._db.update_job(job.id, status=status, reason=result.reason, detail=result.detail,
                            warnings=result.warnings, finished_at=time.time(), redo_publish="")

    def _refresh_redo(self, path) -> None:
        try:
            self._db.upsert_file(probe(Path(path)), state="done")
            self._db.set_state(path, "done")
            self._db.mark_handled(path)
        except Exception:
            log.exception("Could not refresh the library record for redo %s", path)

    def _with_subtitles(self, job: JobRow, review) -> ConvertOptions:
        """For "subtitles first": pack the files beside the video, the requested languages
        included, and move the loose files to the waiting folder when there is one."""
        options = job.options
        if self._subs is None or options.subs != "first" or not find_sidecars(Path(job.path)):
            return options
        keep = options.sub_langs
        if keep is not None:
            keep = tuple(dict.fromkeys([*keep, *self._subs.languages()]))
        return replace(options, pack_subtitles=True, sub_langs=keep,
                       move_subtitles=options.move_subtitles or review is not None)

    def _tell_arr(self, job: JobRow, new_path) -> list[str]:
        """new_path None means nothing was replaced, so monitoring goes back as it was."""
        if self._arr is None:
            return []
        try:
            if new_path is None:
                return self._arr.failed(job.id)
            return self._arr.finished(job.id, new_path)
        except Exception:
            log.exception("could not update Sonarr or Radarr after job %s", job.id)
            return []

    def _rename(self, job: JobRow, result: ConvertResult, switches: prefs.Prefs,
                details: dict | None) -> None:
        """Give the finished video its new name. Never fails the job: the conversion is
        already safely done, so any problem only leaves the old name."""
        try:
            video = Path(result.new_path)
            info = probe(video)
            stem = naming.new_stem(Path(job.path).stem, info.width, info.height,
                                   info.video_codec, switches.release_group,
                                   tags.movie_id(details, switches.id_in_name))
            if stem is None:
                result.warnings.append(
                    "The name was not changed because the title could not be read from it safely.")
                return
            done = rename.apply(video, stem)
            result.warnings.extend(done.warnings)
            if not done.records:
                return
            result.new_path = done.path
            if getattr(result, "held_path", None):
                item = self._db.review_item_by_held(result.held_path, ("waiting",))
                if item is not None:
                    self._db.update_review_item(item.id, final_path=str(done.path),
                                                renamed=done.records)
        except Exception:
            log.exception("could not rename %s", result.new_path)
            result.warnings.append("The name could not be changed.")

    def _review_dir(self) -> Path | None:
        state, _ = review_status(self._settings, self._db)
        return Path(self._settings.review_dir) if state == "ready" else None

    def _register_held(self, job: JobRow, result: ConvertResult) -> None:
        """Make sure the old video waiting for deletion is recorded (normally convert_file
        already did, before removing its aside). Never lets a DB problem fail the job."""
        try:
            new_path = Path(result.new_path)
            self._on_held(result.original_path or job.path, result.held_path, new_path,
                          result.original_size or job.original_size, job.id)
            if getattr(result, "linked", False):
                item = self._db.review_item_by_held(result.held_path)
                if item is not None:
                    self._db.update_review_item(item.id, linked=1)
        except Exception:
            log.exception("could not record the waiting item for %s", result.held_path)
            result.warnings.append(
                f"The old video is in {result.held_path} but could not be listed for deletion.")

    def _is_ours(self, path: Path) -> bool:
        """True only for a live item of the CURRENT waiting folder (so it may be reused):
        status waiting, a known converted file, and a blank-or-current folder id."""
        item = self._db.review_item_by_held(path, ("waiting",))
        if item is None or not item.final_path:
            return False
        return item.marker_id in ("", self._db.get_meta("review_marker") or "")

    def _on_held(self, original: Path, held: Path, final: Path, size_old: int,
                 job_id: int | None = None) -> None:
        """Record an old video waiting for deletion. Idempotent only for a live item of the
        current waiting folder (crash retry); a stale row at the same path is superseded so
        the new original is always manageable."""
        with self._lock:
            if self._is_ours(held):
                return
            while True:
                stale = self._db.review_item_by_held(held)
                if stale is None:
                    break
                self._db.update_review_item(stale.id, status="superseded",
                                            note="Replaced by a newer conversion.")
            try:
                new_size = Path(final).stat().st_size
            except OSError:
                new_size = 0
            self._db.add_review_item(original, final, held, size_old, new_size, job_id)

    def _record_audio_ok(self, path: Path, result: ConvertResult) -> None:
        lufs = getattr(result, "audio_lufs", None)
        if lufs is None:
            return
        try:
            from .audio import TARGET_LUFS
            st = path.stat()
            gain = float(getattr(result, "audio_gain_db", 0.0) or 0.0)
            leveled = bool(getattr(result, "audio_leveled", False))
            after_lufs = round(lufs + gain, 1) if gain > 0 else lufs
            if leveled and after_lufs < TARGET_LUFS:
                after_lufs = TARGET_LUFS
            self._db.save_audio_check(
                path, st.st_size, st.st_mtime, after_lufs,
                getattr(result, "audio_true_peak", None), 0.0, "ok",
            )
        except OSError:
            pass

    def _finish_ok(self, job: JobRow, result: ConvertResult) -> None:
        new_path = Path(result.new_path)
        info = probe(new_path)
        self._db.upsert_file(info, state="done")
        self._db.set_state(new_path, "done")  # upsert keeps "queued" when the size changed
        self._settle_original(job, new_path)
        self._record_audio_ok(new_path, result)
        self._db.update_job(job.id, status="done", progress=1.0, reason=result.reason,
                            detail=result.detail, warnings=result.warnings,
                            audio_note=getattr(result, "audio_note", ""),
                            repair_note=getattr(result, "repair_note", ""),
                            bytes_saved=result.bytes_saved, new_size=info.size_bytes,
                            finished_at=time.time())

    def _settle_original(self, job: JobRow, new_path: Path) -> None:
        """The source row must not stay queued/failed once its job has finished."""
        if _norm(new_path) == _norm(job.path):
            return
        if Path(job.path).exists():
            self._db.set_state(job.path, "pending")
        else:
            self._db.delete_file(job.path)

    def _finish_ok_degraded(self, job: JobRow, result: ConvertResult, detail: str) -> None:
        """Convert succeeded but updating the record failed: still done, with a warning."""
        new_path = Path(result.new_path) if result.new_path else Path(job.path)
        try:
            if _norm(new_path) == _norm(job.path):
                self._db.set_state(job.path, "done")
            else:
                self._settle_original(job, new_path)
        except Exception:
            pass
        try:
            new_size = new_path.stat().st_size
        except OSError:
            new_size = 0
        self._db.update_job(job.id, status="done", progress=1.0, reason=result.reason,
                            detail=f"{result.detail}\n{detail}".strip(),
                            warnings=[*result.warnings, _RECORD_WARNING],
                            audio_note=getattr(result, "audio_note", ""),
                            repair_note=getattr(result, "repair_note", ""),
                            bytes_saved=result.bytes_saved, new_size=new_size,
                            finished_at=time.time())

    def _finish_failed(self, job: JobRow, result: ConvertResult) -> None:
        if result.reason == _CANCELLED or job.id in self._cancel:
            self._db.update_job(job.id, status="cancelled", reason=result.reason,
                                finished_at=time.time())
            self._db.set_state(job.path, "pending")
        elif result.new_path and Path(result.new_path).exists():
            # the new video is already in place (only the old video's bookkeeping failed):
            # make sure it shows up in the library, and report the job as failed
            new_path = Path(result.new_path)
            try:
                self._db.upsert_file(probe(new_path), state="done")
                self._db.set_state(new_path, "done")
                self._settle_original(job, new_path)
            except Exception:
                log.exception("could not record the new file %s", new_path)
            self._db.update_job(job.id, status="failed", reason=result.reason,
                                detail=result.detail, warnings=result.warnings,
                                finished_at=time.time())
        else:
            self._fail(job, result.reason, result.detail, result.warnings)

    def _fail(self, job: JobRow, reason: str, detail: str = "", warnings=None) -> None:
        self._db.update_job(job.id, status="failed", reason=reason, detail=detail,
                            warnings=warnings or [], finished_at=time.time())
        self._db.set_state(job.path, "failed", reason)

    # ---- workers -------------------------------------------------------
    def cleanup_temp(self) -> int:
        """Start-up only: remove stale temp files and requeue jobs a crash left running."""
        with self._lock:
            crashed = [j for j in self._db.jobs("running") if j.id not in self._running]
            # Only keep-mode jobs create ".original" files (and their own name is guaranteed
            # free of one), so only those may have a kept original restored. A job that was
            # running under 0.1 may be a delete-mode one.
            restore_for = {path_key(j.path) for j in crashed
                           if not j.delete_original and j.redo_item_id is None}
            for job in crashed:
                if job.redo_item_id is not None and self._review.recover_redo(job):
                    self._refresh_redo(job.path)
                    continue
                self._db.update_job(job.id, status="queued", progress=0.0, started_at=None,
                                    redo_publish="")
                if job.redo_item_id is None:
                    self._db.set_state(job.path, "queued")
        for job in crashed:  # interrupted: monitoring goes back until it runs again
            self._tell_arr(job, None)
        state, _ = review_status(self._settings, self._db)
        review = Path(self._settings.review_dir) if state == "ready" else None
        removed = cleanup_stale_temp(self._settings.temp_dir, self._settings.library_roots,
                                     restore_for=restore_for, review_dir=review,
                                     on_held=self._on_held, is_ours=self._is_ours,
                                     hold_old=state != "ready")
        return removed

    def start(self) -> None:
        """Returns at once. Cleanup runs in a background thread; workers start after it."""
        self._threads = [t for t in self._threads if t.is_alive()]
        if (self._threads or (self._starter and self._starter.is_alive())) \
                and not self._stop.is_set():
            return  # already running
        stop = self._stop = threading.Event()
        self.startup_done.clear()
        self._starter = threading.Thread(target=self._startup, args=(stop,),
                                         name="forge-startup", daemon=True)
        self._starter.start()

    def _startup(self, stop: threading.Event) -> None:
        try:
            self.cleanup_temp()  # also resets crashed running jobs, before any claim
        except Exception:
            log.exception("start-up cleanup failed")
        finally:
            self.startup_done.set()
        with self._lock:
            if stop.is_set():
                return
            # Workers from before a stop() that are still finishing a job count toward the
            # limit and stay stopped; they are never revived.
            for i in range(max(0, self._settings.max_jobs - len(self._threads))):
                t = threading.Thread(target=self._worker, args=(stop,),
                                     name=f"forge-worker-{i}", daemon=True)
                t.start()
                self._threads.append(t)

    def _worker(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                busy = self.run_once()
            except Exception:
                busy = False
            if not busy:
                stop.wait(0.5)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        deadline = time.monotonic() + timeout
        if self._starter is not None:
            self._starter.join(max(0.0, deadline - time.monotonic()))
        for t in list(self._threads):
            t.join(max(0.0, deadline - time.monotonic()))
        self._threads = [t for t in self._threads if t.is_alive()]

    # ---- reporting -----------------------------------------------------
    def stats(self) -> dict:
        """Dashboard numbers. avg_reduction_pct is the size-weighted figure over finished
        jobs: 100 * (1 - total new size / total original size), 0 when there are none."""
        saved, original, new = self._db.finished_job_totals()
        # A held original has not freed anything yet: it counts once it is really deleted.
        saved += self._db.review_bytes_saved()
        return {
            "files_total": self._db.count_files(),
            "files_done": self._db.count_files("done"),
            "files_failed": self._db.count_files("failed"),
            "jobs_queued": self._db.count_jobs("queued"),
            "jobs_running": self._db.count_jobs("running"),
            "bytes_saved_total": saved,
            "bytes_waiting": self._db.sum_review_bytes("waiting"),
            "files_waiting_delete": self._db.count_review("waiting"),
            "avg_reduction_pct": 100.0 * (1 - new / original) if original else 0.0,
            "current": [{"id": j.id, "path": j.path, "progress": j.progress, "stage": j.stage}
                        for j in self._db.jobs("running")],
        }
