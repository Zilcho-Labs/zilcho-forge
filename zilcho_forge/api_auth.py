"""Requests for setup, signing in, a person's own account, and managing people."""
import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import guard, totp
from .accounts import PENDING_S, SESSION_S, User
from .notify import NotifyError

log = logging.getLogger(__name__)

_META_ADDRESS = "web_address"
DEVICE_S = 365 * 86400
SENT_ALIKE = "If that account exists and has an address, a link is on its way."
_BAD_ADDRESS = "Enter a web address such as https://forge.example.com."


def _text(limit: int = 200):
    return Field(default="", max_length=limit)


class SetupRequest(BaseModel):
    code: str = _text()
    username: str = _text()
    password: str = _text(1000)
    email: str = _text()


class SignInRequest(BaseModel):
    username: str = _text()
    password: str = _text(1000)


class CodeRequest(BaseModel):
    code: str = _text()


class PasswordRequest(BaseModel):
    current: str = _text(1000)
    new: str = _text(1000)


class ConfirmRequest(BaseModel):
    password: str = _text(1000)


class ForgotRequest(BaseModel):
    who: str = _text()


class ResetRequest(BaseModel):
    token: str = _text()
    password: str = _text(1000)


class ProfileRequest(BaseModel):
    name: str = _text()
    email: str = _text()
    events: list[str] = Field(default_factory=list, max_length=20)
    password: str = _text(1000)


class NewPersonRequest(BaseModel):
    username: str = _text()
    name: str = _text()
    role: str = _text(20)
    email: str = _text()
    message_address: str = _text(600)
    show: bool = False  # show the temporary password to the admin instead of sending it


class PersonRequest(BaseModel):
    name: str = _text()
    role: str = _text(20)
    enabled: bool = True
    email: str = _text()
    message_address: str | None = Field(default=None, max_length=600)  # None keeps it
    password: str = _text(1000)  # your own, to change your own contact details


class ResetPersonRequest(BaseModel):
    show: bool = False
    drop_codes: bool = False


class AddressRequest(BaseModel):
    address: str = _text(300)


def clean_address(text: str) -> str:
    """The address people use to open Forge, or "" to forget it."""
    text = text.strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
        parts.port  # raises for a port that is not a number
    except ValueError:
        raise HTTPException(400, _BAD_ADDRESS) from None
    if (parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc
            or "?" in text or "#" in text or not text.isprintable()
            or any(c.isspace() for c in text)):
        raise HTTPException(400, _BAD_ADDRESS)
    return text.rstrip("/")


def person_dict(user: User) -> dict:
    return {"id": user.id, "username": user.username, "name": user.name, "role": user.role,
            "enabled": user.enabled, "email": user.email, "totp_on": user.totp_on,
            "must_change": user.must_change, "last_sign_in": user.last_sign_in,
            # a service address holds secrets: only its kind is ever sent back
            "message_kind": urlsplit(user.message_address).scheme}


def user_dict(user: User) -> dict:
    return {"id": user.id, "username": user.username, "name": user.name, "role": user.role,
            "email": user.email, "events": list(user.events), "totp_on": user.totp_on,
            "must_change": user.must_change, "last_sign_in": user.last_sign_in,
            "has_message_address": bool(user.message_address)}


