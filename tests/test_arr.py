"""Sonarr and Radarr: matching, monitoring, rescans, retries and key safety.

A small local server stands in for both apps; the calls follow their v3 API."""
import json
import logging
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from media import make_video
from zilcho_forge.arr import ArrClient, ArrError
from zilcho_forge.config import Settings
from zilcho_forge.hardware import Encoder
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.main import create_app
from zilcho_forge.options import SPEEDS, ConvertOptions
from zilcho_forge.probe import probe

CPU = [Encoder("cpu", "CPU (software)", ["h264", "hevc"], True, "", list(SPEEDS))]
KEY = "secretkey123"


class Fake:
    def __init__(self, app):
        self.app, self.calls, self.down = app, [], False
        self.redirect = None
        self.on_rescan, self.command_status = None, "completed"
        self.movies =[{"id": 7, "monitored": True, "path": "/data/movies/Heat (1995)",
                        "movieFile": {"relativePath": "Heat.1995.mp4"}}]
        self.series = [{"id": 3, "path": "/data/tv/Show"}]
        self.files = [{"id": 30, "seriesId": 3, "relativePath": "Season 1/Show.S01E01.mp4"}]
        self.episodes = [{"id": 301, "episodeFileId": 30, "monitored": True},
                         {"id": 302, "episodeFileId": 0, "monitored": True}]
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def handle_any(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                url = urlsplit(self.path)
                fake.calls.append((self.command, url.path, body, self.headers.get("X-Api-Key")))
                if fake.redirect:
                    self.send_response(302)
                    self.send_header("Location", fake.redirect)
                    self.end_headers()
                    return
                if fake.down:
                    return self.reply(503, {})
                if self.headers.get("X-Api-Key") != KEY:
                    return self.reply(401, {})
                self.reply(200, fake.answer(self.command, url.path, parse_qs(url.query), body))

            def reply(self, code, data):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_PUT = do_POST = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, method, path, query, body):
        if path == "/api/v3/system/status":
            return {"appName": self.app, "version": "5.0"}
        if path == "/api/v3/movie":
            return self.movies
        if method == "POST" and path == "/api/v3/command":
            if self.on_rescan:
                self.on_rescan(body)
            return {"id": 99, "status": self.command_status}
        if method == "GET" and path == "/api/v3/command/99":
            return {"id": 99, "status": self.command_status}
        if method == "GET" and path.startswith("/api/v3/series/"):
            wanted = int(path.rsplit("/", 1)[1])
            return next((s for s in self.series if s["id"] == wanted), {})
        if method == "GET" and path.startswith("/api/v3/movie/"):
            wanted = int(path.rsplit("/", 1)[1])
            return next((m for m in self.movies if m["id"] == wanted), {})
        if path == "/api/v3/series":
            return self.series
        if path == "/api/v3/episodefile":
            return [f for f in self.files if str(f["seriesId"]) == query["seriesId"][0]]
        if path == "/api/v3/episode":
            return self.episodes
        if path == "/api/v3/movie/editor":
            for m in self.movies:
                if m["id"] in body["movieIds"]:
                    m["monitored"] = body["monitored"]
        if path == "/api/v3/episode/monitor":
            for e in self.episodes:
                if e["id"] in body["episodeIds"]:
                    e["monitored"] = body["monitored"]
        return {}

    def commands(self):
        return [c[2] for c in self.calls if c[1] == "/api/v3/command"]


@pytest.fixture
def radarr():
    f = Fake("Radarr")
    yield f
    f.server.shutdown()


@pytest.fixture
def sonarr():
    f = Fake("Sonarr")
    yield f
    f.server.shutdown()


def test_finds_a_movie_by_its_folder_and_file(radarr):
    c = ArrClient("radarr", radarr.url, KEY)
    assert c.find("/media/movies/Heat (1995)/Heat.1995.mp4") == {"id": 7, "monitored": [7]}
    assert c.find("/media/movies/Other/Heat.1995.mp4") is None


def test_two_matches_are_not_guessed(radarr):
    radarr.movies.append({**radarr.movies[0], "id": 8, "path": "/data/kids/Heat (1995)"})
    assert ArrClient("radarr", radarr.url, KEY).find("/media/Heat (1995)/Heat.1995.mp4") is None


