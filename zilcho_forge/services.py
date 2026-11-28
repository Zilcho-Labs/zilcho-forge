"""Background helpers the API shares: cached hardware detection and one-at-a-time scans."""
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import scanner
from .db import Database
from .hardware import Encoder
from .options import SPEEDS
from .sysinfo import UNKNOWN_SYSTEM

log = logging.getLogger("zilcho_forge")
_DETECT_FAILED = "Hardware detection failed, so this could not be checked."


class HardwareCache:
    """Runs hardware detection once in a daemon thread and keeps the result."""

    def __init__(self, detect: Callable[[], list[Encoder]],
                 read_system: Callable[[], dict]):
        self._detect = detect
        self._read_system = read_system
        self._system: dict = dict(UNKNOWN_SYSTEM)
        self._ready = threading.Event()
        self._encoders: list[Encoder] = []
        threading.Thread(target=self._run, name="forge-hardware", daemon=True).start()

    def _run(self) -> None:
        try:
            encoders = list(self._detect())
        except Exception:
            log.exception("Hardware detection crashed; falling back to the processor only.")
            encoders = [Encoder("cpu", "CPU (software)", ["h264", "hevc"], True,
                                "Hardware detection failed; assuming H.264 and H.265 work.",
                                list(SPEEDS))]
            encoders += [Encoder(i, label, [], False, _DETECT_FAILED) for i, label in (
                ("qsv", "Intel QuickSync"), ("nvenc", "NVIDIA NVENC"), ("vaapi", "Graphics chip (VAAPI)"))]
        self._encoders = encoders
        try:
            self._system = self._read_system()
        except Exception:
            log.exception("Could not read what computer this is.")
        self._ready.set()

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    @property
    def encoders(self) -> list[Encoder]:
        return list(self._encoders) if self.ready else []

    @property
    def system(self) -> dict | None:
        """What computer this is, or None while still checking."""
        return dict(self._system) if self.ready else None

    def wait(self, timeout: float | None = None) -> bool:
        return self._ready.wait(timeout)


class ScanManager:
    """One library scan at a time, run in a background thread."""

    def __init__(self, db: Database, exclude: list[Path] | None = None):
        self._db = db
        self._exclude = list(exclude or [])
        self._lock = threading.Lock()
        self._turn = threading.Lock()  # one scan of either kind reads at a time
        self._go = threading.Event()  # cleared while paused
        self._go.set()
        self._stop = False
        self._progress = {"running": False, "paused": False, "cancelled": False, "current": "",
                          "files": 0, "errors": 0, "started": None, "finished": None}

    def progress(self) -> dict:
        with self._lock:
            return dict(self._progress)

    def start(self, roots: list[Path]) -> bool:
        """Begin scanning roots. Returns False when a scan is already running."""
        with self._lock:
            if self._progress["running"]:
                return False
            self._stop = False
            self._go.set()
            self._progress = {"running": True, "paused": False, "cancelled": False,
                              "current": "", "files": 0, "errors": 0,
                              "started": time.time(), "finished": None}
        threading.Thread(target=self._run, args=(list(roots),), name="forge-scan",
                         daemon=True).start()
        return True

    def quiet(self, roots: list[Path]) -> bool:
        """The automatic check: runs here and now without showing as a scan. False when
        a scan is already running."""
        if self.progress()["running"] or not self._turn.acquire(blocking=False):
            return False
        try:
            for root in roots:
                try:
                    scanner.scan(root, self._db, exclude=self._exclude, unattended=True)
                except Exception:
                    log.exception("the automatic check of %s failed", root)
            return True
        finally:
            self._turn.release()

    def pause(self) -> bool:
        """Hold the scan after the video being read. False when no scan is running."""
        with self._lock:
            if not self._progress["running"] or self._stop:
                return False
            self._go.clear()
            self._progress["paused"] = True
            return True

    def resume(self) -> bool:
        with self._lock:
            if not self._progress["running"]:
                return False
            self._progress["paused"] = False
            self._go.set()
            return True

    def cancel(self) -> bool:
        with self._lock:
            if not self._progress["running"]:
                return False
            self._stop = True
            self._progress["paused"] = False
            self._go.set()
            return True

    def _keep_going(self) -> bool:
        self._go.wait()
        return not self._stop

    def _run(self, roots: list[Path]) -> None:
        files = errors = seen = 0

        def on_progress(path: str) -> None:
            nonlocal seen
            seen += 1
            with self._lock:
                self._progress["current"] = Path(path).as_posix()
                self._progress["files"] = files + seen

        self._turn.acquire()  # an automatic check may be finishing
        try:
            for root in roots:
                seen = 0
                if not self._keep_going():
                    break
                try:
                    result = scanner.scan(root, self._db, on_progress, self._exclude,
                                          keep_going=self._keep_going)
                    files += result.files
                    errors += result.errors
                except Exception:
                    errors += 1
                with self._lock:
                    self._progress["files"] = files
                    self._progress["errors"] = errors
        finally:
            self._turn.release()
            with self._lock:
                self._progress.update(running=False, paused=False, cancelled=self._stop,
                                      current="", files=files, errors=errors,
                                      finished=time.time())
