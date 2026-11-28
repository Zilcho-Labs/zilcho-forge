"""Get missing subtitles from Zilcho Subs.

Two ways, chosen per conversion: "first" asks before converting and the new subtitle files are
then packed into the video; "now" converts at once and asks afterwards, leaving a file beside
the video. A problem never fails a conversion: Forge carries on and says so.

The key is kept in the app database and never returned or logged.
"""
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .arr import _OPENER, clean_url
from .db import Database, JobRow
from .langs import _TWO, norm_lang
from .probe import ProbeError, probe
from .rename import _move_exclusive
from .tracks import find_sidecars

log = logging.getLogger(__name__)

_META = "zilcho_subs"
TIMEOUT_S = 15
CHECK_S = 20
GIVE_UP_S = 24 * 3600
TRIES = 5          # failed calls in a row before Forge carries on without them
AHEAD = 3          # waiting jobs whose subtitles are asked for at one time
DEFAULT_LANGUAGES = ("eng",)
MISSING = "The new subtitles are missing:"
_SHORT = {three: two for two, three in _TWO.items()}


class SubsError(Exception):
    """A plain-words problem with Zilcho Subs."""


def _call(url: str, key: str, method: str, path: str, body=None):
    try:
        request = urllib.request.Request(
            url + path, method=method,
            headers={"X-Api-Key": key, "Content-Type": "application/json"},
            data=None if body is None else json.dumps(body).encode())
        with _OPENER.open(request, timeout=TIMEOUT_S) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise SubsError("Zilcho Subs did not accept the API key.") from None
        if e.code == 404:
            raise SubsError("Zilcho Subs could not find this video in its collections.") from None
        raise SubsError(f"Zilcho Subs answered with error {e.code}.") from None
    except ValueError:
        raise SubsError("The address did not answer like Zilcho Subs.") from None
    except Exception:  # never pass the original on: it may carry request details
        raise SubsError("Zilcho Subs could not be reached.") from None