def test_finds_an_episode(sonarr):
    c = ArrClient("sonarr", sonarr.url, KEY)
    got = c.find("/media/tv/Show/Season 1/Show.S01E01.mp4")
    assert got == {"id": 3, "episodes": [301], "monitored": [301]}
    assert c.find("/media/tv/Show/Season 2/Show.S01E01.mp4") is None


def test_wrong_key_wrong_app_and_redirects(radarr):
    with pytest.raises(ArrError, match="API key"):
        ArrClient("radarr", radarr.url, "nope").test()
    with pytest.raises(ArrError, match="not Sonarr"):
        ArrClient("sonarr", radarr.url, KEY).test()
    radarr.redirect = "http://127.0.0.1:9/steal"
    with pytest.raises(ArrError):
        ArrClient("radarr", radarr.url, KEY).test()
    assert [c[1] for c in radarr.calls][-1] == "/api/v3/system/status"


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("clip") / "a.mp4", "h264", seconds=1)


@pytest.fixture
def env(tmp_path, clip, radarr):
    lib = (tmp_path / "lib").resolve()
    folder = lib / "Heat (1995)"
    folder.mkdir(parents=True)
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t", library_roots=[lib],
                        review_dir=tmp_path / "wait")
    app = create_app(settings, detect=lambda: list(CPU))
    video = folder / "Heat.1995.mp4"
    shutil.copy(clip, video)
    app.state.db.upsert_file(probe(video))

    class E:
        pass

    e = E()
    e.app, e.db, e.queue, e.arr, e.video = app, app.state.db, app.state.queue, app.state.arr, video
    e.client = TestClient(app)

    def picks_up_the_file_on_disk(body):  # what a real rescan does
        now = next(p for p in folder.iterdir() if p.suffix in (".mkv", ".mp4"))
        radarr.movies[0]["movieFile"] = {"relativePath": now.name}

    radarr.on_rescan = picks_up_the_file_on_disk
    r = e.client.put("/api/connections/radarr", json={"url": radarr.url, "api_key": KEY})
    assert r.status_code == 200, r.text
    return e


def convert(e, **options):
    options.setdefault("unmonitor", True)
    ids = e.queue.enqueue([e.video], JobOptions("hevc", "cpu", convert=ConvertOptions(**options)))
    assert e.queue.run_once()
    return e.db.job(ids[0])


def test_conversion_unmonitors_and_rescans_and_restore_undoes_it(env, radarr):
    job = convert(env, rename=True)
    assert job.status == "done", job.reason
    assert radarr.movies[0]["monitored"] is False
    assert radarr.commands() == [{"name": "RescanMovie", "movieId": 7}]
    assert not any("Radarr" in w for w in job.warnings)
    res = env.app.state.review.restore(env.db.review_items("waiting")[0].id)
    assert res.ok, res.reason
    assert radarr.movies[0]["monitored"] is True
    assert len(radarr.commands()) == 2


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr("zilcho_forge.arr.VERIFY_WAIT_S", 0)
    monkeypatch.setattr("zilcho_forge.arr.POLL_S", 0)


def test_rescan_is_checked_and_a_matching_file_raises_no_warning(env, radarr):
    job = convert(env, rename=True)
    assert [c[1] for c in radarr.calls if c[0] == "GET"].count("/api/v3/command/99") == 1
    assert not any("Radarr" in w for w in job.warnings)
    assert env.arr.status()["pending"] == 0


def test_warns_when_radarr_still_lists_the_old_file(env, radarr, no_waiting):
    radarr.on_rescan = None  # the app did not pick the new file up
    job = convert(env, rename=True)
    assert env.arr.status()["pending"] == 1  # given time before anyone is told
    for _ in range(3):
        env.arr.retry()
    assert env.arr.status()["pending"] == 0
    warnings = env.db.job(job.id).warnings
    assert any("Radarr still lists Heat.1995.mp4" in w for w in warnings), warnings


def test_a_slow_rescan_is_confirmed_later_without_a_warning(env, radarr, no_waiting):
    radarr.command_status = "started"
    job = convert(env, rename=True)
    assert env.arr.status()["pending"] == 1
    radarr.command_status = "completed"
    env.arr.retry()
    assert env.arr.status()["pending"] == 0
    assert not any("Radarr" in w for w in env.db.job(job.id).warnings)
    assert len(radarr.commands()) == 1  # the rescan was not asked for twice


