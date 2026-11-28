"""People who can sign in: setup, passwords, sign-ins, two-step codes and reset links.

Nothing here ever stores or logs a password, token or code in a readable form, except the
one-time setup code, which is meant to be read from the server.
"""
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import passwords, totp
from .db import Database
from .notify import EVENTS, NotifyError, email_address, service_address

log = logging.getLogger(__name__)

SESSION_S = 30 * 86400
PENDING_S = 300             # time to type a two-step code
TEMP_S = 72 * 3600
LINK_S = 3600
LINKS_AN_HOUR = 3
LOCK_S = 900
ADDRESS_TRIES, ACCOUNT_TRIES = 5, 20
ADDRESS_ALL_TRIES = 30      # from one address, whatever the username
AT_ONCE = 8                 # signed-out password checks allowed at the same moment
USER_EVENTS = ("ready", "failed", "finished")

WRONG = "That username or password is not right."
HELD = "Too many wrong tries. Wait 15 minutes and try again."
BUSY = "Forge is busy checking other sign-ins. Try again in a moment."
NOT_CURRENT = "Your current password is not right."
BAD_CODE = "That code is not right."
AGAIN = "Sign in again."
DEAD_LINK = "That link no longer works. Ask for a new one."
ADMINS_ONLY = "Only an admin can do that."
SUPER_ONLY = "Only the super admin can change their own account."

_USERNAME = re.compile(r"[A-Za-z0-9._-]{3,32}\Z")
_META_SETUP = "setup_code"
_META_DEVICE = "device_secret"
_SETUP_FILE = "setup-code.txt"


