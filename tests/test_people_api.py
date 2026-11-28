"""Adding people, sending temporary passwords, forgotten passwords and personal alerts."""
import logging
import re

import pytest
from fastapi.testclient import TestClient

from signin import PASSWORD, make_app, set_up, signed_in
from zilcho_forge.notify import NotifyError

pytestmark = pytest.mark.real_sign_in
SAME = "If that account exists and has an address, a link is on its way."


class Outbox:
    def __init__(self):
        self.mail, self.service, self.broken = [], [], set()

    def send_mail(self, config, to, title, body):
        if "mail" in self.broken:
            raise NotifyError("The mail server could not be reached.")
        self.mail.append((to, title, body))

    def send_service(self, url, title, body):
        if "service" in self.broken:
            raise RuntimeError(f"cannot post to {url}")
        self.service.append((url, title, body))


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path)
    box = Outbox()
    app.state.notify._mail = box.send_mail
    app.state.notify._service = box.send_service
    boss = set_up(app)
    return app, boss, box


def email_on(boss):
    assert boss.put("/api/notifications/email", json={
        "username": "forge@example.com", "password": "app password"}).status_code == 200


def add(boss, username="sam", **more):
    reply = boss.post("/api/people", json={"username": username, "name": username.title(),
                                           "role": "user", **more})
    assert reply.status_code == 200, reply.text
    return reply.json()


def everything_stored(app) -> str:
    with app.state.db._lock:
        return "\n".join(app.state.db._conn.iterdump())


def can_sign_in(app, username, password):
    return TestClient(app).post("/api/auth/sign-in",
                                json={"username": username, "password": password})


def test_temporary_password_is_emailed(env, caplog):
    app, boss, box = env
    caplog.set_level(logging.DEBUG)
    email_on(boss)
    boss.put("/api/address", json={"address": "https://forge.example.com/"})
    reply = add(boss, email="sam@example.com", message_address="json://example.com/hook")
    assert reply["sent"] is True and "password" not in reply
    to, _, body = box.mail[-1]
    assert to == "sam@example.com" and not box.service
    temp = re.search(r"Temporary password: (\S+)", body).group(1)
    assert "Username: sam" in body and "https://forge.example.com/signin" in body
    assert temp not in everything_stored(app) and temp not in caplog.text
    assert can_sign_in(app, "sam", temp).json()["must_change"]


def test_falls_back_to_the_message_address(env):
    app, boss, box = env
    email_on(boss)
    box.broken.add("mail")
    reply = add(boss, email="sam@example.com", message_address="json://example.com/hook")
    assert reply["sent"] is True and box.service[-1][0] == "json://example.com/hook"


@pytest.mark.parametrize("more,why", [
    ({}, "No email or message address is saved"),
    ({"email": "sam@example.com"}, "mail server could not be reached"),
    ({"message_address": "json://example.com/hook"}, "could not be sent"),
])
def test_admin_gets_the_password_when_it_cannot_be_sent(env, more, why, caplog):
    app, boss, box = env
    email_on(boss)
    box.broken.update({"mail", "service"})
    reply = add(boss, **more)
    assert reply["sent"] is False and why in reply["why"]
    assert can_sign_in(app, "sam", reply["password"]).status_code == 200
    assert reply["password"] not in everything_stored(app) + caplog.text
    assert "example.com/hook" not in reply["why"]


def test_email_not_set_up(env):
    app, boss, box = env
    reply = add(boss, email="sam@example.com")
    assert reply["sent"] is False and "Email is not set up" in reply["why"] and not box.mail


def test_show_it_to_me_sends_nothing(env):
    app, boss, box = env
    email_on(boss)
    reply = add(boss, email="sam@example.com", show=True)
    assert reply["sent"] is False and reply["password"] and reply["why"] == ""
    assert not box.mail


def test_list_edit_reset_remove(env):
    app, boss, box = env
    made = add(boss, message_address="json://user:s3cret@example.com/hook", show=True)
    people = boss.get("/api/people")
    assert "s3cret" not in people.text and "password" not in people.text.replace(
        "must_change", "")
    sam = people.json()["people"][1]
    assert (sam["username"], sam["message_kind"], sam["must_change"]) == ("sam", "json", True)
    body = {"name": "Samuel", "role": "admin", "enabled": True, "email": "",
            "message_address": None}
    assert boss.put(f"/api/people/{sam['id']}", json=body).status_code == 200
    assert boss.get("/api/people").json()["people"][1]["message_kind"] == "json"
    boss.put(f"/api/people/{sam['id']}", json={**body, "message_address": ""})
    assert boss.get("/api/people").json()["people"][1]["message_kind"] == ""
    reset = boss.post(f"/api/people/{sam['id']}/reset", json={"show": True}).json()
    assert reset["password"] != made["password"]
    assert can_sign_in(app, "sam", made["password"]).status_code == 401
    assert boss.delete(f"/api/people/{sam['id']}").status_code == 200
    assert len(boss.get("/api/people").json()["people"]) == 1
    assert boss.post("/api/people/999/reset", json={}).status_code == 404


def test_my_account(env):
    app, boss, box = env
    user = signed_in(app, "ann")
    saved = user.put("/api/me", json={"name": "Anne", "email": "",
                                      "events": ["ready", "space", "connection"],
                                      "message_address": "json://169.254.0.1/x"})
    assert saved.status_code == 200 and saved.json()["events"] == ["ready"]
    assert saved.json()["has_message_address"] is False  # only admins set those
    assert user.put("/api/me", json={"name": "Anne", "email": "a@example.com",
                                     "events": []}).status_code == 400
    done = user.put("/api/me", json={"name": "Anne", "email": "a@example.com", "events": [],
                                     "password": PASSWORD})
    assert done.json()["email"] == "a@example.com"


