"""Ask Jellyfin, Emby and Plex what is being played, so Forge can hold back new conversions
and never replace a file someone is watching. Keys are kept in the app database and never
returned or logged."""
import json
import logging
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from typing import NamedTuple

from .arr import _OPENER, clean_url
from .db import Database

log = logging.getLogger(__name__)

SERVERS = {"jellyfin": "Jellyfin", "emby": "Emby", "plex": "Plex"}
TIMEOUT_S = 8
FRESH_S = 20  # an answer is reused this long
_META = "media_servers"
_ITEM_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class ServerError(Exception):
    """A plain-words problem; never carries the address's query or the key."""


def _get(kind: str, url: str, key: str, path: str):
    name = SERVERS[kind]
    headers = {"Accept": "application/json"}
    if kind == "jellyfin":
        headers["Authorization"] = f'MediaBrowser Token="{key}"'
    elif kind == "emby":
        headers["X-Emby-Token"] = key
    else:
        headers["X-Plex-Token"] = key
    try:
        request = urllib.request.Request(url + path, headers=headers)
        with _OPENER.open(request, timeout=TIMEOUT_S) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ServerError(f"{name} did not accept the key.") from None
        raise ServerError(f"{name} answered with error {e.code}.") from None
    except ValueError:
        raise ServerError(f"The address did not answer like {name}.") from None
    except Exception:  # never pass the original on: it may carry request details
        raise ServerError(f"{name} could not be reached.") from None


class Play(NamedTuple):
    """One thing being played. No files means the server did not say which it is."""
    files: list[str]
    folders: list[str]  # whole folders to leave alone, each given as a file inside it
    title: str
    paused: bool


def now_playing(kind: str, url: str, key: str) -> list[Play]:
    """Everything being played, paused playback included. Who is playing is not read."""
    if kind == "plex":
        data = _get(kind, url, key, "/status/sessions")
        try:
            box = data["MediaContainer"]
            count = int(box["size"])
            found = [Play([str(part["file"]) for media in item.get("Media", ())
                           for part in media.get("Part", ()) if part.get("file")], [],
                          _title(item.get("title"), item.get("year"),
                                 item.get("grandparentTitle"), item.get("parentIndex"),
                                 item.get("index")),
                          (item.get("Player") or {}).get("state") == "paused")
                     for item in box.get("Metadata", ())]
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ServerError("Plex sent an answer Forge could not read.") from None
        return found + [Play([], [], "", False)] * (count - len(found))
    data = _get(kind, url, key, "/Sessions")
    if not isinstance(data, list):
        raise ServerError(f"{SERVERS[kind]} sent an answer Forge could not read.")
    return [_session(kind, url, key, s) for s in data
            if isinstance(s, dict) and s.get("NowPlayingItem")]


def _title(name, year, series, season, episode) -> str:
    """"Film (1995)" or "Show S01E02", from whatever the server gave."""
    if series:
        if isinstance(season, int) and isinstance(episode, int):
            return f"{series} S{season:02d}E{episode:02d}"
        return f"{series}: {name}" if name else str(series)
    if not name:
        return ""
    return f"{name} ({year})" if year else str(name)


def _session(kind: str, url: str, key: str, session: dict) -> Play:
    item = session["NowPlayingItem"]
    state = session.get("PlayState")
    state = state if isinstance(state, dict) else {}
    paused = bool(state.get("IsPaused"))
    if not isinstance(item, dict):
        return Play([], [], "", paused)
    title = _title(item.get("Name"), item.get("ProductionYear"), item.get("SeriesName"),
                   item.get("ParentIndexNumber"), item.get("IndexNumber"))
    number = str(item.get("Id") or "")
    path = item.get("Path") or _item_path(kind, url, key, number)
    if not isinstance(path, str) or not path:
        return Play([], [], title, paused)
    source = str(state.get("MediaSourceId") or "")

    def plain(text: str) -> str:
        return text.lower().removeprefix("mediasource_").replace("-", "")

    # another version of the title is playing: it sits in the same folder, under a name
    # the server does not give here, so the whole folder waits
    other = bool(source and number) and plain(source) != plain(number)
    return Play([path], [path] if other else [], title, paused)


def _item_path(kind: str, url: str, key: str, number: str) -> str:
    """The file of one library item, for a server that left it out of the session."""
    if not _ITEM_ID.fullmatch(number):
        return ""
    try:
        data = _get(kind, url, key, f"/Items?Ids={number}&Fields=Path")
        return str(data["Items"][0].get("Path") or "")
    except (ServerError, KeyError, IndexError, TypeError, AttributeError):
        return ""


def playing(kind: str, url: str, key: str) -> int:
    """How many things are being played (paused playback included)."""
    return len(now_playing(kind, url, key))


def _parts(path) -> list[str]:
    return [p for p in re.split(r"[\\/]+", str(path)) if p]


def _file_key(path) -> tuple[str, str]:
    """(folder name, file name): what stays the same when a server sees the library under
    another path than Forge does."""
    parts = [unicodedata.normalize("NFC", p).casefold() for p in _parts(path)]
    return (parts[-2] if len(parts) > 1 else "", parts[-1] if parts else "")


