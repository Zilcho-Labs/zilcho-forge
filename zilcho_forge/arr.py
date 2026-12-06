"""Sonarr and Radarr (v3 API): stop them replacing a converted file, and tell them it changed.

API keys are secrets: they are kept in the app database, sent only to the address they were
saved with, never followed through a redirect, and never returned to the page or logged.

Each conversion has one "link" row saying what should be true in Sonarr or Radarr. `_sync`
works towards that and can safely run again, so anything unreachable is simply retried.
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .db import Database

log = logging.getLogger("zilcho_forge")

APPS = {"sonarr": "Sonarr", "radarr": "Radarr"}
TIMEOUT_S = 15
RETRY_S = 60
VERIFY_WAIT_S = 15  # how long to wait, at most, for the rescan to finish before looking
POLL_S = 1
VERIFY_TRIES = 3  # looks at the app (a minute apart) before reporting that it did not take
_META = "connections"


class ArrError(Exception):
    """A plain-words reason a call did not work."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect would carry the API key somewhere else


# no environment proxies: these are apps on the user's own network
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def clean_url(url: str) -> str:
    """The address without a trailing slash; ValueError when it is not a plain web address."""
    url = (url or "").strip()
    if "://" not in url:
        url = "http://" + url  # "192.168.1.10:8989" is how people write it
    url = url.rstrip("/")
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
            or parts.password or parts.query or parts.fragment
            or any(c.isspace() for c in url)):
        raise ValueError("Enter the address like 192.168.1.10:8989")
    parts.port  # raises ValueError for a port that is not a number
    return url


