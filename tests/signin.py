"""Helpers for tests that use real sign-in."""
from fastapi.testclient import TestClient

from zilcho_forge.config import Settings
from zilcho_forge.main import create_app

PASSWORD = "Super Secret!9"


def make_app(tmp_path):
    lib = (tmp_path / "lib").resolve()
    lib.mkdir(exist_ok=True)
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "temp",
                        library_roots=[lib])
    return create_app(settings, detect=lambda: [], system=lambda: {})


def set_up(app) -> TestClient:
    """The super admin, signed in."""
    client = TestClient(app)
    done = client.post("/api/auth/setup", json={
        "code": app.state.accounts.setup_code(), "username": "boss", "password": PASSWORD})
    assert done.status_code == 200, done.text
    return client


def signed_in(app, username, role="user", **more) -> TestClient:
    """Someone who has chosen their own password, signed in."""
    accounts = app.state.accounts
    boss = next(p for p in accounts.people() if p.role == "super")
    _, temp = accounts.add(boss, username, username.title(), role, **more)
    client = TestClient(app)
    assert client.post("/api/auth/sign-in",
                       json={"username": username, "password": temp}).status_code == 200
    changed = client.post("/api/me/password", json={"new": PASSWORD})
    assert changed.status_code == 200, changed.text
    return client
