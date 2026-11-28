"""Notifications: who is told what, and sending it by email or through another service.

Passwords and service addresses are kept in the app database. They are never returned by the
web interface and never logged, so no error here passes on the original wording.
"""
import json
import logging
import smtplib
import ssl
import threading
import time
import uuid
from email.message import EmailMessage
from urllib.parse import unquote, urlsplit

import apprise

from .db import Database

log = logging.getLogger(__name__)
# the library's own messages can name addresses and tokens
logging.getLogger("apprise").disabled = True
logging.getLogger("apprise").propagate = False
logging.getLogger("apprise").setLevel(logging.CRITICAL + 1)

EVENTS = ("ready", "failed", "finished", "space", "connection")
# only services reached over the network: nothing that runs programs or writes files here
SCHEMES = ("discord", "tgram", "ntfy", "ntfys", "pover", "gotify", "gotifys", "slack",
           "matrix", "matrixs", "mailtos", "json", "jsons", "twilio", "vonage", "msteams",
           "signal", "signals", "pbul", "join", "hassio", "hassios")
# the address settings accepted; others are refused because some read files on this server
_SETTINGS = {"auth", "avatar", "batch", "bcc", "cc", "channel", "delay", "footer", "format",
             "from", "image", "mode", "name", "overflow", "priority", "reply", "silent",
             "smtp", "sound", "tags", "thread", "title", "to", "token", "topic", "tts",
             "user", "verify", "version", "cto", "rto"}
RETRY_S = (60, 300, 900)
MAX_RECIPIENTS = 20
SENT = "The last message was sent."
NOT_SENT = "The last message could not be sent."
_FAILED = "The message could not be sent."
_META_EMAIL, _META_PEOPLE = "notify_email", "notify_recipients"
_DEFAULTS = {"host": "smtp.gmail.com", "port": 587, "username": "", "password": "", "from": ""}


class NotifyError(Exception):
    """A plain-words reason shown to the user; never carries a secret."""


def send_mail(config: dict, to: str, title: str, body: str) -> None:
    """Send one email, always over an encrypted connection."""
    message = EmailMessage()
    message["From"] = config["from"] or config["username"]
    message["To"] = to
    message["Subject"] = title
    message.set_content(body)
    try:
        context = ssl.create_default_context()
        implicit = config["port"] == 465
        server = (smtplib.SMTP_SSL(config["host"], config["port"], timeout=20, context=context)
                  if implicit else
                  smtplib.SMTP(config["host"], config["port"], timeout=20))
        with server:
            if not implicit:
                server.starttls(context=context)  # raises rather than carry on in the open
            if config["username"]:
                server.login(config["username"], config["password"])
            server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        raise NotifyError("The mail server did not accept the username or password.") from None
    except smtplib.SMTPNotSupportedError:
        raise NotifyError("The mail server does not offer an encrypted connection or sign-in "
                          "on that port.") from None
    except smtplib.SMTPRecipientsRefused:
        raise NotifyError("The mail server refused that address.") from None
    except ssl.SSLError:
        raise NotifyError("The mail server's security certificate was not accepted.") from None
    except smtplib.SMTPException:
        raise NotifyError(_FAILED) from None
    except (OSError, ValueError):
        raise NotifyError("The mail server could not be reached.") from None


def _asset() -> apprise.AppriseAsset:
    return apprise.AppriseAsset(plugin_paths=None, storage_mode="memory", secure_logging=True,
                                allow_templates=False, service_timeout=20)


def send_service(url: str, title: str, body: str) -> None:
    sender = apprise.Apprise(asset=_asset())
    if not sender.add(url) or len(sender) != 1:
        raise NotifyError("That service address is not valid.")
    if not sender.notify(title=title, body=body):
        raise NotifyError("That service did not accept the message.")


def _plain(text, limit: int, what: str) -> str:
    text = str(text or "")
    if len(text) > limit or (text and not text.isprintable()):
        raise NotifyError(f"{what} is not valid.")
    return text.strip()


