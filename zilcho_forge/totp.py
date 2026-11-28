"""Two-step codes: the 6-digit codes of authenticator apps (RFC 6238) and backup codes."""
import base64
import hashlib
import hmac
import io
import secrets
import struct
from urllib.parse import quote

import segno

from .passwords import ALPHABET

STEP_S = 30
ISSUER = "Zilcho Forge"
BACKUP_CODES = 8


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _at_step(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[at:at + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def code_at(secret: str, when: float) -> str:
    return _at_step(secret, int(when // STEP_S))


def matching_step(secret: str, code: str, now: float) -> int | None:
    """The time step this code belongs to (now, or one either side), else None."""
    code = "".join(code.split())
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    here = int(now // STEP_S)
    for step in (here, here - 1, here + 1):
        if step >= 0 and hmac.compare_digest(_at_step(secret, step), code):
            return step
    return None


def uri(secret: str, username: str) -> str:
    return (f"otpauth://totp/{quote(ISSUER)}:{quote(username)}"
            f"?secret={secret}&issuer={quote(ISSUER)}")


def qr_svg(text: str) -> str:
    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=5, border=4, dark="#000",
                                     light="#fff", xmldecl=False, svgns=True)
    return out.getvalue().decode("utf-8").strip()


def new_backup_codes() -> list[str]:
    def part() -> str:
        return "".join(secrets.choice(ALPHABET) for _ in range(5))

    return [f"{part()}-{part()}" for _ in range(BACKUP_CODES)]