class View:
    """What the servers said in one round of questions."""

    def __init__(self):
        self.busy: list[str] = []          # servers playing anything
        self.unreachable: set[str] = set()
        self.problems: list[str] = []
        self.items: list[dict] = []        # what to show: server, title, paused
        self._paths: list[str] = []        # the files named, as the servers wrote them
        self._folder_names: list[str] = []
        self._unnamed: list[str] = []      # playing, without saying which file
        self._files: dict[tuple[str, str], set[str]] = {}
        self._folders: dict[str, set[str]] = {}

    def add(self, server: str, files=(), folders=(), title: str = "",
            paused: bool = False) -> None:
        """One thing being played on `server`."""
        if not title and files:
            title = _parts(files[0])[-1].rsplit(".", 1)[0]
        self.items.append({"server": server, "title": title, "paused": paused})
        self._paths.extend(files)
        self._folder_names.extend(_parts(f)[-2] for f in folders if len(_parts(f)) > 1)
        if server not in self.busy:
            self.busy.append(server)
        if not files and server not in self._unnamed:
            self._unnamed.append(server)
        for path in files:
            self._files.setdefault(_file_key(path), set()).add(server)
        for path in folders:  # given as a file inside the folder
            self._folders.setdefault(_file_key(path)[0], set()).add(server)

    def fail(self, server: str, why: str) -> None:
        self.unreachable.add(server)
        self.problems.append(f"{why} Conversions continue without checking it.")

    def named(self) -> tuple[list[str], list[str]]:
        """(file names, folder names) to look for in the library."""
        return [_parts(p)[-1] for p in self._paths if _parts(p)], list(self._folder_names)

    def watching(self, path) -> bool:
        """True when a server names this file, or its folder, as being played."""
        return bool(self._watching(path))

    def _watching(self, path) -> set[str]:
        key = _file_key(path)
        return self._files.get(key, set()) | self._folders.get(key[0], set())

    def holders(self, path) -> set[str]:
        """The servers that stand in the way of replacing this file."""
        return self._watching(path) or set(self._unnamed)

    def reason_for(self, path) -> str:
        """Why this file must be left alone for now, or ""."""
        watched = self._watching(path)
        if watched:
            return (f"Waiting: {_parts(path)[-1]} is being watched on "
                    f"{' and '.join(sorted(watched))}.")
        if self._unnamed:
            return (f"Waiting: {' and '.join(self._unnamed)} is playing something but did "
                    "not say which file.")
        return ""


class StreamWatch:
    """The saved media servers and what they last said."""

    def __init__(self, db: Database, clock=time.monotonic):
        self._db = db
        self._clock = clock
        self._lock = threading.Lock()  # one round of questions at a time
        self._last: tuple[float, View] | None = None

    def _saved(self) -> dict:
        try:
            data = json.loads(self._db.get_meta(_META) or "{}")
            return {k: data[k] for k in SERVERS if k in data}
        except (ValueError, TypeError):
            return {}

    def connections(self) -> dict:
        saved = self._saved()
        return {k: {"url": saved.get(k, {}).get("url", ""), "has_key": k in saved}
                for k in SERVERS}

    def _resolve(self, kind: str, url: str, key: str | None) -> tuple[str, str]:
        url = clean_url(url)
        key = (key or "").strip()
        if not key:
            old = self._saved().get(kind)
            if not old or old["url"] != url:
                raise ValueError(f"Enter the {SERVERS[kind]} key for this address.")
            key = old["key"]
        if not key.isascii() or not key.isprintable() or '"' in key or len(key) > 200:
            raise ValueError("That key is not valid.")
        return url, key

    def save(self, kind: str, url: str, key: str | None) -> None:
        """An empty address removes the connection."""
        saved = self._saved()
        if not (url or "").strip():
            saved.pop(kind, None)
        else:
            url, key = self._resolve(kind, url, key)
            saved[kind] = {"url": url, "key": key}
        self._db.set_meta(_META, json.dumps(saved))
        self._last = None

    def test(self, kind: str, url: str, key: str | None) -> str:
        url, key = self._resolve(kind, url, key)
        found = now_playing(kind, url, key)
        if not found:
            now = "nothing is playing"
        elif all(play.files for play in found):
            now = f"{len(found)} playing now, and Forge can tell which file"
        else:
            now = f"{len(found)} playing now, but the server did not say which file"
        return f"Connected to {SERVERS[kind]}: {now}."

    def checks(self) -> dict:
        """One test per server that is set up, by its name."""
        return {SERVERS[kind]: lambda kind=kind, s=s: playing(kind, s["url"], s["key"])
                for kind, s in self._saved().items()}

    def look(self, fresh: bool = False) -> View:
        """What every server is playing. An answer is reused for a moment unless `fresh`.
        A server that cannot be reached holds nothing back."""
        with self._lock:
            if not fresh and self._last and self._clock() - self._last[0] < FRESH_S:
                return self._last[1]
            view = View()
            for kind, server in self._saved().items():
                try:
                    for play in now_playing(kind, server["url"], server["key"]):
                        view.add(SERVERS[kind], *play)
                except ServerError as e:
                    view.fail(SERVERS[kind], str(e))
                except Exception:
                    log.exception("could not ask %s", SERVERS[kind])
                    view.fail(SERVERS[kind], f"{SERVERS[kind]} could not be checked.")
            self._last = (self._clock(), view)
            return view

    def recent(self) -> View | None:
        """The last answer if it is still fresh enough to show, without asking anyone."""
        last = self._last
        return last[1] if last and self._clock() - last[0] < 3 * FRESH_S else None

    @staticmethod
    def _summary(view: View) -> tuple[str, list[str]]:
        reason = (f"Waiting: something is playing on {' and '.join(view.busy)}."
                  if view.busy else "")
        return reason, view.problems

    def status(self) -> tuple[str, list[str]]:
        """(why nothing new may start while anything plays, or "", problems)."""
        return self._summary(self.look())

    def last(self) -> tuple[str, list[str]]:
        """What was last heard, without asking anyone."""
        return self._summary(self._last[1]) if self._last else ("", [])
