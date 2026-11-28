"""Converting while something else is being watched: what is playing, which files wait."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_jobqueue import OPTS, Env, samples  # noqa: F401  (fixture)
from test_arr import clip, env as api_env, radarr  # noqa: F401  (fixtures)

from zilcho_forge import prefs, streaming
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobQueue

KEY = "mediakey987"


class Fake:
    """A media server whose sessions the test sets."""

    def __init__(self):
        self.sessions, self.items, self.down = [], {}, False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if fake.down:
                    return self.reply(500, {})
                if self.path == "/status/sessions":
                    return self.reply(200, {"MediaContainer": {
                        "size": len(fake.sessions), "Metadata": fake.sessions}})
                if self.path.startswith("/Items?"):
                    wanted = self.path.split("Ids=")[1].split("&")[0]
                    found = [{"Path": fake.items[wanted]}] if wanted in fake.items else []
                    return self.reply(200, {"Items": found})
                self.reply(200, fake.sessions + [{"UserName": "idle"}])

            def reply(self, code, data):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def media():
    f = Fake()
    yield f
    f.server.shutdown()


def session(path=None, **item):
    if path is not None:
        item["Path"] = path
    return {"NowPlayingItem": {"Name": "x", **item}, "PlayState": {"IsPaused": True}}


def watcher(tmp_path, media, kind="jellyfin"):
    watch = streaming.StreamWatch(Database(tmp_path / "w.db"))
    watch.save(kind, media.url, KEY)
    return watch


FILM = "/media/Movies/Heat (1995)/Heat (1995).mkv"


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_the_watched_file_matches_by_folder_and_name_whatever_the_path(tmp_path, media, kind):
    media.sessions = [session(r"D:\Films\HEAT (1995)\heat (1995).MKV")]
    view = watcher(tmp_path, media, kind).look()
    assert view.reason_for(FILM) == (
        f"Waiting: Heat (1995).mkv is being watched on {streaming.SERVERS[kind]}.")
    assert view.reason_for("/media/Movies/Heat Two/Heat (1995).mkv") == ""
    assert view.reason_for("/media/Movies/Heat (1995)/Heat (1995) trailer.mkv") == ""


def test_plex_names_every_file_it_is_playing(tmp_path, media):
    media.sessions = [{"Media": [{"Part": [{"file": "/data/Heat (1995)/Heat (1995).mkv"}]}]}]
    view = watcher(tmp_path, media, "plex").look()
    assert "is being watched on Plex" in view.reason_for(FILM)
    assert view.reason_for("/m/Other/Other.mkv") == ""


@pytest.mark.parametrize("kind", ["jellyfin", "plex"])
def test_playing_without_a_file_name_holds_every_file(tmp_path, media, kind):
    media.sessions = [session() if kind == "jellyfin" else {"title": "x"}]
    view = watcher(tmp_path, media, kind).look()
    assert view.reason_for("/m/a/a.mkv") == (
        f"Waiting: {streaming.SERVERS[kind]} is playing something but did not say which file.")


def test_a_missing_path_is_looked_up_by_the_items_number(tmp_path, media):
    media.sessions = [session(Id="abc123")]
    media.items["abc123"] = "/x/Heat (1995)/Heat (1995).mkv"
    view = watcher(tmp_path, media).look()
    assert view.reason_for(FILM) and view.reason_for("/m/a/a.mkv") == ""


def test_another_version_of_a_title_holds_its_whole_folder(tmp_path, media):
    one = session("/x/Heat (1995)/Heat (1995) - 1080p.mkv", Id="aaa")
    one["PlayState"]["MediaSourceId"] = "bbb"
    media.sessions = [one]
    view = watcher(tmp_path, media).look()
    assert view.reason_for("/media/Movies/Heat (1995)/Heat (1995) - 4K.mkv")
    assert view.reason_for("/media/Movies/Alien/Alien.mkv") == ""


def test_an_unreachable_server_holds_nothing_and_is_named(tmp_path, media):
    media.down = True
    view = watcher(tmp_path, media).look()
    assert view.reason_for(FILM) == "" and view.unreachable == {"Jellyfin"}
    assert "Conversions continue" in view.problems[0]


def test_a_fresh_look_does_not_reuse_the_last_answer(tmp_path, media):
    watch = watcher(tmp_path, media)
    assert watch.look().reason_for(FILM) == ""
    media.sessions = [session(FILM)]
    assert watch.look().reason_for(FILM) == ""
    assert watch.look(fresh=True).reason_for(FILM)


def test_the_connection_test_says_whether_the_file_is_named(tmp_path, media):
    watch = watcher(tmp_path, media)
    media.sessions = [session(FILM)]
    assert watch.test("jellyfin", media.url, KEY).endswith(
        "1 playing now, and Forge can tell which file.")
    media.sessions = [session()]
    assert watch.test("jellyfin", media.url, KEY).endswith(
        "1 playing now, but the server did not say which file.")


# ---- the queue ------------------------------------------------------------

class Watching:
    """Stands in for StreamWatch: the test says which files are being watched."""

    def __init__(self):
        self.files = set()

    def look(self, fresh=False):
        files = set(self.files)
        view = streaming.View()
        for name in files:
            view.add("Jellyfin", [name])
        return view


def test_the_queue_skips_a_watched_file(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    a, b = env.add("a.mp4"), env.add("b.mp4")
    watching = Watching()
    q = JobQueue(env.db, env.settings, convert=env.ok_convert, watching=watching)
    q.enqueue([a], OPTS)
    q.enqueue([b], OPTS)
    watching.files = {str(a)}
    assert q.run_once() is True
    assert env.calls == ["b.mp4"] and q.waiting_reason == ""
    assert q.run_once() is False
    assert q.waiting_reason == "Waiting: a.mp4 is being watched on Jellyfin."
    watching.files = set()
    assert q.run_once() is True and env.calls == ["b.mp4", "a.mp4"]


def test_the_switch_lets_other_files_start(api_env, media):
    state = api_env.client.app.state
    media.sessions = [session("/x/Other/Other.mkv")]
    state.streams.save("jellyfin", media.url, KEY)
    assert state.queue._gate() == "Waiting: something is playing on Jellyfin."
    r = api_env.client.put("/api/preferences", json={"convert_while_watching": True})
    assert r.status_code == 200 and r.json()["convert_while_watching"] is True
    assert state.queue._gate() == ""


def test_the_switch_is_off_until_turned_on(tmp_path):
    assert prefs.load(Database(tmp_path / "f.db")).convert_while_watching is False


def test_the_job_waits_for_its_own_file_and_rides_out_a_short_outage(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    a = env.add("a.mp4")

    class Script(Watching):
        """Free to start; watched at the swap; then silent for a while."""
        answers = ["", "watched", "down", "down", "down"]

        def look(self, fresh=False):
            now = self.answers.pop(0) if self.answers else "down"
            view = streaming.View()
            if now == "watched":
                view.add("Jellyfin", [str(a)])
            if now == "down":
                view.fail("Jellyfin", "Jellyfin could not be reached.")
            return view

    reasons = []

    def convert(src, *args, wait_to_replace=None, **kw):
        reasons.extend(wait_to_replace() for _ in range(4))
        return env.ok_convert(src, *args, **kw)

    q = JobQueue(env.db, env.settings, convert=convert, watching=Script())
    (jid,) = q.enqueue([a], OPTS)
    assert q.run_once() is True
    held = "Waiting: a.mp4 is being watched on Jellyfin."
    assert reasons == [held, held, held, ""]  # two failed checks wait, the third goes ahead
    assert any("could not be reached" in w for w in env.db.job(jid).warnings)
