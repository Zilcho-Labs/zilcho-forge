"""Sending notifications by email and through services."""
import logging
import smtplib

import pytest
from fastapi.testclient import TestClient

from zilcho_forge import notify
from zilcho_forge.config import Settings
from zilcho_forge.db import Database
from zilcho_forge.main import create_app
from zilcho_forge.notify import EVENTS, Notifier, NotifyError

PASSWORD = "app-pass-SECRET"
SERVICE = "discord://1234567890/tokenSECRETtoken"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Outbox:
    def __init__(self):
        self.mail, self.services, self.fail = [], [], None

    def send_mail(self, config, to, title, body):
        if self.fail:
            raise self.fail
        self.mail.append((to, title, body))

    def send_service(self, url, title, body):
        if self.fail:
            raise self.fail
        self.services.append((url, title, body))


@pytest.fixture
def made(tmp_path):
    box, clock = Outbox(), Clock()
    db = Database(tmp_path / "f.db")
    n = Notifier(db, send_mail=box.send_mail, send_service=box.send_service, clock=clock)
    n.save_email("smtp.gmail.com", 587, "me@example.com", PASSWORD, "")
    return n, box, clock, db


def person(n, **extra):
    data = {"name": "Me", "kind": "email", "address": "me@example.com", "enabled": True,
            "events": list(EVENTS)} | extra
    return n.save_recipient(data)


def test_event_goes_only_to_ticked_and_switched_on(made):
    n, box, _, _ = made
    person(n, address="a@example.com", events=["ready"])
    person(n, address="b@example.com", events=["failed"])
    person(n, address="c@example.com", enabled=False)
    person(n, kind="service", address=SERVICE, events=["ready"])
    n.publish("ready", "Title", "Body")
    assert box.mail == []  # only queued
    n.deliver_due()
    assert box.mail == [("a@example.com", "Title", "Body")]
    assert box.services == [(SERVICE, "Title", "Body")]
    n.deliver_due()
    assert len(box.mail) == 1


def test_secrets_are_never_returned(made):
    n = made[0]
    person(n, kind="service", address=SERVICE)
    shown = str(n.settings())
    assert "SECRET" not in shown
    assert n.settings()["email"]["has_password"] is True
    assert n.settings()["recipients"][0]["service_label"] == "discord"
    assert n.settings()["recipients"][0]["email"] == ""


def test_failure_retries_then_records_plain_words(made, caplog):
    n, box, clock, db = made
    person(n, kind="service", address=SERVICE)
    person(n)
    box.fail = RuntimeError(f"boom {PASSWORD} {SERVICE}")
    caplog.set_level(logging.DEBUG)
    n.publish("failed", "T", "B")
    for wait in (0, 60, 300, 900):
        clock.now += wait
        assert db.due_outbox(clock.now), wait
        n.deliver_due()
    assert db.due_outbox(clock.now + 10_000) == []
    for r in n.settings()["recipients"]:
        assert r["last_result"] == "The last message could not be sent."
    assert "SECRET" not in caplog.text


def test_publish_never_raises(made, monkeypatch):
    n, _, _, db = made
    person(n)
    monkeypatch.setattr(db, "add_outbox", lambda *a: (_ for _ in ()).throw(OSError("full")))
    n.publish("ready", "T", "B")


def test_removing_or_switching_off_drops_waiting_messages(made):
    n, box, clock, db = made
    first, second = person(n), person(n, address="b@example.com")
    n.publish("ready", "T", "B")
    n.remove(first)
    n.save_recipient({"id": second, "name": "B", "kind": "email", "address": "b@example.com",
                      "enabled": False, "events": ["ready"]})
    n.deliver_due()
    assert box.mail == [] and db.due_outbox(clock.now + 10_000) == []


@pytest.mark.parametrize("url", [
    "syslog://", "dbus://", "windows://", "file:///etc/passwd", "form://host",
    "msteams://a/b/c?template=/config/forge.db", "nonsense", ""])
def test_refused_service_addresses(made, url):
    with pytest.raises(NotifyError):
        person(made[0], kind="service", address=url)


@pytest.mark.parametrize("address", ["", "me", "a@b.com\nBcc: c@d.com", "a@b.com, c@d.com"])
def test_bad_email_addresses_refused(made, address):
    with pytest.raises(NotifyError):
        person(made[0], address=address)


def test_header_injection_in_the_server_settings_refused(made):
    n = made[0]
    for bad in (("smtp.x.com\r\n", 587, "u", "p", ""), ("smtp.x.com", 587, "u", "p", "a@b\nX: 1"),
                ("smtp.x.com", 0, "u", "p", "")):
        with pytest.raises(NotifyError):
            n.save_email(*bad)