@pytest.mark.parametrize("bad", ["forge.example.com", "ftp://x", "https://", "https://a b",
                                 "https://u:p@x.com", "https://x.com/?q=1", "https://x.com/#f"])
def test_web_address_is_checked(env, bad):
    app, boss, box = env
    assert boss.put("/api/address", json={"address": bad}).status_code == 400


def test_web_address_saved_and_cleared(env):
    app, boss, box = env
    saved = boss.put("/api/address", json={"address": " https://forge.example.com/app/ "})
    assert saved.json() == {"address": "https://forge.example.com/app"}
    assert boss.get("/api/address").json() == saved.json()
    assert boss.put("/api/address", json={"address": ""}).json() == {"address": ""}


# ---- forgotten password ------------------------------------------------------------------
def forgot(app, who, **headers):
    reply = TestClient(app).post("/api/auth/forgot", json={"who": who}, headers=headers)
    assert reply.status_code == 200
    return reply.json()


def ready(env):
    app, boss, box = env
    email_on(boss)
    boss.put("/api/address", json={"address": "https://forge.example.com"})
    add(boss, email="sam@example.com", show=True)
    return app, boss, box


def test_forgot_password_by_email(env):
    app, boss, box = ready(env)
    assert TestClient(app).get("/api/auth/state").json()["forgot_available"]
    reply = forgot(app, "sam@example.com", Host="evil.example")
    assert reply == {"message": SAME}
    to, _, body = box.mail[-1]
    assert to == "sam@example.com" and "evil.example" not in body
    token = re.search(r"https://forge\.example\.com/signin#reset=(\S+)", body).group(1)
    assert token not in everything_stored(app)
    client = TestClient(app)
    assert client.post("/api/auth/reset",
                       json={"token": token, "password": "short"}).status_code == 400
    assert client.post("/api/auth/reset",
                       json={"token": token, "password": "A whole new 1!"}).status_code == 200
    assert "set-cookie" not in client.post(
        "/api/auth/reset", json={"token": token, "password": "A whole new 1!"}).headers
    assert can_sign_in(app, "sam", "A whole new 1!").status_code == 200


def test_forgot_replies_alike_and_sends_only_to_real_accounts(env):
    app, boss, box = ready(env)
    off = add(boss, "off", email="off@example.com", show=True)["person"]
    boss.put(f"/api/people/{off['id']}", json={"name": "Off", "role": "user", "enabled": False,
                                               "email": "off@example.com"})
    for who in ("nobody", "off", "", "sam@nowhere.example"):
        assert forgot(app, who) == {"message": SAME}
    assert box.mail == []


def test_forgot_stops_after_three(env):
    app, boss, box = ready(env)
    for _ in range(5):
        forgot(app, "sam")
    assert len(box.mail) == 3


def test_a_failed_send_gives_nothing_away(env):
    app, boss, box = ready(env)
    box.broken.add("mail")
    assert forgot(app, "sam") == {"message": SAME}


@pytest.mark.parametrize("missing", ["email", "address"])
def test_forgot_needs_email_and_web_address(env, missing):
    app, boss, box = env
    if missing != "email":
        email_on(boss)
    if missing != "address":
        boss.put("/api/address", json={"address": "https://forge.example.com"})
    add(boss, email="sam@example.com", show=True)
    assert not TestClient(app).get("/api/auth/state").json()["forgot_available"]
    assert forgot(app, "sam") == {"message": SAME}
    assert box.mail == []


# ---- personal alerts ------------------------------------------------------------------------
def test_alerts_reach_accounts(env):
    app, boss, box = env
    email_on(boss)
    user = signed_in(app, "ann", email="ann@example.com")
    user.put("/api/me", json={"name": "Ann", "email": "ann@example.com", "events": ["ready"]})
    texted = signed_in(app, "tom", message_address="json://example.com/tom")
    texted.put("/api/me", json={"name": "Tom", "email": "", "events": ["ready", "failed"]})
    notify = app.state.notify
    notify.publish("ready", "Ready", "a.mkv")
    notify.publish("space", "Space", "low")
    notify.deliver_due()
    assert [m[0] for m in box.mail] == ["ann@example.com"]
    assert [s[0] for s in box.service] == ["json://example.com/tom"]

    notify.publish("ready", "Ready again", "b.mkv")
    ann = next(p for p in app.state.accounts.people() if p.username == "ann")
    boss.put(f"/api/people/{ann.id}", json={"name": "Ann", "role": "user", "enabled": False,
                                            "email": "ann@example.com"})
    notify.deliver_due()
    assert len(box.mail) == 1 and len(box.service) == 2
    assert app.state.db.due_outbox(10 ** 12) == []


def test_role_decides_which_alerts(env):
    app, boss, box = env
    admin = signed_in(app, "amy", "admin", email="amy@example.com")
    admin.put("/api/me", json={"name": "Amy", "email": "amy@example.com",
                               "events": ["space", "ready"]})
    amy = next(p for p in app.state.accounts.people() if p.username == "amy")
    assert app.state.accounts.alert_entries()[0]["events"] == ["ready", "space"]
    boss.put(f"/api/people/{amy.id}", json={"name": "Amy", "role": "user", "enabled": True,
                                            "email": "amy@example.com"})
    assert app.state.accounts.alert_entries()[0]["events"] == ["ready"]