def build_auth_router(state) -> APIRouter:
    router = APIRouter(prefix="/api")

    def accounts():
        return state.accounts

    def web_address() -> str:
        return state.db.get_meta(_META_ADDRESS) or ""

    def forgot_ready() -> bool:
        return bool(web_address()) and state.notify.email_ready()

    def send_to(user: User, title: str, body: str) -> str:
        """Send at once, to the email first. Returns "" when sent, else the plain reason."""
        why = "No email or message address is saved for this person."
        ways = []
        if user.email:
            if state.notify.email_ready():
                ways.append(("email", user.email))
            else:
                why = "Email is not set up yet."
        if user.message_address:
            ways.append(("service", user.message_address))
        for kind, address in ways:
            try:
                state.notify.send_now(kind, address, title, body)
                return ""
            except NotifyError as e:
                why = str(e)
        return why

    def hand_over(user: User, temp: str, show: bool) -> dict:
        """Send a temporary password, or give it to the admin when that is not possible."""
        why = ""
        if not show:
            body = (f"Username: {user.username}\nTemporary password: {temp}\n"
                    "It lasts 72 hours. Forge asks you to choose your own when you sign in.")
            if web_address():
                body += f"\nSign in at {web_address()}/signin"
            why = send_to(user, "Zilcho Forge: your temporary password", body)
            if not why:
                return {"sent": True, "person": person_dict(user)}
        return {"sent": False, "password": temp, "why": why, "person": person_dict(user)}

    def send_link(who: str) -> None:
        try:
            if not forgot_ready():
                return
            found = accounts().reset_link(who)
            if found is None:
                return
            user, token = found
            why = send_to(user, "Zilcho Forge: choose a new password",
                          "Someone asked to reset the password for "
                          f"{user.username}. Open this link within an hour:\n"
                          f"{web_address()}/signin#reset={token}\n"
                          "If it was not you, ignore this message.")
            if why:
                log.warning("a password link for %r was not sent: %s", user.username, why)
        except Exception as e:  # the message may quote an address or the link
            log.warning("a password link could not be sent (%s)", type(e).__name__)

    def signed(request: Request, body: dict, token: str, seconds: int = SESSION_S):
        response = JSONResponse(body)
        response.set_cookie(guard.COOKIE, token, max_age=seconds, path="/", httponly=True,
                            samesite="lax", secure=guard.is_https(request))
        return response

    def remember(request: Request, response, user_id: int):
        """Mark this browser as one this person has used (it signs nobody in)."""
        response.set_cookie(guard.DEVICE_COOKIE, accounts().device_proof(user_id),
                            max_age=DEVICE_S, path="/", httponly=True, samesite="lax",
                            secure=guard.is_https(request))
        return response

    def device(request: Request) -> str:
        return request.cookies.get(guard.DEVICE_COOKIE, "")[:200]

    def entered(request: Request, body: dict, token: str):
        """A completed sign-in: the session, and the mark on this browser."""
        user = accounts().user_for(token)
        return remember(request, signed(request, body, token), user.id)

    # ---- signed out --------------------------------------------------------
    @router.get("/auth/state")
    def auth_state(request: Request):
        needed = accounts().setup_needed()
        if needed:
            accounts().setup_code()  # makes sure there is a code to read
        user = guard.authenticate(request)
        body = {"setup_needed": needed, "signed_in": user is not None,
                "user": user_dict(user) if user else None,
                "must_change": bool(user and user.must_change),
                "forgot_available": forgot_ready()}
        token = guard.token_of(request)
        if user is None or not token:
            return body
        return signed(request, body, token)  # 30 days from the last use

    @router.post("/auth/setup")
    def setup(body: SetupRequest, request: Request):
        token = accounts().create_super(body.code, body.username, body.password, body.email)
        return entered(request, {"ok": True}, token)

    @router.post("/auth/sign-in")
    def sign_in(body: SignInRequest, request: Request):
        token, needs_code = accounts().sign_in(body.username, body.password,
                                               guard.client_address(request), device(request))
        if needs_code:
            return signed(request, {"needs_code": True, "must_change": False}, token, PENDING_S)
        user = accounts().user_for(token)
        return entered(request, {"needs_code": False, "must_change": user.must_change}, token)

    @router.post("/auth/code")
    def code(body: CodeRequest, request: Request):
        token = accounts().finish_code(guard.token_of(request), body.code,
                                       guard.client_address(request), device(request))
        user = accounts().user_for(token)
        return entered(request, {"must_change": user.must_change}, token)

    @router.post("/auth/sign-out")
    def sign_out(request: Request):
        accounts().sign_out(guard.token_of(request))
        response = JSONResponse({"ok": True})
        response.delete_cookie(guard.COOKIE, path="/")
        return response

    @router.post("/auth/forgot")
    def forgot(body: ForgotRequest, later: BackgroundTasks) -> dict:
        later.add_task(send_link, body.who)  # after the reply, which is always the same
        return {"message": SENT_ALIKE}

    @router.post("/auth/reset")
    def reset(body: ResetRequest) -> dict:
        accounts().use_reset_link(body.token, body.password)
        return {"ok": True}

    # ---- own account -------------------------------------------------------
    @router.get("/me")
    def me(request: Request) -> dict:
        return user_dict(request.state.user)

    @router.put("/me")
    def save_me(body: ProfileRequest, request: Request) -> dict:
        return user_dict(accounts().save_profile(
            request.state.user, body.password, body.name, body.email, body.events))

    @router.post("/me/password")
    def password(body: PasswordRequest, request: Request):
        accounts().change_password(request.state.user, body.current, body.new,
                                   guard.token_of(request))
        return remember(request, JSONResponse({"ok": True}), request.state.user.id)

    @router.post("/me/sign-out-others")
    def sign_out_others(request: Request) -> dict:
        accounts().sign_out_others(request.state.user, guard.token_of(request))
        return {"ok": True}

    @router.post("/me/codes/start")
    def codes_start(body: ConfirmRequest, request: Request) -> dict:
        user = request.state.user
        secret = accounts().start_codes(user, body.password)
        return {"secret": secret, "qr": totp.qr_svg(totp.uri(secret, user.username))}

    @router.post("/me/codes/confirm")
    def codes_confirm(body: CodeRequest, request: Request) -> dict:
        return {"backup": accounts().confirm_codes(request.state.user, body.code,
                                                   guard.token_of(request))}

    @router.post("/me/codes/off")
    def codes_off(body: ConfirmRequest, request: Request) -> dict:
        accounts().stop_codes(request.state.user, body.password)
        return {"ok": True}

    @router.post("/me/codes/backup")
    def codes_backup(body: ConfirmRequest, request: Request) -> dict:
        return {"backup": accounts().new_backup(request.state.user, body.password)}

    # ---- people (admins) ----------------------------------------------------
    @router.get("/people")
    def people() -> dict:
        return {"people": [person_dict(p) for p in accounts().people()]}

    @router.post("/people")
    def add_person(body: NewPersonRequest, request: Request) -> dict:
        user, temp = accounts().add(request.state.user, body.username, body.name, body.role,
                                    body.email, body.message_address)
        return hand_over(user, temp, body.show)

    @router.put("/people/{user_id}")
    def edit_person(user_id: int, body: PersonRequest, request: Request) -> dict:
        return person_dict(accounts().edit(
            request.state.user, user_id, body.name, body.role, body.enabled, body.email,
            body.message_address, body.password))

    @router.delete("/people/{user_id}")
    def remove_person(user_id: int, request: Request) -> dict:
        accounts().remove(request.state.user, user_id)
        return {"ok": True}

    @router.post("/people/{user_id}/reset")
    def reset_person(user_id: int, body: ResetPersonRequest, request: Request) -> dict:
        user, temp = accounts().reset(request.state.user, user_id, body.drop_codes)
        return hand_over(user, temp, body.show)

    @router.get("/address")
    def get_address() -> dict:
        return {"address": web_address()}

    @router.put("/address")
    def put_address(body: AddressRequest, request: Request) -> dict:
        guard.require_super(request)
        state.db.set_meta(_META_ADDRESS, clean_address(body.address))
        return get_address()

    return router