class ArrClient:
    def __init__(self, app: str, url: str, key: str):
        self.app, self.name = app, APPS[app]
        self._url, self._key = url, key

    def _call(self, method: str, path: str, body=None, **query):
        url = f"{self._url}/api/v3/{path}" + (f"?{urlencode(query)}" if query else "")
        try:
            request = urllib.request.Request(
                url, method=method, headers={"X-Api-Key": self._key,
                                             "Content-Type": "application/json"},
                data=None if body is None else json.dumps(body).encode())
            with _OPENER.open(request, timeout=TIMEOUT_S) as response:
                raw = response.read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ArrError(f"{self.name} did not accept the API key.") from None
            raise ArrError(f"{self.name} answered with error {e.code}.") from None
        except ValueError:
            raise ArrError(f"The address did not answer like {self.name}.") from None
        except Exception:  # never pass the original on: it may carry request details
            raise ArrError(f"{self.name} could not be reached.") from None

    def test(self) -> str:
        status = self._call("GET", "system/status")
        found = status.get("appName") if isinstance(status, dict) else None
        if found != self.name:
            raise ArrError(f"That address is {found or 'something else'}, not {self.name}.")
        return f"Connected to {self.name} {status.get('version', '')}".strip() + "."

    def find(self, path) -> dict | None:
        """The movie or episodes whose file this is. The apps may see the library under a
        different top folder, so the trailing folders and file name are compared; anything
        but exactly one match is None."""
        try:
            return self._movie(path) if self.app == "radarr" else self._episodes(path)
        except (KeyError, TypeError, AttributeError):
            raise ArrError(f"{self.name} sent an answer Forge could not read.") from None

    def _movie(self, path) -> dict | None:
        ours = "/" + Path(path).as_posix().lstrip("/")
        hits = []
        for movie in self._call("GET", "movie") or []:
            file = movie.get("movieFile") or {}
            folder = str(movie.get("path") or "").replace("\\", "/").rstrip("/").split("/")[-1]
            relative = str(file.get("relativePath") or "").replace("\\", "/")
            if folder and relative and ours.endswith(f"/{folder}/{relative}"):
                hits.append(movie)
        if len(hits) != 1:
            return None
        movie = hits[0]
        return {"id": movie["id"], "monitored": [movie["id"]] if movie.get("monitored") else []}

    def _episodes(self, path) -> dict | None:
        ours = "/" + Path(path).as_posix().lstrip("/")
        folders = set(ours.split("/")[:-1])
        hits = []
        for series in self._call("GET", "series") or []:
            folder = str(series.get("path") or "").replace("\\", "/").rstrip("/").split("/")[-1]
            if not folder or folder not in folders:
                continue
            for file in self._call("GET", "episodefile", seriesId=series["id"]) or []:
                relative = str(file.get("relativePath") or "").replace("\\", "/")
                if relative and ours.endswith(f"/{folder}/{relative}"):
                    hits.append((series["id"], file["id"]))
        if len(hits) != 1:
            return None
        series_id, file_id = hits[0]
        episodes = [e for e in self._call("GET", "episode", seriesId=series_id) or []
                    if e.get("episodeFileId") == file_id]
        if not episodes:
            return None
        return {"id": series_id, "episodes": [e["id"] for e in episodes],
                "monitored": [e["id"] for e in episodes if e.get("monitored")]}

    def current(self, item: dict) -> list[int]:
        """Which of the item's movie or episodes are monitored right now."""
        try:
            if self.app == "radarr":
                movie = self._call("GET", f"movie/{int(item['id'])}")
                return [item["id"]] if movie.get("monitored") else []
            wanted = set(item["episodes"])
            return [e["id"] for e in self._call("GET", "episode", seriesId=item["id"]) or []
                    if e["id"] in wanted and e.get("monitored")]
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ArrError(f"{self.name} sent an answer Forge could not read.") from None

    def details(self, item: dict) -> dict:
        """Title and IDs of the movie, or of the episode(s) in one file."""
        try:
            if self.app == "radarr":
                m = self._call("GET", f"movie/{int(item['id'])}")
                return {"title": m.get("title"), "year": m.get("year"),
                        "imdb": m.get("imdbId"), "tmdb": m.get("tmdbId")}
            show = self._call("GET", f"series/{int(item['id'])}")
            wanted = set(item["episodes"])
            found = sorted((e for e in self._call("GET", "episode", seriesId=item["id"]) or []
                            if e["id"] in wanted),
                           key=lambda e: (e.get("seasonNumber"), e.get("episodeNumber")))
            if not found:
                return {}
            return {"title": " / ".join(str(e.get("title") or "") for e in found).strip(" /"),
                    "show": show.get("title"), "year": show.get("year"),
                    "imdb": show.get("imdbId"), "tvdb": show.get("tvdbId"),
                    "season": found[0].get("seasonNumber"),
                    "episode": found[0].get("episodeNumber")}
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ArrError(f"{self.name} sent an answer Forge could not read.") from None

    def set_monitored(self, ids: list[int], value: bool) -> None:
        if not ids:
            return
        if self.app == "radarr":
            self._call("PUT", "movie/editor", {"movieIds": ids, "monitored": value})
        else:
            self._call("PUT", "episode/monitor", {"episodeIds": ids, "monitored": value})

    def rescan(self, item_id: int):
        """Ask for a rescan; returns the command's id (None if the app did not give one)."""
        body = ({"name": "RescanMovie", "movieId": item_id} if self.app == "radarr"
                else {"name": "RescanSeries", "seriesId": item_id})
        sent = self._call("POST", "command", body)
        return sent.get("id") if isinstance(sent, dict) else None

    def command_state(self, command_id) -> str:
        """"done", "failed" or "running" for a command asked for earlier."""
        try:
            status = str(self._call("GET", f"command/{int(command_id)}").get("status", ""))
        except (AttributeError, TypeError, ValueError):
            raise ArrError(f"{self.name} sent an answer Forge could not read.") from None
        if status == "completed":
            return "done"
        return "failed" if status in ("failed", "aborted", "cancelled", "orphaned") else "running"

    def holds(self, item: dict, path) -> str | None:
        """None when the app lists the file at `path` for this movie or these episodes.
        Otherwise what it lists instead (a file name, or "no file")."""
        ours = "/" + Path(path).as_posix().lstrip("/")

        def folder_of(thing) -> str:
            return str(thing.get("path") or "").replace("\\", "/").rstrip("/").split("/")[-1]

        def matches(folder: str, relative: str) -> bool:
            return bool(folder and relative and ours.endswith(f"/{folder}/{relative}"))

        try:
            if self.app == "radarr":
                movie = self._call("GET", f"movie/{int(item['id'])}")
                relative = str((movie.get("movieFile") or {}).get("relativePath") or "")
                relative = relative.replace("\\", "/")
                return None if matches(folder_of(movie), relative) else (
                    relative.rsplit("/", 1)[-1] or "no file")
            folder = folder_of(self._call("GET", f"series/{int(item['id'])}"))
            names = {f["id"]: str(f.get("relativePath") or "").replace("\\", "/")
                     for f in self._call("GET", "episodefile", seriesId=item["id"]) or []}
            wanted = set(item["episodes"])
            listed = []
            for episode in self._call("GET", "episode", seriesId=item["id"]) or []:
                if episode["id"] in wanted:
                    relative = names.get(episode.get("episodeFileId"), "")
                    if not matches(folder, relative):
                        listed.append(relative.rsplit("/", 1)[-1] or "no file")
            return ", ".join(dict.fromkeys(listed)) if listed else None
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ArrError(f"{self.name} sent an answer Forge could not read.") from None


