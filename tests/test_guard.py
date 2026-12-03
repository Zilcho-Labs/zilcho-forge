"""Who may call what, requests from other websites, and the headers on every reply."""
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from signin import make_app, set_up, signed_in
from zilcho_forge import guard

pytestmark = pytest.mark.real_sign_in

OPEN = """
GET /api/health
GET /api/auth/state
POST /api/auth/setup
POST /api/auth/sign-in
POST /api/auth/code
POST /api/auth/sign-out
POST /api/auth/forgot
POST /api/auth/reset
"""

USER = """
GET /api/me
PUT /api/me
POST /api/me/password
POST /api/me/sign-out-others
POST /api/me/codes/start
POST /api/me/codes/confirm
POST /api/me/codes/off
POST /api/me/codes/backup
GET /api/settings
GET /api/hardware
GET /api/preferences
GET /api/folders
GET /api/stats
GET /api/queue
GET /api/history
GET /api/savings
GET /api/about
GET /api/health-report
GET /api/damage-check
GET /api/scan
GET /api/defaults
GET /api/review
GET /api/subs
GET /api/connections
POST /api/scan
POST /api/queue
POST /api/queue/preview
POST /api/queue/tracks
POST /api/queue/remove
POST /api/queue/retry
POST /api/queue/{job_id}/cancel
POST /api/review/{item_id}/compare
DELETE /api/review/{item_id}/compare
POST /api/review/{item_id}/clip
GET /api/review/{item_id}/compare/{index}/{name}
POST /api/samples
GET /api/samples
POST /api/samples/{number}/cancel
DELETE /api/samples/{number}
POST /api/samples/{number}/clip
GET /api/samples/{number}/compare/{index}/{name}
GET /api/now-watching
GET /api/audio-check
"""

ADMIN = """
PUT /api/preferences
GET /api/schedule
PUT /api/schedule
GET /api/media-servers
PUT /api/media-servers/{kind}
POST /api/media-servers/{kind}/test
PUT /api/subs
POST /api/subs/test
GET /api/rules
PUT /api/rules
POST /api/rules/preview
POST /api/rules/run
GET /api/relabel
POST /api/relabel
PUT /api/connections/{app}
POST /api/connections/{app}/test
POST /api/scan/{action}
POST /api/damage-check
POST /api/damage-check/{action}
POST /api/audio-check
POST /api/audio-check/{action}
POST /api/queue/clear
POST /api/queue/move
PUT /api/defaults
POST /api/queue/pause
POST /api/queue/resume
POST /api/review/reset-marker
POST /api/review/delete
POST /api/review/dismiss
POST /api/review/restore
POST /api/review/{item_id}/dismiss
POST /api/review/{item_id}/lock
POST /api/review/{item_id}/redo
POST /api/review/{item_id}/test-encode
GET /api/review/{item_id}/test-encode
POST /api/review/{item_id}/delete
POST /api/review/{item_id}/restore
GET /api/notifications
PUT /api/notifications/email
POST /api/notifications/email/test
PUT /api/notifications/recipients
DELETE /api/notifications/recipients/{number}
POST /api/notifications/recipients/{number}/test
GET /api/people
POST /api/people
PUT /api/people/{user_id}
DELETE /api/people/{user_id}
POST /api/people/{user_id}/reset
GET /api/address
PUT /api/address
"""


def expected() -> dict:
    out = {}
    for level, text in (("open", OPEN), ("user", USER), ("admin", ADMIN)):
        for line in text.split("\n"):
            if line:
                method, path = line.split(" ")
                out[(method, path)] = level
    return out


def concrete(path: str) -> str:
    values = {"kind": "plex", "app": "radarr", "action": "pause", "name": "original.png"}
    return re.sub(r"{(\w+)}", lambda m: values.get(m.group(1), "1"), path)


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


def routes_of(routes):
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):  # an included group of routes
            yield from routes_of(route.original_router.routes)


def test_every_route_has_a_deliberate_level(app):
    found = {(method, route.path) for route in routes_of(app.routes)
             if route.path.startswith("/api") for method in route.methods}
    wanted = expected()
    assert found == set(wanted), found.symmetric_difference(wanted)
    for (method, path), level in wanted.items():
        assert guard.level_for(method, concrete(path)) == level, (method, path)


def test_unlisted_requests_are_for_admins():
    for method, path in [("GET", "/api/something-new"), ("HEAD", "/api/queue"),
                         ("PATCH", "/api/queue"), ("POST", "/api/queue/1/2/cancel"),
                         ("GET", "/api/settings/"), ("GET", "/api//settings"),
                         ("GET", "/api/health/x"), ("POST", "/api/auth/other")]:
        assert guard.level_for(method, path) == "admin", (method, path)


