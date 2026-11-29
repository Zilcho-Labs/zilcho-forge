"""Decides, before any request runs, who may make it.

Anything not listed here is for admins only, so a new route is closed until someone chooses
otherwise.
"""
import re
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .accounts import ADMINS_ONLY, AuthError, User

COOKIE = "forge_session"
DEVICE_COOKIE = "forge_device"
SUPER_ONLY = "Only the super admin can change this, because password links depend on it."
SIGN_IN = "Sign in to continue."
CHOOSE = "Choose a new password to continue."
OTHER_SITE = "That request came from another website."

_OPEN = """
GET /api/health
GET /api/auth/state
POST /api/auth/(setup|sign-in|code|sign-out|forgot|reset)
"""

_USER = r"""
(GET|PUT) /api/me
POST /api/me/(password|sign-out-others)
POST /api/me/codes/(start|confirm|off|backup)
GET /api/(settings|hardware|preferences|folders|stats|queue|history|savings|about)
GET /api/(health-report|damage-check|audio-check|scan|defaults|review|subs|connections|samples)
GET /api/now-watching
POST /api/(scan|queue|samples)
POST /api/queue/(preview|tracks|remove|retry)
POST /api/queue/\d+/cancel
(POST|DELETE) /api/review/\d+/compare
POST /api/review/\d+/clip
GET /api/review/\d+/compare/\d+/[\w.-]+
POST /api/samples/\d+/(cancel|clip)
DELETE /api/samples/\d+
GET /api/samples/\d+/compare/\d+/[\w.-]+
"""


def _rules(text: str) -> list[tuple[re.Pattern, re.Pattern]]:
    out = []
    for line in text.split("\n"):
        if line:
            method, path = line.split(" ")
            out.append((re.compile(method), re.compile(path, re.ASCII)))
    return out


_LEVELS = (("open", _rules(_OPEN)), ("user", _rules(_USER)))


def level_for(method: str, path: str) -> str:
    """"open", "user" or "admin"."""
    for level, rules in _LEVELS:
        if any(m.fullmatch(method) and p.fullmatch(path) for m, p in rules):
            return level
    return "admin"


def token_of(request: Request) -> str:
    return request.cookies.get(COOKIE, "")


def require_super(request: Request) -> None:
    """For the settings that decide where password links go: another admin could use them
    to take over the super admin."""
    if request.state.user.role != "super":
        raise AuthError(SUPER_ONLY, 403)


def authenticate(request: Request) -> User | None:
    return request.app.state.accounts.user_for(token_of(request))


def client_address(request: Request) -> str:
    # set by Cloudflare, which replaces anything a visitor sends
    given = request.headers.get("cf-connecting-ip", "").strip()[:64]
    return given or (request.client.host if request.client else "unknown")


def is_https(request: Request) -> bool:
    ahead = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return (ahead or request.url.scheme) == "https"


def _same_site(request: Request) -> bool:
    """False when a browser says another website is asking for a change."""
    site = request.headers.get("sec-fetch-site", "")
    if site in ("same-origin", "none"):
        return True
    origin = request.headers.get("origin")
    if origin is None:
        return not site  # not a browser
    try:
        found = urlsplit(origin).netloc.lower()
        saved = urlsplit(request.app.state.db.get_meta("web_address") or "").netloc.lower()
    except ValueError:
        return False
    return bool(found) and found in (request.headers.get("host", "").lower(), saved)


def _refuse(status: int, detail: str, reason: str = "") -> JSONResponse:
    body = {"detail": detail, **({"reason": reason} if reason else {})}
    return JSONResponse(body, status_code=status)


def _check(request: Request) -> JSONResponse | None:
    path = request.scope["path"]
    method = request.method
    if method not in ("GET", "HEAD", "OPTIONS") and not _same_site(request):
        return _refuse(403, OTHER_SITE)
    level = level_for(method, path)
    if level == "open":
        return None
    user = authenticate(request)
    if user is None:
        reason = "setup" if request.app.state.accounts.setup_needed() else "signed-out"
        return _refuse(401, SIGN_IN, reason)
    if user.must_change and (method, path) != ("POST", "/api/me/password"):
        return _refuse(403, CHOOSE, "change-password")
    if level == "admin" and not user.is_admin:
        return _refuse(403, ADMINS_ONLY)
    request.state.user = user
    return None


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def _guard(request: Request, call_next):
        api = request.scope["path"].lower().startswith("/api")
        response = (_check(request) if api else None) or await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if api and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response