class ArrService:
    """What the queue and the waiting list call. Nothing here ever raises to them."""

    def __init__(self, db: Database):
        self._db = db
        self._lock = threading.RLock()
        self._stop = threading.Event()

    # ---- connections ---------------------------------------------------
    def _saved(self) -> dict:
        try:
            data = json.loads(self._db.get_meta(_META) or "{}")
            return {a: data[a] for a in APPS if a in data}
        except (ValueError, TypeError):
            return {}

    def connections(self) -> dict:
        saved = self._saved()
        return {a: {"url": saved.get(a, {}).get("url", ""), "has_key": a in saved} for a in APPS}

    def _resolve(self, app: str, url: str, key: str | None) -> tuple[str, str]:
        url = clean_url(url)
        key = (key or "").strip()
        if not key:
            old = self._saved().get(app)
            if not old or old["url"] != url:
                raise ValueError(f"Enter the {APPS[app]} API key for this address.")
            key = old["key"]
        if not key.isascii() or not key.isprintable() or len(key) > 200:
            raise ValueError("That API key is not valid.")
        return url, key

    def save(self, app: str, url: str, key: str | None) -> None:
        """An empty address removes the connection."""
        with self._lock:
            saved = self._saved()
            if not (url or "").strip():
                saved.pop(app, None)
            else:
                url, key = self._resolve(app, url, key)
                saved[app] = {"url": url, "key": key}
            self._db.set_meta(_META, json.dumps(saved))

    def test(self, app: str, url: str, key: str | None) -> str:
        url, key = self._resolve(app, url, key)
        return ArrClient(app, url, key).test()

    def checks(self) -> dict:
        """One test per connection that is set up, by its name."""
        return {APPS[a]: c.test for a, c in self._clients().items()}

    def _clients(self) -> dict[str, ArrClient]:
        return {a: ArrClient(a, c["url"], c["key"]) for a, c in self._saved().items()}

    # ---- what the app calls --------------------------------------------
    def protect(self, job_id: int, path, unmonitor: bool) -> list[str]:
        """Before converting: find the file and, if asked, stop monitoring it."""
        with self._lock:
            if not self._saved():
                return []
            old = self._db.arr_link(job_id) or {}
            link = {"job_id": job_id, "old_path": str(path), "new_path": "",
                    "unmonitor": bool(unmonitor), "goal": "protect", "app": "", "item": None,
                    "changed": [], "rescanned": False, "pending": True}
            if old.get("applied"):  # an earlier run still has monitoring switched off
                link.update({k: old[k] for k in ("app", "item", "changed", "applied")})
            return self._sync(link)

    def finished(self, job_id: int, new_path) -> list[str]:
        return self._goal(job_id, "finished", new_path=str(new_path), rescanned=False)

    def failed(self, job_id: int) -> list[str]:
        return self._goal(job_id, "failed")

    def restored(self, job_id: int | None) -> list[str]:
        return self._goal(job_id, "restore", rescanned=False)

    def check(self, job_id: int) -> list[str]:
        """For an unsuccessful job being cleared away: make sure monitoring is back as it
        was. Does nothing for a job whose file was converted."""
        with self._lock:
            link = self._db.arr_link(job_id)
            if link is None or link.get("goal") not in ("protect", "failed"):
                return []
            return self._goal(job_id, "failed")

    def _goal(self, job_id, goal: str, **changes) -> list[str]:
        with self._lock:
            link = self._db.arr_link(job_id) if job_id is not None else None
            if link is None:
                return []
            link.update(goal=goal, pending=True, **changes)
            return self._sync(link)

    def retry(self) -> None:
        for waiting in self._db.pending_arr_links():
            with self._lock:  # one at a time, so a slow app never holds up a conversion long
                link = self._db.arr_link(waiting["job_id"])
                if link and link.get("pending"):
                    for note in self._sync(link):
                        if "try again" not in note:  # a verdict on the finished job
                            self._note_job(link["job_id"], note)

    def _note_job(self, job_id: int, note: str) -> None:
        try:
            job = self._db.job(job_id)
            if job is not None and note not in job.warnings:
                self._db.update_job(job_id, warnings=[*job.warnings, note])
        except Exception:
            log.exception("could not add a note to job %s", job_id)

    def status(self) -> dict:
        return {"pending": len(self._db.pending_arr_links())}

    def _sync(self, link: dict) -> list[str]:
        try:
            return self._work(link)
        except ArrError as e:
            self._db.save_arr_link(link)
            return [f"{e} Forge will try again automatically."]
        except Exception:
            log.exception("could not update Sonarr or Radarr for job %s", link.get("job_id"))
            self._db.save_arr_link(link)
            return ["Sonarr or Radarr could not be updated. Forge will try again automatically."]

    def _work(self, link: dict) -> list[str]:
        clients = self._clients()
        goal = link["goal"]
        if not link["app"] and goal in ("protect", "finished"):
            error = None
            for app, client in clients.items():
                try:
                    for path in (link["old_path"], link["new_path"]):
                        found = client.find(path) if path else None
                        if found:
                            link.update(app=app, item=found)
                            break
                except ArrError as e:
                    error = e
                if link["app"]:
                    break
            if not link["app"]:
                if error:
                    raise error
                link["pending"] = False
                self._db.save_arr_link(link)
                if not clients:
                    return []
                return ["This file was not found in Sonarr or Radarr, so their settings were "
                        "not changed."]
        client = clients.get(link["app"])
        if client is None:  # nothing found earlier, or the connection was removed
            link["pending"] = False
            self._db.save_arr_link(link)
            return []
        item = link["item"]
        if goal in ("protect", "finished"):
            self._take_over(link)
            if link["unmonitor"]:
                # `changed` is what was monitored before Forge touched it. It is remembered
                # first, so it can be undone even if the answer gets lost, and it is kept
                # for as long as the job is known.
                if not link["changed"] and item["monitored"]:
                    link["changed"] = item["monitored"]
                    self._db.save_arr_link(link)
                    link["applied"] = False
                if link["changed"] and not link.get("applied"):
                    client.set_monitored(link["changed"], False)
                    link["applied"] = True
                if goal == "finished":  # something may have switched it on meanwhile
                    client.set_monitored(client.current(item), False)
        elif link["changed"]:
            # only ever switches on what was on before; what was off is left alone
            on = set(client.current(item))
            client.set_monitored([i for i in link["changed"] if i not in on], True)
            link["applied"] = False
        notes: list[str] = []
        if goal in ("finished", "restore"):
            if not link["rescanned"]:
                link["rescan_id"] = client.rescan(item["id"])
                link["rescanned"] = True
                link["verify"] = {"tries": 0}
                self._db.save_arr_link(link)  # the rescan is asked for only once
            if link.get("verify") is not None:
                notes = self._verify(client, link)
                if link.get("verify") is not None:  # not settled yet: look again later
                    link["pending"] = True
                    self._db.save_arr_link(link)
                    return []
        link["pending"] = False
        self._db.save_arr_link(link)
        return notes

    def _verify(self, client: ArrClient, link: dict) -> list[str]:
        """After the rescan: does the app now list the file Forge put there? Apps scan in
        the background and can be slow, so a "not yet" gets a few more looks, a minute apart,
        before anyone is told. Clears link["verify"] once it is settled."""
        check = link["verify"]
        name = APPS[link["app"]]
        path = link["new_path"] if link["goal"] == "finished" else link["old_path"]
        state = "done"
        if link.get("rescan_id") is not None:
            deadline = time.monotonic() + (VERIFY_WAIT_S if check["tries"] == 0 else 0)
            while (state := client.command_state(link["rescan_id"])) == "running" \
                    and time.monotonic() < deadline:
                time.sleep(POLL_S)
        listed = client.holds(link["item"], path) if state == "done" else "no file"
        if state == "done" and listed is None:
            link["verify"] = None
            return []
        check["tries"] += 1
        if check["tries"] < VERIFY_TRIES:
            return []
        link["verify"] = None
        file = Path(path).name
        if state == "done":
            return [f"{name} still lists {listed}, not {file}. Open it in {name} and check that "
                    "the right file is linked."]
        return [f"Forge could not confirm that {name} picked up {file}"
                f"{' (its rescan failed)' if state == 'failed' else ''}. "
                f"Open it in {name} and check that the right file is linked."]

    def _take_over(self, link: dict) -> None:
        """A newer job for the same movie or episode replaces older unfinished ones, so an
        old failure cannot later switch monitoring back on over it. If an older one still
        had monitoring off, this job inherits what to restore."""
        item = link["item"]
        for other in self._db.arr_links():
            if (other["job_id"] == link["job_id"] or other.get("app") != link["app"]
                    or other.get("goal") not in ("protect", "failed")
                    or not other.get("item") or other["item"].get("id") != item.get("id")):
                continue
            if "episodes" in item and not set(item["episodes"]) & set(
                    other["item"].get("episodes", [])):
                continue
            if other.get("applied") and other.get("changed"):
                link["changed"] = sorted({*link["changed"], *item["monitored"],
                                          *other["changed"]})
                link["applied"] = False
                self._db.save_arr_link(link)
            other.update(goal="superseded", pending=False, applied=False)
            self._db.save_arr_link(other)

    # ---- details and renames -------------------------------------------
    def details(self, job_id: int, path) -> tuple[dict | None, list[str]]:
        """What the apps know about the file being converted: (details or None, warnings)."""
        with self._lock:
            clients = self._clients()
            if not clients:
                return None, []
            link = self._db.arr_link(job_id) or {}
        try:
            app, item = link.get("app"), link.get("item")
            if app not in clients:
                app, item = self._find(clients, path)
            return (clients[app].details(item) or None) if app else None, []
        except ArrError as e:
            return None, [f"Video details were not added. {e}"]
        except Exception:
            log.exception("could not get the details of %s", path)
            return None, ["Video details were not added."]

    @staticmethod
    def _find(clients: dict, path) -> tuple[str, dict | None]:
        error = None
        for app, client in clients.items():
            try:
                item = client.find(path)
            except ArrError as e:
                error = e
                continue
            if item:
                return app, item
        if error:
            raise error
        return "", None

    def locate(self, path) -> tuple[str, dict | None, str]:
        """(app, item, warning) for a file about to be renamed."""
        try:
            app, item = self._find(self._clients(), path)
            return app, item, ""
        except ArrError as e:
            return "", None, str(e)

    def rescan_item(self, app: str, item: dict) -> str:
        """Ask for a rescan; returns a warning or ""."""
        client = self._clients().get(app)
        if client is None or item is None:
            return ""
        try:
            client.rescan(item["id"])
        except ArrError as e:
            return str(e)
        return ""

    # ---- background retries --------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._loop, name="forge-arr", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(RETRY_S):
            try:
                self.retry()
            except Exception:
                log.exception("retrying Sonarr and Radarr updates failed")