def test_blank_password_kept_only_for_the_same_server_and_user(made):
    n = made[0]
    n.save_email("smtp.gmail.com", 587, "me@example.com", "", "")
    assert n.settings()["email"]["has_password"] is True
    n.save_email("smtp.other.com", 587, "me@example.com", None, "")
    assert n.settings()["email"]["has_password"] is False


def test_saved_service_address_is_kept_when_left_empty(made):
    n, box, _, _ = made
    number = person(n, kind="service", address=SERVICE)
    n.save_recipient({"id": number, "name": "New", "kind": "service", "address": "",
                      "enabled": True, "events": ["ready"]})
    n.publish("ready", "T", "B")
    n.deliver_due()
    assert box.services[0][0] == SERVICE


def test_send_test_reports_the_outcome(made):
    n, box, _, _ = made
    number = person(n)
    assert n.test(number) == "Test message sent."
    assert n.test_email() == "Test message sent to me@example.com."
    box.fail = NotifyError("The mail server could not be reached.")
    with pytest.raises(NotifyError, match="could not be reached"):
        n.test(number)
    box.fail = ValueError(PASSWORD)
    with pytest.raises(NotifyError) as caught:
        n.test(number)
    assert str(caught.value) == "The message could not be sent."


class FakeSMTP:
    offers_tls, seen = True, []

    def __init__(self, host, port, timeout=None, context=None):
        self.seen.append(("connect", host, port))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        if not self.offers_tls:
            raise smtplib.SMTPNotSupportedError("no")
        assert context.check_hostname
        self.seen.append(("tls",))

    def login(self, user, password):
        self.seen.append(("login", user))

    def send_message(self, message):
        self.seen.append(("send", message["To"], message["Subject"]))


CONFIG = {"host": "smtp.x.com", "port": 587, "username": "u", "password": "p", "from": "a@b.com"}


def test_mail_is_encrypted_before_signing_in(monkeypatch):
    FakeSMTP.seen, FakeSMTP.offers_tls = [], True
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    notify.send_mail(CONFIG, "c@d.com", "S", "B")
    assert [s[0] for s in FakeSMTP.seen] == ["connect", "tls", "login", "send"]


def test_no_password_is_sent_without_encryption(monkeypatch):
    FakeSMTP.seen, FakeSMTP.offers_tls = [], False
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    with pytest.raises(NotifyError, match="encrypted"):
        notify.send_mail(CONFIG, "c@d.com", "S", "B")
    assert "login" not in [s[0] for s in FakeSMTP.seen]


def test_web_routes_hide_secrets(tmp_path):
    settings = Settings(config_dir=tmp_path / "c", temp_dir=tmp_path / "t", library_roots=[])
    client = TestClient(create_app(settings, detect=lambda: [], system=lambda: {}))
    r = client.put("/api/notifications/email", json={
        "host": "smtp.gmail.com", "port": 587, "username": "me@example.com",
        "password": PASSWORD, "sender": ""})
    assert r.status_code == 200 and "SECRET" not in r.text
    r = client.put("/api/notifications/recipients", json={
        "name": "Phone", "kind": "service", "address": SERVICE, "enabled": True,
        "events": ["ready"]})
    assert r.status_code == 200 and "SECRET" not in r.text
    number = r.json()["recipients"][0]["id"]
    assert "SECRET" not in client.get("/api/notifications").text
    r = client.put("/api/notifications/recipients", json={
        "name": "x", "kind": "service", "address": "syslog://", "enabled": True, "events": []})
    assert r.status_code == 400 and r.json()["detail"]
    assert client.delete(f"/api/notifications/recipients/{number}").json()["recipients"] == []
    assert client.post("/api/notifications/recipients/none/test").status_code == 400


@pytest.mark.parametrize("url", [
    "ntfy://topic,mailto://a:b@evil.example?to=x@y.z", "ntfy://topic syslog://",
    "ntfy://topic\u00a0syslog://", "ntfy://topic?x=1;pgpkey=/etc/passwd",
    "mailtos://u:p@x.com?pgp=encrypt&pgppub=/etc/passwd", "mailtos://u:p@x.com?pgpprv=/k",
    "mailtos://u:p@x.com?%20pgppub=/k", "msteams://a/b/c?%74emplate=/k",
    "ntfy://topic?somethingnew=/etc/passwd"])
def test_only_one_allowed_service_with_known_settings(made, url):
    with pytest.raises(NotifyError):
        person(made[0], kind="service", address=url)


@pytest.mark.parametrize("url", [
    "ntfy://topic?priority=high", "json://host/path?+X-Header=1",
    "mailtos://u:p@example.com?to=a@b.com&from=Forge"])
def test_ordinary_service_settings_still_work(made, url):
    assert person(made[0], kind="service", address=url)
