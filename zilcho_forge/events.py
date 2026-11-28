"""Watching for the things people asked to be told about, and putting messages in line.

What has already been told is kept in the app database, so a restart neither repeats a
message nor loses one that was still being gathered.
"""
import json
import logging
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import rules
from .config import Settings
from .db import Database
from .review import review_status

log = logging.getLogger(__name__)

POLL_S = 30
GATHER_S = 1800        # while the queue is still working, report this often
CONNECTION_S = 300     # how often connections are asked
DOWN_S = 900           # how long one must fail before anyone is told
NAMES = 10
_META = "notify_state"


class EventWatch:
    def __init__(self, db: Database, settings: Settings, notifier,
                 checks: Callable[[], dict[str, Callable[[], object]]], clock=time.time,
                 free_bytes=lambda p: shutil.disk_usage(p).free):
        self._db = db
        self._settings = settings
        self._notifier = notifier
        self._checks = checks  # the connections that are set up; each raises when unreachable
        self._clock = clock
        self._free = free_bytes
        self._stop = threading.Event()

    def _load(self) -> dict | None:
        try:
            data = json.loads(self._db.get_meta(_META) or "null")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _save(self, state: dict) -> None:
        self._db.set_meta(_META, json.dumps(state))

    def tick(self) -> None:
        state = self._load()
        if state is None:  # the first look ever: what already happened is not news
            self._save({"marker": [self._clock(), 0], "ready": [0, []], "failed": [0, []],
                        "since": None, "ran": False, "space": False, "down": {},
                        "checked": 0})
            return
        for part in (self._jobs, self._space, self._connections):
            try:
                part(state)
            except Exception:
                log.exception("could not check for notifications")
        self._save(state)

    # ---- the queue ---------------------------------------------------------
    def _jobs(self, state: dict) -> None:
        marker = tuple(state["marker"])
        new = sorted((j for j in self._db.jobs_finished_since(marker[0])
                      if (j.finished_at, j.id) > marker), key=lambda j: (j.finished_at, j.id))
        if new:
            waiting = {i.job_id for i in self._db.review_items("waiting")}
            for job in new:
                if job.status == "done" and job.id in waiting:
                    self._gather(state, "ready", job.path)
                elif job.status == "failed":
                    self._gather(state, "failed", job.path)
                if job.status in ("done", "failed"):
                    state["ran"] = True
            state["marker"] = [new[-1].finished_at, new[-1].id]
        idle = not (self._db.count_jobs("queued") or self._db.count_jobs("running"))
        waited = state["since"] is not None and self._clock() - state["since"] >= GATHER_S
        if idle or waited:
            self._report(state)
        if idle and state["ran"]:
            self._notifier.publish("finished", "Zilcho Forge: queue finished",
                                   "The conversion queue has finished.")
            state["ran"] = False

    def _gather(self, state: dict, kind: str, path: str) -> None:
        count, names = state[kind]
        if len(names) < NAMES:
            names = [*names, Path(path).name]
        state[kind] = [count + 1, names]
        if state["since"] is None:
            state["since"] = self._clock()

    def _report(self, state: dict) -> None:
        for kind, title, one, many in (
                ("ready", "files ready to check", "file is ready for you to check",
                 "files are ready for you to check"),
                ("failed", "conversions failed", "conversion failed", "conversions failed")):
            count, names = state[kind]
            if not count:
                continue
            lines = [f"{count} {one if count == 1 else many}:", *names]
            if count > len(names):
                lines.append(f"and {count - len(names)} more")
            self._notifier.publish(kind, f"Zilcho Forge: {title}", "\n".join(lines))
            state[kind] = [0, []]
        state["since"] = None

    # ---- space -------------------------------------------------------------
    def _space(self, state: dict) -> None:
        if review_status(self._settings, self._db, use_cache=True)[0] != "ready":
            return
        keep = rules.load(self._db)["min_free_gb"]
        low = self._free(self._settings.review_dir) < keep * 1e9
        if low and not state["space"]:
            self._notifier.publish(
                "space", "Zilcho Forge: drive low on space",
                f"The waiting folder's drive has less than {keep:g} GB free.")
        state["space"] = low

    # ---- connections -------------------------------------------------------
    def _connections(self, state: dict) -> None:
        now = self._clock()
        if now - state["checked"] < CONNECTION_S:
            return
        state["checked"] = now
        down = {}
        for name, check in self._checks().items():
            try:
                check()
                continue
            except Exception:  # the wording may carry an address; only the name is used
                pass
            since, told = state["down"].get(name, [now, False])
            if not told and now - since >= DOWN_S:
                self._notifier.publish(
                    "connection", f"Zilcho Forge: {name} is not answering",
                    f"Forge has not been able to reach {name} for {DOWN_S // 60} minutes.")
                told = True
            down[name] = [since, told]
        state["down"] = down

    # ---- running -----------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        threading.Thread(target=self._loop, daemon=True, name="forge-events").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("could not check for notifications")
            if self._stop.wait(POLL_S):
                return