class AuthError(Exception):
    """A plain-words reason shown to the user."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class User:
    id: int
    username: str
    name: str
    role: str                # "user", "admin" or "super"
    enabled: bool = True
    email: str = ""
    message_address: str = ""
    must_change: bool = False
    totp_on: bool = False
    events: tuple[str, ...] = ()
    last_sign_in: float | None = None

    @property
    def is_admin(self) -> bool:
        return self.role in ("admin", "super")


def _words(text: str) -> list[str]:
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return []
    return [w for w in data if isinstance(w, str)] if isinstance(data, list) else []


def _user(row: dict) -> User:
    return User(id=row["id"], username=row["username"], name=row["name"], role=row["role"],
                enabled=bool(row["enabled"]), email=row["email"],
                message_address=row["message_address"], must_change=bool(row["must_change"]),
                totp_on=bool(row["totp_on"]), events=tuple(_words(row["events"])),
                last_sign_in=row["last_sign_in"])


def _hashed(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def _plain_code(code: str) -> str:
    return "".join(code.split()).replace("-", "").lower()


def _name(text: str) -> str:
    text = (text or "").strip()
    if not 1 <= len(text) <= 60 or not text.isprintable():
        raise AuthError("Enter a name of up to 60 characters.")
    return text


def _contact(check, text: str) -> str:
    if not (text or "").strip():
        return ""
    try:
        return check(text)
    except NotifyError as e:
        raise AuthError(str(e)) from None


class Accounts:
    def __init__(self, db: Database, config_dir: Path, clock=time.time):
        self._db = db
        self._dir = Path(config_dir)
        self._clock = clock
        self._lock = threading.RLock()   # changes to accounts, and counting tries
        self._told_code = False
        self._gate = threading.BoundedSemaphore(AT_ONCE)
        self._nobody = passwords.hash_password(secrets.token_urlsafe(24))

    # ---- first start -------------------------------------------------------
    def setup_needed(self) -> bool:
        return not any(r["role"] == "super" for r in self._db.users())

    def setup_code(self) -> str:
        """The one-time code that proves access to the server; made once, and written to the
        log and to a file in the settings folder."""
        with self._lock:
            code = self._db.get_meta(_META_SETUP)
            if not code:
                code = passwords.temporary()
                self._db.set_meta(_META_SETUP, code)
            target = self._dir / _SETUP_FILE
            try:
                if not target.is_file():
                    self._dir.mkdir(parents=True, exist_ok=True)
                    target.write_text(code + "\n", encoding="utf-8")
            except OSError:
                log.warning("could not write %s; use the code in this log", target)
            if not self._told_code:
                self._told_code = True
                log.warning("No super admin yet. Setup code: %s", code)
            return code

    def create_super(self, code: str, username: str, password: str, email: str = "") -> str:
        with self._lock:
            if not self.setup_needed():
                raise AuthError("Setup is already done.", 409)
            wanted = (self._db.get_meta(_META_SETUP) or "").strip().lower()
            given = (code or "").strip().lower()
            if not wanted or not hmac.compare_digest(given.encode(), wanted.encode()):
                log.warning("a wrong setup code was tried")
                raise AuthError("That setup code is not right.", 403)
            username = self._new_username(username)
            self._acceptable(password, username)
            number = self._db.add_user(
                username=username, name=username, role="super",
                email=_contact(email_address, email),
                password=passwords.hash_password(password), created_at=self._clock())
            self._db.set_meta(_META_SETUP, "")
            try:
                (self._dir / _SETUP_FILE).unlink(missing_ok=True)
            except OSError:
                log.warning("could not remove the setup code file")
            log.info("added the super admin %r", username)
            return self._open_session(number)

    # ---- helpers ------------------------------------------------------------
    @staticmethod
    def _new_username(username: str) -> str:
        username = (username or "").strip()
        if not _USERNAME.match(username):
            raise AuthError("A username is 3 to 32 letters, numbers, dots, dashes or "
                            "underscores.")
        return username

    @staticmethod
    def _acceptable(password: str, username: str) -> None:
        problem = passwords.problem(password or "", username)
        if problem:
            raise AuthError(problem)

    def _row(self, number: int) -> dict:
        row = self._db.user(number)
        if row is None:
            raise AuthError("That person was not found.", 404)
        return row

    def get(self, number: int) -> User:
        return _user(self._row(number))

    def _try(self, account: str, address: str, known: bool = False) -> float:
        """Count a try before it is checked, so many at once cannot slip past the limit.
        `known`: from a device this person has used, which strangers' wrong tries do not
        hold up (its own wrong tries still do)."""
        with self._lock:
            now = self._clock()
            self._db.prune_failures(now - 3600)
            recent = self._db.failures(account, now - 3600)
            here = [f for f in recent if f["address"] == address and f["at"] > now - LOCK_S]
            everywhere = len(recent) >= ACCOUNT_TRIES and now - recent[-1]["at"] < LOCK_S
            if len(here) >= ADDRESS_TRIES or (everywhere and not known):
                log.warning("sign-in held after too many wrong tries: %r from %r",
                            account, address)
                raise AuthError(HELD, 429)
            self._db.add_failure(account, address, now)
            return now

    def _passed(self, account: str, address: str) -> None:
        self._db.clear_failures(account, address)

    # ---- known devices -------------------------------------------------------
    def _proof(self, row: dict) -> str:
        with self._lock:
            secret = self._db.get_meta(_META_DEVICE)
            if not secret:
                secret = secrets.token_hex(32)
                self._db.set_meta(_META_DEVICE, secret)
        # made from the stored password, so a new password ends every earlier proof
        mark = hmac.new(secret.encode(), f"{row['id']}|{row['password']}".encode(),
                        hashlib.sha256).hexdigest()
        return f"{row['id']}.{mark}"

    def device_proof(self, user_id: int) -> str:
        """Kept by a browser after a good sign-in. It signs nobody in."""
        return self._proof(self._row(user_id))

    def _known(self, row: dict | None, device: str) -> bool:
        return bool(row and device) and hmac.compare_digest(
            self._proof(row).encode(), device.encode("utf-8", "surrogatepass"))

    def _open_session(self, number: int, pending: bool = False) -> str:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        self._db.prune_sessions(now - SESSION_S, now - PENDING_S)
        self._db.add_session(_hashed(token), number, now, pending)
        if not pending:
            self._db.update_user(number, last_sign_in=now)
        return token

    def _confirm(self, number: int, password: str) -> dict:
        """The account's row, after its current password has been shown."""
        row = self._row(number)
        account = row["username"].casefold()
        self._try(account, "signed-in", known=True)  # they are signed in already
        if not passwords.verify_password(password or "", row["password"]):
            raise AuthError(NOT_CURRENT)
        self._passed(account, "signed-in")
        return row

    # ---- signing in and out ---------------------------------------------------
    def sign_in(self, username: str, password: str, address: str,
                device: str = "") -> tuple[str, bool]:
        """(token, needs_code). With two-step codes the token only allows entering one."""
        username = (username or "").strip()
        account = username.casefold()[:64]
        if not self._gate.acquire(blocking=False):
            raise AuthError(BUSY, 429)
        try:
            if self._db.failures_from(address, self._clock() - LOCK_S) >= ADDRESS_ALL_TRIES:
                log.warning("sign-in held after too many wrong tries from %r", address)
                raise AuthError(HELD, 429)
            row = self._db.user_by_name(username)
            counted = self._try(account, address, self._known(row, device))
            right = passwords.verify_password(password or "",
                                              row["password"] if row else self._nobody)
        finally:
            self._gate.release()
        expired = bool(row and row["must_change"] and row["temp_expires"]
                       and self._clock() > row["temp_expires"])
        if not (row and right and row["enabled"]) or expired:
            log.info("wrong sign-in for %r from %r", account, address)
            raise AuthError(WRONG, 401)
        if row["totp_on"]:
            # this try was right; earlier wrong ones stay counted until the code is right
            self._db.forget_failure(account, address, counted)
            return self._open_session(row["id"], pending=True), True
        self._passed(account, address)
        log.info("signed in: %r from %r", row["username"], address)
        return self._open_session(row["id"]), False

    def finish_code(self, token: str, code: str, address: str, device: str = "") -> str:
        found = self._db.session(_hashed(token or ""))
        if not found or not found["pending"] or self._clock() - found["created_at"] > PENDING_S:
            raise AuthError(AGAIN, 401)
        row = self._db.user(found["user_id"])
        if not row or not row["enabled"] or not row["totp_on"]:
            raise AuthError(AGAIN, 401)
        account = row["username"].casefold()
        self._try(account, address, self._known(row, device))
        with self._lock:
            row = self._row(row["id"])
            step = totp.matching_step(row["totp_secret"], code or "", self._clock())
            if step is not None and step > row["totp_step"]:
                self._db.update_user(row["id"], totp_step=step)
            else:
                left = _words(row["backup_codes"])
                given = _hashed(_plain_code(code or ""))
                if given not in left:
                    log.info("wrong two-step code for %r from %r", account, address)
                    raise AuthError(BAD_CODE, 401)
                left.remove(given)
                self._db.update_user(row["id"], backup_codes=json.dumps(left))
            self._db.delete_session(_hashed(token))
        self._passed(account, address)
        log.info("signed in: %r from %r", row["username"], address)
        return self._open_session(row["id"])

    def user_for(self, token: str) -> User | None:
        if not token:
            return None
        key = _hashed(token)
        found = self._db.session(key)
        if not found or found["pending"]:
            return None
        now = self._clock()
        if now - found["last_used"] > SESSION_S:
            self._db.delete_session(key)
            return None
        row = self._db.user(found["user_id"])
        if not row or not row["enabled"]:
            return None
        if now - found["last_used"] > 60:
            self._db.touch_session(key, now)
        return _user(row)

    def sign_out(self, token: str) -> None:
        self._db.delete_session(_hashed(token or ""))

    def sign_out_others(self, user: User, keep_token: str) -> None:
        self._db.delete_user_sessions(user.id, keep=_hashed(keep_token or ""))

    def change_password(self, user: User, current: str | None, new: str,
                        keep_token: str) -> None:
        row = self._row(user.id)
        if not row["must_change"]:
            row = self._confirm(user.id, current or "")
        self._acceptable(new, row["username"])
        if passwords.verify_password(new, row["password"]):
            raise AuthError("Choose a new password, different from the old one.")
        self._db.update_user(user.id, password=passwords.hash_password(new), must_change=0,
                             temp_expires=None)
        self._db.expire_reset_links(user.id)
        self.sign_out_others(user, keep_token)
        log.info("password changed: %r", row["username"])

    # ---- people ----------------------------------------------------------------
    def people(self) -> list[User]:
        return [_user(r) for r in self._db.users()]

    @staticmethod
    def _admin(actor: User) -> None:
        if not actor.is_admin:
            raise AuthError(ADMINS_ONLY, 403)

    def _temporary(self) -> tuple[str, dict]:
        temp = passwords.temporary()
        return temp, {"password": passwords.hash_password(temp), "must_change": 1,
                      "temp_expires": self._clock() + TEMP_S}

    def _save(self, number: int | None, fields: dict) -> int:
        """Add or change an account; a taken username or email is said in plain words."""
        try:
            if number is None:
                return self._db.add_user(**fields)
            self._db.update_user(number, **fields)
            return number
        except sqlite3.IntegrityError as e:
            what = "email" if "email" in str(e) else "username"
            raise AuthError(f"That {what} is already used by another account.", 409) from None

    def add(self, actor: User, username: str, name: str, role: str, email: str = "",
            message_address: str = "") -> tuple[User, str]:
        self._admin(actor)
        if role not in ("user", "admin"):
            raise AuthError("Choose user or admin.")
        with self._lock:
            username = self._new_username(username)
            temp, fields = self._temporary()
            number = self._save(None, {
                "username": username, "name": _name(name or username), "role": role,
                "email": _contact(email_address, email),
                "message_address": _contact(service_address, message_address),
                "created_at": self._clock(), **fields})
        log.info("added %s %r (by %r)", role, username, actor.username)
        return self.get(number), temp

    def edit(self, actor: User, user_id: int, name: str, role: str, enabled: bool,
             email: str, message_address: str | None, password: str = "") -> User:
        """`message_address`: None keeps it, "" removes it. Changing your own email or
        message address needs your `password`."""
        self._admin(actor)
        with self._lock:
            row = self._row(user_id)
            if row["role"] == "super" and actor.id != user_id:
                raise AuthError(SUPER_ONLY, 403)
            if actor.id == user_id and (role != row["role"] or not enabled):
                raise AuthError("You cannot change your own role or turn yourself off.")
            if role != row["role"] and role not in ("user", "admin"):
                raise AuthError("Choose user or admin.")
            fields = {"name": _name(name), "role": role, "enabled": int(bool(enabled)),
                      "email": _contact(email_address, email)}
            if message_address is not None:
                fields["message_address"] = _contact(service_address, message_address)
            moved = (fields["email"].casefold() != row["email"].casefold()
                     or fields.get("message_address", row["message_address"])
                     != row["message_address"])
            if moved and actor.id == user_id:
                self._confirm(user_id, password)
            self._save(user_id, fields)
            if role != row["role"] or not enabled:
                self._db.delete_user_sessions(user_id)
            if moved or not enabled:
                self._db.expire_reset_links(user_id)
        log.info("changed %r (role %s, %s) by %r", row["username"], role,
                 "on" if enabled else "off", actor.username)
        return self.get(user_id)

    def remove(self, actor: User, user_id: int) -> None:
        self._admin(actor)
        with self._lock:
            row = self._row(user_id)
            if row["role"] == "super":
                raise AuthError("The super admin cannot be removed.",
                                400 if actor.id == user_id else 403)
            if actor.id == user_id:
                raise AuthError("You cannot remove yourself.")
            self._db.delete_user(user_id)
        log.info("removed %r (by %r)", row["username"], actor.username)

    def reset(self, actor: User, user_id: int, drop_codes: bool = False) -> tuple[User, str]:
        self._admin(actor)
        with self._lock:
            row = self._row(user_id)
            if actor.id == user_id:
                raise AuthError("Use Change Password for your own account.")
            if row["role"] == "super":
                raise AuthError(SUPER_ONLY, 403)
            temp = self._new_temporary(row, drop_codes)
        log.info("password reset for %r (by %r)%s", row["username"], actor.username,
                 ", two-step codes off" if drop_codes else "")
        return self.get(user_id), temp

    def _new_temporary(self, row: dict, drop_codes: bool) -> str:
        temp, fields = self._temporary()
        if drop_codes:
            fields.update(totp_on=0, totp_secret="", totp_step=0, backup_codes="[]")
        self._db.update_user(row["id"], **fields)
        self._db.delete_user_sessions(row["id"])
        self._db.expire_reset_links(row["id"])
        self._db.clear_failures(row["username"].casefold())
        return temp

    def reset_super(self) -> tuple[str, str]:
        """For the console: a way back in when the super admin cannot sign in."""
        with self._lock:
            row = next((r for r in self._db.users() if r["role"] == "super"), None)
            if row is None:
                raise AuthError("There is no super admin yet. Open Forge to set one up.")
            self._db.update_user(row["id"], enabled=1)
            temp = self._new_temporary(row, drop_codes=True)
        log.warning("password reset for the super admin %r from the console", row["username"])
        return row["username"], temp

    # ---- own account ------------------------------------------------------------
    def save_profile(self, user: User, password: str, name: str, email: str,
                     events) -> User:
        row = self._row(user.id)
        email = _contact(email_address, email)
        moved = email.casefold() != row["email"].casefold()
        if moved:
            row = self._confirm(user.id, password)
        allowed = EVENTS if row["role"] != "user" else USER_EVENTS
        wanted = [e for e in allowed if e in (events or [])]
        self._save(user.id, {"name": _name(name), "email": email,
                             "events": json.dumps(wanted)})
        if moved:
            self._db.expire_reset_links(user.id)
            log.info("email changed: %r", row["username"])
        return self.get(user.id)

    def alert_entries(self) -> list[dict]:
        """Accounts that asked for alerts, in the shape the notifier sends to."""
        out = []
        for user in self.people():
            allowed = EVENTS if user.is_admin else USER_EVENTS
            events = [e for e in allowed if e in user.events]
            address = user.email or user.message_address
            if user.enabled and events and address:
                out.append({"id": f"user:{user.id}", "name": user.name,
                            "kind": "email" if user.email else "service", "address": address,
                            "enabled": True, "events": events})
        return out

    # ---- two-step codes -----------------------------------------------------------
    def start_codes(self, user: User, password: str) -> str:
        row = self._confirm(user.id, password)
        if row["totp_on"]:
            raise AuthError("Two-step codes are already on.")
        secret = totp.new_secret()
        self._db.update_user(user.id, totp_secret=secret, totp_step=0)
        return secret

    def _backup(self, number: int) -> list[str]:
        codes = totp.new_backup_codes()
        self._db.update_user(number, backup_codes=json.dumps(
            [_hashed(_plain_code(c)) for c in codes]))
        return codes

    def confirm_codes(self, user: User, code: str, keep_token: str) -> list[str]:
        with self._lock:
            row = self._row(user.id)
            if row["totp_on"] or not row["totp_secret"]:
                raise AuthError("Start setting up two-step codes again.")
            step = totp.matching_step(row["totp_secret"], code or "", self._clock())
            if step is None:
                raise AuthError(BAD_CODE)
            self._db.update_user(user.id, totp_on=1, totp_step=step)
            codes = self._backup(user.id)
        self.sign_out_others(user, keep_token)
        log.info("two-step codes on: %r", row["username"])
        return codes

    def stop_codes(self, user: User, password: str) -> None:
        row = self._confirm(user.id, password)
        self._db.update_user(user.id, totp_on=0, totp_secret="", totp_step=0,
                             backup_codes="[]")
        log.info("two-step codes off: %r", row["username"])

    def new_backup(self, user: User, password: str) -> list[str]:
        row = self._confirm(user.id, password)
        if not row["totp_on"]:
            raise AuthError("Two-step codes are off.")
        return self._backup(user.id)

    # ---- forgotten passwords ------------------------------------------------------
    def reset_link(self, who: str) -> tuple[User, str] | None:
        """(account, link token) for a username or email, or None. The caller's reply to the
        asker must be the same either way."""
        who = (who or "").strip()[:200]
        with self._lock:
            row = self._db.user_by_name(who) or self._db.user_by_email(who)
            if not row or not row["enabled"] or not (row["email"] or row["message_address"]):
                return None
            now = self._clock()
            if self._db.count_reset_links(row["id"], now - 3600) >= LINKS_AN_HOUR:
                return None
            token = secrets.token_urlsafe(32)
            self._db.expire_reset_links(row["id"])
            self._db.add_reset_link(_hashed(token), row["id"], now, now + LINK_S)
        log.info("password reset link asked for: %r", row["username"])
        return _user(row), token

    def use_reset_link(self, token: str, new: str) -> None:
        with self._lock:
            link = self._db.reset_link(_hashed(token or ""))
            row = self._db.user(link["user_id"]) if link else None
            if not link or not row or not row["enabled"] or self._clock() >= link["expires"]:
                raise AuthError(DEAD_LINK)
            self._acceptable(new, row["username"])
            self._db.update_user(row["id"], password=passwords.hash_password(new),
                                 must_change=0, temp_expires=None)
            self._db.delete_user_sessions(row["id"])
            self._db.expire_reset_links(row["id"])
            self._db.clear_failures(row["username"].casefold())
        log.info("password reset by link: %r", row["username"])