def test_every_admin_route_refuses_a_user(app):
    set_up(app)
    user = signed_in(app, "sam")
    for (method, path), level in expected().items():
        if level != "admin":
            continue
        reply = user.request(method, concrete(path), json={})
        assert reply.status_code == 403, (method, path, reply.status_code)
        assert reply.json()["detail"] == "Only an admin can do that."


def test_job_failure_details_are_shown_to_the_submitter_and_admin(app):
    admin = set_up(app)
    owner = signed_in(app, "sam")
    other = signed_in(app, "lee")
    owner_id = owner.get("/api/me").json()["id"]
    db = app.state.db
    job_id = db.add_job("movie.mkv", "hevc", "cpu", False, None, 0, 100,
                        user_id=owner_id)
    db.update_job(job_id, status="failed", reason="Playback check failed.",
                  detail="Decoder error.")
    for endpoint in ("/api/queue", "/api/history"):
        if endpoint == "/api/history":
            db.update_job(job_id, archived=1)
        for client, expected_detail in ((admin, "Decoder error."), (owner, "Decoder error."),
                                        (other, "")):
            job = client.get(endpoint).json()["jobs"][0]
            assert job["detail"] == expected_detail
            assert job["reason"] == "Playback check failed."


def test_every_other_route_refuses_the_signed_out(app):
    set_up(app)
    stranger = TestClient(app)
    for (method, path), level in expected().items():
        if level == "open":
            continue
        reply = stranger.request(method, concrete(path), json={})
        assert reply.status_code == 401, (method, path, reply.status_code)
        assert reply.json() == {"detail": "Sign in to continue.", "reason": "signed-out"}


@pytest.mark.parametrize("method,path", [
    ("GET", "/api//people"), ("GET", "/api/people/"), ("POST", "/api/queue%2Fpause"),
    ("HEAD", "/api/rules"), ("GET", "/API/rules"), ("GET", "/api/rules/"),
    ("POST", "/api/queue/pause/"), ("GET", "/api/./rules"),
])
def test_unusual_paths(app, method, path):
    set_up(app)
    user = signed_in(app, "sam")
    reply = user.request(method, path, follow_redirects=True)
    assert reply.status_code != 200, (method, path)
    assert not app.state.queue.paused


def test_before_setup(app):
    client = TestClient(app)
    assert client.get("/api/health").status_code == 200
    reply = client.get("/api/folders")
    assert (reply.status_code, reply.json()["reason"]) == (401, "setup")
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


@pytest.mark.parametrize("headers,allowed", [
    ({"Origin": "https://evil.example"}, False),
    ({"Origin": "null"}, False),
    ({"Origin": "http://testserver"}, True),
    ({"Origin": "https://forge.example", "Host": "forge.example"}, True),  # behind a tunnel
    ({"Origin": "https://saved.example"}, True),
    ({"Sec-Fetch-Site": "same-origin", "Origin": "https://proxied.example"}, True),
    ({"Sec-Fetch-Site": "none"}, True),
    ({"Sec-Fetch-Site": "cross-site"}, False),
    ({"Sec-Fetch-Site": "same-site", "Origin": "https://other.testserver"}, False),
    ({}, True),
])
def test_requests_from_other_websites(app, headers, allowed):
    app.state.db.set_meta("web_address", "https://saved.example")
    boss = set_up(app)
    # the cookie is tied to the test client's own host name
    if "Host" in headers:
        headers = {**headers, "Cookie": f"forge_session={boss.cookies['forge_session']}"}
    reply = boss.post("/api/queue/pause", headers=headers)
    if allowed:
        assert reply.status_code == 200, reply.text
    else:
        assert reply.status_code == 403
        assert reply.json()["detail"] == "That request came from another website."
        assert not app.state.queue.paused


def test_reading_is_not_blocked_by_origin_but_signing_in_is(app):
    set_up(app)
    client = TestClient(app)
    evil = {"Origin": "https://evil.example"}
    assert client.get("/api/health", headers=evil).status_code == 200
    assert client.post("/api/auth/sign-in", headers=evil,
                       json={"username": "boss", "password": "x"}).status_code == 403


def test_headers_on_every_reply(app):
    client = TestClient(app)
    for path in ("/", "/api/health", "/api/folders", "/static/app.js"):
        reply = client.get(path)
        assert reply.headers["X-Frame-Options"] == "DENY", path
        assert reply.headers["Referrer-Policy"] == "no-referrer", path
        assert reply.headers["X-Content-Type-Options"] == "nosniff", path
    assert client.get("/api/health").headers["Cache-Control"] == "no-store"