class SubsService:
    def __init__(self, db: Database, paused=lambda: False, clock=time.time):
        self._db = db
        self._paused = paused
        self._clock = clock
        self._lock = threading.RLock()
        self._stop = threading.Event()

    # ---- connection ------------------------------------------------------
    def _saved(self) -> dict:
        try:
            data = json.loads(self._db.get_meta(_META) or "{}")
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def languages(self) -> list[str]:
        return self._saved().get("languages") or list(DEFAULT_LANGUAGES)

    def configured(self) -> bool:
        saved = self._saved()
        return bool(saved.get("url") and saved.get("key"))

    def connection(self) -> dict:
        saved = self._saved()
        return {"url": saved.get("url", ""), "has_key": bool(saved.get("key")),
                "languages": self.languages()}

    def _resolve(self, url: str, key: str | None) -> tuple[str, str]:
        url = clean_url(url)
        key = (key or "").strip()
        if not key:
            old = self._saved()
            if not old.get("key") or old.get("url") != url:
                raise ValueError("Enter the Zilcho Subs API key for this address.")
            key = old["key"]
        if not key.isascii() or not key.isprintable() or len(key) > 200:
            raise ValueError("That API key is not valid.")
        return url, key

    def save(self, url: str, key: str | None, languages: list[str]) -> None:
        """An empty address removes the connection (the languages stay)."""
        codes = list(dict.fromkeys(norm_lang(c) for c in languages))
        if not codes or len(codes) > 8 or "und" in codes or any(c not in _SHORT for c in codes):
            raise ValueError("Choose between 1 and 8 subtitle languages, for example English.")
        with self._lock:
            data = {"languages": codes}
            if (url or "").strip():
                data["url"], data["key"] = self._resolve(url, key)
            self._db.set_meta(_META, json.dumps(data))

    def test(self, url: str, key: str | None) -> str:
        url, key = self._resolve(url, key)
        answer = _call(url, key, "GET", "/api/external/status")
        if not isinstance(answer, dict) or answer.get("app") != "Zilcho Subs":
            raise SubsError("That address is not Zilcho Subs.")
        return f"Connected to Zilcho Subs {answer.get('version', '')}".strip() + "."

    def checks(self) -> dict:
        """The connection test, when Zilcho Subs is set up."""
        if not self.configured():
            return {}
        return {"Zilcho Subs": lambda: self.test(self._saved()["url"], None)}

    # ---- one job ----------------------------------------------------------
    def missing(self, video: Path) -> list[str]:
        """Wanted languages found neither inside the video nor beside it. A track or file with
        no stated language counts as having them."""
        wanted = self.languages()
        row = self._db.get(video)
        tracks = row.tracks if row and row.tracks is not None else probe(video).tracks
        have = {t.language for t in tracks if t.kind == "subtitle"}
        have |= {s.language for s in find_sidecars(video)}
        if "und" in have:
            return []
        return [c for c in wanted if c not in have]

    def _ask(self, video: str, languages: list[str]) -> str:
        saved = self._saved()
        answer = _call(saved["url"], saved["key"], "POST", "/api/external/subtitles",
                       {"path": video, "languages": [_SHORT.get(c, c) for c in languages]})
        try:
            return str(answer["id"])
        except (KeyError, TypeError):
            raise SubsError("Zilcho Subs sent an answer Forge could not read.") from None

    def _state(self, subs_id: str) -> dict:
        saved = self._saved()
        answer = _call(saved["url"], saved["key"], "GET",
                       f"/api/external/jobs/{urllib.request.quote(subs_id, safe='')}")
        if not isinstance(answer, dict) or "status" not in answer:
            raise SubsError("Zilcho Subs sent an answer Forge could not read.")
        return answer

    def _end(self, job: JobRow, state: str, note: str = "") -> None:
        fields = {"subs_state": state}
        if note:
            fields["subs_note"] = f"{MISSING} {note}"
            if job.status == "done":
                fields["warnings"] = [*job.warnings, fields["subs_note"]]
        self._db.update_job(job.id, **fields)

    def _advance(self, job: JobRow) -> None:
        """Move one request on: send it, or see how it is doing."""
        video = job.subs_path or job.path
        try:
            if not self.configured():
                return self._end(job, "failed", "Zilcho Subs is not set up.")
            if not job.subs_id:
                wanted = self.missing(Path(video))
                if not wanted:
                    return self._end(job, "done")
                subs_id = self._ask(video, wanted)
                self._db.update_job(job.id, subs_id=subs_id, subs_state="waiting", subs_tries=0,
                                    subs_since=job.subs_since or self._clock())
                return
            state = self._state(job.subs_id)
            if state["status"] in ("completed", "skipped"):
                return self._end(job, "done")
            if state["status"] in ("failed", "cancelled"):
                return self._end(job, "failed",
                                 str(state.get("error") or "Zilcho Subs did not finish.")[:300])
            if self._clock() - (job.subs_since or self._clock()) > GIVE_UP_S:
                return self._end(job, "failed", "Zilcho Subs took more than 24 hours.")
            if job.subs_tries:
                self._db.update_job(job.id, subs_tries=0)
        except (SubsError, ProbeError, OSError) as e:
            tries = job.subs_tries + 1
            if tries >= TRIES:
                return self._end(job, "failed", str(e))
            self._db.update_job(job.id, subs_tries=tries, subs_state="waiting",
                                subs_since=job.subs_since or self._clock())

    def step(self) -> None:
        """One round: the next few jobs waiting for subtitles, and requests made after a
        conversion."""
        with self._lock:
            waiting = []
            if not self._paused():
                waiting = [j for j in self._db.jobs("queued") if j.options.subs == "first"
                           and j.subs_state in ("", "waiting")][:AHEAD]
            after = [j for j in self._db.subs_after_jobs()]
            for job in [*waiting, *after]:
                try:
                    self._advance(job)
                except Exception:
                    log.exception("could not get subtitles for job %s", job.id)
                    self._end(job, "failed", "Something went wrong.")

    def after(self, job_id: int, video: Path) -> None:
        """A "convert now" job finished: ask for its subtitles on the next round."""
        self._db.update_job(job_id, subs_state="waiting", subs_path=Path(video).as_posix(),
                            subs_id="", subs_tries=0, subs_since=self._clock())

    def restored(self, job_id: int | None, original: Path) -> list[str]:
        """The original is back: give subtitles made for the new video the original's name."""
        job = self._db.job(job_id) if job_id is not None else None
        if job is None or job.options.subs != "now" or not job.subs_path:
            return []
        if job.subs_state == "waiting":
            self._db.update_job(job.id, subs_state="failed")
        made = Path(job.subs_path)
        original = Path(original)
        if made.stem == original.stem or not made.parent.is_dir():
            return []
        notes = []
        for name in sorted(os.listdir(made.parent)):
            tail = name[len(made.stem):]
            if not (name.startswith(made.stem + ".") and ".AI." in tail
                    and name.lower().endswith(".srt")):
                continue
            old = made.parent / name
            if old.is_symlink() or not old.is_file():
                continue
            try:
                _move_exclusive(old, original.parent / (original.stem + tail))
            except OSError:
                notes.append(f"The subtitle file {name} kept its name.")
        return notes

    # ---- background --------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._loop, name="forge-subs", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(CHECK_S):
            try:
                self.step()
            except Exception:
                log.exception("asking Zilcho Subs failed")