def test_a_rescan_that_never_finishes_is_reported(env, radarr, no_waiting):
    radarr.command_status = "started"
    job = convert(env, rename=True)
    for _ in range(3):
        env.arr.retry()
    assert any("could not confirm" in w for w in env.db.job(job.id).warnings)
    assert env.arr.status()["pending"] == 0


def test_sonarr_check_compares_every_episode_file(sonarr):
    c = ArrClient("sonarr", sonarr.url, KEY)
    item = {"id": 3, "episodes": [301], "monitored": [301]}
    assert c.holds(item, "/media/tv/Show/Season 1/Show.S01E01.mp4") is None
    assert c.holds(item, "/media/tv/Show/Season 1/Show.S01E01.1080p.mkv") == "Show.S01E01.mp4"
    assert c.holds({**item, "episodes": [302]}, "/media/tv/Show/Season 1/x.mkv") == "no file"


def test_unmonitor_off_still_rescans(env, radarr):
    convert(env, unmonitor=False)
    assert radarr.movies[0]["monitored"] is True and len(radarr.commands()) == 1


def test_an_unmonitored_movie_is_not_switched_on_by_restore(env, radarr):
    radarr.movies[0]["monitored"] = False
    convert(env)
    env.app.state.review.restore(env.db.review_items("waiting")[0].id)
    assert radarr.movies[0]["monitored"] is False


def test_failed_conversion_puts_monitoring_back(env, radarr):
    env.video.write_bytes(b"not a video")
    job = convert(env)
    assert job.status == "failed"
    assert radarr.movies[0]["monitored"] is True and radarr.commands() == []


def test_unreachable_warns_then_retries_until_done(env, radarr):
    radarr.down = True
    job = convert(env, rename=True)
    assert job.status == "done"
    assert any("try again" in w for w in job.warnings)
    assert env.arr.status()["pending"] == 1
    env.arr.retry()
    assert env.arr.status()["pending"] == 1
    radarr.down = False
    env.arr.retry()
    assert env.arr.status()["pending"] == 0
    assert radarr.movies[0]["monitored"] is False and len(radarr.commands()) == 1


def test_not_found_says_so_and_is_not_retried(env, radarr):
    radarr.movies = []
    job = convert(env)
    assert any("not found" in w for w in job.warnings)
    assert env.arr.status()["pending"] == 0


def test_running_a_job_again_keeps_the_first_monitoring(env, radarr):
    env.arr.protect(1, env.video, True)
    env.arr.protect(1, env.video, True)
    env.arr.failed(1)
    assert radarr.movies[0]["monitored"] is True


def test_key_is_never_returned_or_logged(env, radarr, caplog):
    caplog.set_level(logging.DEBUG)
    radarr.down = True
    convert(env)
    text = env.client.get("/api/connections").text + env.client.get("/api/queue").text
    assert KEY not in text and KEY not in caplog.text
    got = env.client.get("/api/connections").json()["radarr"]
    assert got == {"url": radarr.url, "has_key": True}


def test_saved_key_is_never_sent_to_a_new_address(env, radarr, sonarr):
    r = env.client.put("/api/connections/radarr", json={"url": sonarr.url})
    assert r.status_code == 400 and "API key" in r.json()["detail"]
    r = env.client.post("/api/connections/radarr/test", json={"url": sonarr.url})
    assert r.status_code == 400
    assert sonarr.calls == []
    assert env.client.put("/api/connections/radarr", json={"url": radarr.url}).status_code == 200


def test_connection_test_and_removal(env, radarr):
    r = env.client.post("/api/connections/radarr/test", json={"url": radarr.url})
    assert r.json() == {"ok": True, "message": "Connected to Radarr 5.0."}
    short = radarr.url.split("//")[1]
    assert env.client.put("/api/connections/radarr", json={"url": short + "/"}).json() == {
        "url": radarr.url, "has_key": True}
    for bad in ("ftp://x", "http://user:pw@host", "not a url", "http://", "host:port"):
        assert env.client.put("/api/connections/radarr",
                              json={"url": bad, "api_key": KEY}).status_code == 400, bad
    assert env.client.put("/api/connections/radarr", json={"url": ""}).status_code == 200
    assert env.client.get("/api/connections").json()["radarr"] == {"url": "", "has_key": False}
    assert env.client.put("/api/connections/lidarr", json={"url": ""}).status_code == 404
    before = len(radarr.calls)
    convert(env)
    assert len(radarr.calls) == before
