"""Media servers: asking who is playing, and keeping the key to ourselves."""
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_arr import clip, env, radarr  # noqa: F401  (fixtures)

from zilcho_forge import streaming
from zilcho_forge.db import Database

KEY = "mediakey987"


class Fake:
    def __init__(self):
        self.playing, self.seen, self.redirect = 0, [], None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.seen.append((self.path, dict(self.headers)))
                if fake.redirect:
                    self.send_response(302)
                    self.send_header("Location", fake.redirect)
                    self.end_headers()
                    return
                if KEY not in " ".join(self.headers.values()):
                    return self.reply(401, {})
                if self.path == "/status/sessions":
                    return self.reply(200, {"MediaContainer": {"size": fake.playing}})
                sessions = [{"NowPlayingItem": {"Name": "x"}}] * fake.playing
                self.reply(200, sessions + [{"UserName": "idle"}])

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


@pytest.mark.parametrize("kind", ["jellyfin", "emby", "plex"])
def test_counts_what_is_playing_without_the_key_in_the_address(media, kind):
    assert streaming.playing(kind, media.url, KEY) == 0
    media.playing = 2
    assert streaming.playing(kind, media.url, KEY) == 2
    assert all(KEY not in path for path, _ in media.seen)
    with pytest.raises(streaming.ServerError, match="key"):
        streaming.playing(kind, media.url, "wrong")


def test_redirects_are_not_followed(media):
    media.redirect = "http://127.0.0.1:9/steal"
    with pytest.raises(streaming.ServerError):
        streaming.playing("jellyfin", media.url, KEY)
    assert len(media.seen) == 1


def test_playing_holds_and_an_unreachable_server_does_not(tmp_path, media):
    now = [0.0]
    watch = streaming.StreamWatch(Database(tmp_path / "f.db"), clock=lambda: now[0])
    assert watch.status() == ("", [])
    watch.save("jellyfin", media.url, KEY)
    media.playing = 1
    assert watch.status()[0] == "Waiting: something is playing on Jellyfin."
    media.playing = 0
    assert watch.status()[0]  # the answer is reused for a moment
    now[0] += streaming.FRESH_S + 1
    assert watch.status() == ("", [])
    watch.save("plex", "http://127.0.0.1:9", KEY)
    reason, problems = watch.status()
    assert reason == "" and "could not be reached" in problems[0]


def test_api_never_returns_or_logs_the_key(env, media, caplog):
    caplog.set_level(logging.DEBUG)
    r = env.client.post("/api/media-servers/jellyfin/test",
                        json={"url": media.url, "api_key": KEY})
    assert r.json() == {"ok": True, "message": "Connected to Jellyfin: nothing is playing."}
    r = env.client.put("/api/media-servers/jellyfin", json={"url": media.url, "api_key": KEY})
    assert r.json() == {"url": media.url, "has_key": True}
    other = env.client.put("/api/media-servers/jellyfin", json={"url": "http://elsewhere:1"})
    assert other.status_code == 400
    assert env.client.put("/api/media-servers/kodi", json={"url": ""}).status_code == 404
    text = env.client.get("/api/media-servers").text + env.client.get("/api/queue").text
    assert KEY not in text and KEY not in caplog.text
