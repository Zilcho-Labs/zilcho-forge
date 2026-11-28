"""The sign-in requests, the cookie, and the console commands."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from signin import PASSWORD, make_app, set_up, signed_in
from zilcho_forge import totp
from zilcho_forge.db import Database

pytestmark = pytest.mark.real_sign_in
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


def setup_body(app, **more):
    return {"code": app.state.accounts.setup_code(), "username": "boss", "password": PASSWORD,
            **more}


def test_state_setup_and_cookie(app):
    client = TestClient(app)
    state = client.get("/api/auth/state").json()
    assert (state["setup_needed"], state["signed_in"], state["user"]) == (True, False, None)
    assert "code" not in state
    assert (app.state.settings.config_dir / "setup-code.txt").is_file()
    assert client.post("/api/auth/setup", json={**setup_body(app), "code": "no"}).status_code == 403
    done = client.post("/api/auth/setup", json=setup_body(app, email="boss@example.com"))
    assert done.status_code == 200
    cookie = done.headers["set-cookie"].lower()
    assert "forge_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "path=/" in cookie and "max-age=2592000" in cookie and "secure" not in cookie
    state = client.get("/api/auth/state")
    assert state.json()["signed_in"] and state.json()["user"]["role"] == "super"
    assert "max-age=2592000" in state.headers["set-cookie"].lower()  # 30 days from last use
    me = client.get("/api/me").json()
    assert me["email"] == "boss@example.com" and "password" not in me and "totp_secret" not in me
    assert client.post("/api/auth/setup", json=setup_body(app)).status_code == 409


def test_cookie_is_secure_over_https(app):
    client = TestClient(app)
    done = client.post("/api/auth/setup", json=setup_body(app),
                       headers={"X-Forwarded-Proto": "https"})
    assert "secure" in done.headers["set-cookie"].lower()


def test_sign_in_and_out(app):
    set_up(app)
    client = TestClient(app)
    wrong = client.post("/api/auth/sign-in", json={"username": "boss", "password": "nope"})
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "That username or password is not right."
    assert "set-cookie" not in wrong.headers
    good = client.post("/api/auth/sign-in", json={"username": "boss", "password": PASSWORD})
    assert good.json() == {"needs_code": False, "must_change": False}
    assert client.get("/api/folders").status_code == 200
    token = client.cookies["forge_session"]
    assert client.post("/api/auth/sign-out").status_code == 200
    assert client.get("/api/folders").status_code == 401
    other = TestClient(app, cookies={"forge_session": token})
    assert other.get("/api/folders").status_code == 401  # gone on the server too


def test_forced_change_blocks_everything_else(app):
    boss = set_up(app)
    person = app.state.accounts
    _, temp = person.add(person.people()[0], "sam", "Sam", "admin")
    client = TestClient(app)
    reply = client.post("/api/auth/sign-in", json={"username": "sam", "password": temp})
    assert reply.json()["must_change"]
    for path in ("/api/folders", "/api/me", "/api/rules"):
        blocked = client.get(path)
        assert (blocked.status_code, blocked.json()["reason"]) == (403, "change-password")
    assert client.get("/api/auth/state").json()["must_change"]
    assert client.post("/api/me/password", json={"new": "short"}).status_code == 400
    assert client.post("/api/me/password", json={"new": "My Own Pass!9"}).status_code == 200
    assert client.get("/api/rules").status_code == 200
    assert boss.get("/api/folders").status_code == 200


def test_lockout_answers_429(app):
    set_up(app)
    client = TestClient(app)
    for _ in range(5):
        client.post("/api/auth/sign-in", json={"username": "boss", "password": "nope"})
    held = client.post("/api/auth/sign-in", json={"username": "boss", "password": PASSWORD})
    assert held.status_code == 429 and "15 minutes" in held.json()["detail"]
    # Cloudflare's header says who is really asking
    elsewhere = client.post("/api/auth/sign-in", headers={"CF-Connecting-IP": "203.0.113.5"},
                            json={"username": "boss", "password": PASSWORD})
    assert elsewhere.status_code == 200


def test_two_step_codes_over_the_requests(app):
    boss = set_up(app)
    assert boss.post("/api/me/codes/start", json={"password": "no"}).status_code == 400
    started = boss.post("/api/me/codes/start", json={"password": PASSWORD}).json()
    assert started["qr"].startswith("<svg") and len(started["secret"]) == 32
    clock = app.state.accounts._clock
    confirmed = boss.post("/api/me/codes/confirm",
                          json={"code": totp.code_at(started["secret"], clock())})
    backup = confirmed.json()["backup"]
    assert len(backup) == 8
    assert boss.get("/api/me").json()["totp_on"]
    client = TestClient(app)
    first = client.post("/api/auth/sign-in", json={"username": "boss", "password": PASSWORD})
    assert first.json()["needs_code"]
    assert "max-age=300" in first.headers["set-cookie"].lower()
    assert client.get("/api/folders").status_code == 401
    assert client.post("/api/auth/code", json={"code": "abcde-abcde"}).status_code == 401
    assert client.post("/api/auth/code", json={"code": backup[0]}).status_code == 200
    assert client.get("/api/folders").status_code == 200
    assert boss.post("/api/me/codes/backup", json={"password": PASSWORD}).json()["backup"]
    assert boss.post("/api/me/codes/off", json={"password": PASSWORD}).status_code == 200


def test_sign_out_other_devices(app):
    boss = set_up(app)
    other = TestClient(app)
    other.post("/api/auth/sign-in", json={"username": "boss", "password": PASSWORD})
    assert boss.post("/api/me/sign-out-others").status_code == 200
    assert boss.get("/api/folders").status_code == 200
    assert other.get("/api/folders").status_code == 401


def test_a_turned_off_account_is_out_at_once(app):
    boss = set_up(app)
    user = signed_in(app, "sam")
    accounts = app.state.accounts
    sam = next(p for p in accounts.people() if p.username == "sam")
    accounts.edit(accounts.people()[0], sam.id, "Sam", "user", False, "", None)
    assert user.get("/api/folders").json()["reason"] == "signed-out"
    assert boss.get("/api/folders").status_code == 200


def run(tmp_path, *words):
    env = {**os.environ, "CONFIG_DIR": str(tmp_path / "cfg"), "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-m", "zilcho_forge", *words], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def test_status_command(tmp_path):
    empty = run(tmp_path, "status")
    assert empty.returncode == 0 and empty.stdout.split() == ["queued:", "0", "running:", "0"]
    assert not (tmp_path / "cfg" / "forge.db").exists()
    (tmp_path / "cfg").mkdir(exist_ok=True)
    db = Database(tmp_path / "cfg" / "forge.db")
    db.add_job("/m/a.mkv", "hevc", "cpu", False, None, 0, 5)
    assert run(tmp_path, "status").stdout.split() == ["queued:", "1", "running:", "0"]


def test_reset_super_admin_command(tmp_path):
    none = run(tmp_path, "reset-super-admin")
    assert none.returncode == 1 and "no super admin" in none.stdout.lower()
    app = make_app(tmp_path)
    set_up(app)
    done = run(tmp_path, "reset-super-admin")
    assert done.returncode == 0, done.stderr
    lines = dict(line.split(": ", 1) for line in done.stdout.splitlines() if ": " in line)
    assert lines["Username"] == "boss"
    client = TestClient(app)
    reply = client.post("/api/auth/sign-in", json={
        "username": "boss", "password": lines["Temporary password"]})
    assert reply.json()["must_change"]


def test_unknown_command(tmp_path):
    reply = run(tmp_path, "nonsense")
    assert reply.returncode == 2 and "reset-super-admin" in reply.stdout
