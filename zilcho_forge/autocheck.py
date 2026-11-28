"""Looks for new and removed videos every so often, so nobody has to press Scan Library."""
import logging
import threading
from collections.abc import Callable
from pathlib import Path

from . import prefs
from .db import Database

log = logging.getLogger(__name__)

FIRST_S = 60
EVERY_S = 15 * 60


class AutoCheck:
    def __init__(self, db: Database, scans, roots: Callable[[], list[Path]]):
        self._db = db
        self._scans = scans
        self._roots = roots
        self._stop = threading.Event()

    def run(self) -> bool:
        """One check, if it is switched on and no scan is running."""
        return prefs.load(self._db).auto_scan and self._scans.quiet(self._roots())

    def start(self) -> None:
        threading.Thread(target=self._loop, name="forge-autocheck", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        wait = FIRST_S
        while not self._stop.wait(wait):
            wait = EVERY_S
            try:
                self.run()
            except Exception:
                log.exception("the automatic check failed")