def email_address(text) -> str:
    address = _plain(text, 200, "That email address")
    name, at, domain = address.partition("@")
    if (not at or not name or not domain or "@" in domain
            or any(c in address for c in " ,;<>\"")):
        raise NotifyError("Enter one email address, for example name@example.com.")
    return address


def service_address(text) -> str:
    url = _plain(text, 600, "That service address")
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        settings = [unquote(s.partition("=")[0]) for s in parts.query.split("&") if s]
    except ValueError:
        raise NotifyError("That service address is not valid.") from None
    if any(c.isspace() or c == "," for c in url):  # the library would read several
        raise NotifyError("Enter one service address, with no spaces or commas.")
    # "+", "-" and ":" start the extra fields of a json address
    unknown = [k for k in settings
               if not k.startswith(("+", "-", ":")) and k.lower() not in _SETTINGS]
    if scheme not in SCHEMES or unknown or ";" in parts.query:
        raise NotifyError("That kind of service address is not supported.")
    try:
        found = apprise.Apprise.instantiate(url, asset=_asset())
    except Exception:
        found = None
    if found is None:
        raise NotifyError("That service address is not valid.")
    return url


class Notifier:
    def __init__(self, db: Database, send_mail=send_mail, send_service=send_service,
                 clock=time.time, accounts=lambda: []):
        self._db = db
        self._accounts = accounts  # people with an account who asked for alerts
        self._mail = send_mail
        self._service = send_service
        self._clock = clock
        self._lock = threading.RLock()       # the saved settings
        self._sending = threading.Lock()     # one round of sending at a time
        self._stop = threading.Event()

    # ---- settings ----------------------------------------------------------
    def _load(self, key: str, empty):
        try:
            data = json.loads(self._db.get_meta(key) or "null")
        except ValueError:
            data = None
        return data if isinstance(data, type(empty)) else empty

    def _email(self) -> dict:
        return {**_DEFAULTS, **self._load(_META_EMAIL, {})}

    def _people(self) -> list[dict]:
        return self._load(_META_PEOPLE, [])

    def settings(self) -> dict:
        """Everything the screen may know."""
        email = self._email()
        people = []
        for p in self._people():
            service = p["kind"] == "service"
            people.append({"id": p["id"], "name": p["name"], "kind": p["kind"],
                           "email": "" if service else p["address"],
                           "service_label": urlsplit(p["address"]).scheme if service else "",
                           "enabled": p["enabled"], "events": p["events"],
                           "last_result": p.get("last_result", "")})
        return {"email": {"host": email["host"], "port": email["port"],
                          "username": email["username"], "from": email["from"],
                          "has_password": bool(email["password"])},
                "recipients": people}

    def save_email(self, host: str, port: int, username: str, password: str | None,
                   sender: str) -> None:
        host = _plain(host, 200, "That mail server") or _DEFAULTS["host"]
        username = _plain(username, 200, "That username")
        password = _plain(password, 200, "That password")
        sender = email_address(sender) if (sender or "").strip() else ""
        if " " in host or not isinstance(port, int) or not 1 <= port <= 65535:
            raise NotifyError("That mail server or port is not valid.")
        with self._lock:
            old = self._email()
            if not password and old["host"] == host and old["username"] == username:
                password = old["password"]  # never sent anywhere new without being typed
            self._db.set_meta(_META_EMAIL, json.dumps(
                {"host": host, "port": port, "username": username, "password": password,
                 "from": sender}))

    def save_recipient(self, data: dict) -> str:
        name = _plain(data.get("name"), 60, "That name")
        kind = data.get("kind")
        events = [e for e in EVENTS if e in (data.get("events") or [])]
        if not name:
            raise NotifyError("Give this person or service a name.")
        if kind not in ("email", "service"):
            raise NotifyError("Choose email or another service.")
        with self._lock:
            people = self._people()
            old = next((p for p in people if p["id"] == data.get("id")), None)
            address = str(data.get("address") or "").strip()
            if not address and old and old["kind"] == kind:
                address = old["address"]
            else:
                address = (email_address(address) if kind == "email"
                           else service_address(address))
            person = {"id": old["id"] if old else uuid.uuid4().hex[:10], "name": name,
                      "kind": kind, "address": address,
                      "enabled": data.get("enabled") is True, "events": events,
                      "last_result": (old or {}).get("last_result", "")}
            if old:
                people[people.index(old)] = person
            elif len(people) >= MAX_RECIPIENTS:
                raise NotifyError(f"At most {MAX_RECIPIENTS} people or services can be saved.")
            else:
                people.append(person)
            self._db.set_meta(_META_PEOPLE, json.dumps(people))
            if not person["enabled"]:
                self._db.drop_outbox(person["id"])
            return person["id"]

    def remove(self, number: str) -> None:
        with self._lock:
            people = [p for p in self._people() if p["id"] != number]
            self._db.set_meta(_META_PEOPLE, json.dumps(people))
            self._db.drop_outbox(number)

    def _everyone(self) -> list[dict]:
        return [*self._people(), *self._accounts()]

    def _person(self, number: str) -> dict | None:
        return next((p for p in self._everyone() if p["id"] == number), None)

    def email_ready(self) -> bool:
        config = self._email()
        return "@" in (config["from"] or config["username"])

    def send_now(self, kind: str, address: str, title: str, body: str) -> None:
        """Send one message at once and never save it (it may carry a password or a link).
        Raises NotifyError with a plain reason."""
        self._send({"kind": kind, "address": address}, title, body)

    def _note(self, number: str, result: str) -> None:
        with self._lock:
            people = self._people()
            for p in people:
                if p["id"] == number:
                    p["last_result"] = result
            self._db.set_meta(_META_PEOPLE, json.dumps(people))

    # ---- sending -----------------------------------------------------------
    def _send(self, person: dict, title: str, body: str) -> None:
        try:
            if person["kind"] == "email":
                self._mail(self._email(), person["address"], title, body)
            else:
                self._service(person["address"], title, body)
        except NotifyError:
            raise
        except Exception as e:  # the original may quote an address or password
            log.warning("a notification failed (%s)", type(e).__name__)
            raise NotifyError(_FAILED) from None

    def test(self, number: str) -> str:
        person = self._person(number)
        if person is None:
            raise NotifyError("Save it first, then send a test.")
        self._send(person, "Zilcho Forge test", "Notifications from Zilcho Forge are working.")
        self._note(number, SENT)
        return "Test message sent."

    def test_email(self) -> str:
        config = self._email()
        to = config["from"] or config["username"]
        if "@" not in to:
            raise NotifyError("Save your email address first.")
        self._send({"kind": "email", "address": to}, "Zilcho Forge test",
                   "Email from Zilcho Forge is working.")
        return f"Test message sent to {to}."

    def publish(self, event: str, title: str, body: str) -> None:
        """Put a message in line for everyone who wants this kind. Never raises."""
        try:
            with self._lock:
                for p in self._everyone():
                    if p["enabled"] and event in p["events"]:
                        self._db.add_outbox(p["id"], title, body, self._clock())
        except Exception:
            log.exception("could not queue a notification")

    def deliver_due(self) -> None:
        with self._sending:
            for row in self._db.due_outbox(self._clock()):
                person = self._person(row["recipient"])
                if person is None or not person["enabled"]:
                    self._db.delete_outbox(row["id"])
                    continue
                try:
                    self._send(person, row["title"], row["body"])
                except NotifyError as e:
                    tries = row["tries"]
                    if tries < len(RETRY_S):
                        self._db.retry_outbox(row["id"], tries + 1,
                                              self._clock() + RETRY_S[tries])
                    else:
                        self._db.delete_outbox(row["id"])
                    reason = "" if str(e) == _FAILED else f" {e}"
                    self._note(person["id"], NOT_SENT + reason)
                else:
                    self._db.delete_outbox(row["id"])
                    self._note(person["id"], SENT)

    def start(self) -> None:
        self._stop.clear()
        threading.Thread(target=self._loop, daemon=True, name="forge-notify").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(5):
            try:
                self.deliver_due()
            except Exception:
                log.exception("could not send notifications")
