"""Passwords: scrambled for storage, checked, and made up when one is temporary."""
import base64
import hashlib
import hmac
import secrets
import threading

MIN_LENGTH, MAX_LENGTH = 8, 200
RECOMMENDED_LENGTH, SUPER_STRONG_LENGTH = 12, 16
LOWER = "abcdefghjkmnpqrstuvwxyz"  # omits confusing letters/digits (i, l, o, 0, 1)
UPPER = "ABCDEFGHJKMNPQRSTUVWXYZ"
DIGITS = "23456789"
ALPHABET = LOWER + DIGITS          # lowercase alphabet used by two-step backup codes
_TEMP_ALPHABET = LOWER + UPPER + DIGITS
_N, _R, _P = 2 ** 14, 8, 1
_SLOTS = threading.BoundedSemaphore(4)  # each check uses 16 MB for a moment

_COMMON = frozenset("""
12345678 123456789 1234567890 12345678910 123456789a a123456789 123456789q 1q2w3e4r5t
1qaz2wsx 1qaz2wsx3edc qwerty qwertyuiop qwerty123 qwerty12345 qwerty123456 password password1
password12 password123 password1234 password12345 passw0rd passw0rd123 password!1
p@ssword1 p@ssw0rd1 iloveyou iloveyou123 iloveyou12 sunshine123 football123 baseball123
basketball1 princess123 superman123 welcome welcome1 welcome123 welcome1234 letmein letmein1 letmein1234
monkey12345 dragon12345 trustno1 trustno1234 admin admin123 admin12345 administrator adminadmin
changeme changeme123 qazwsxedcr 0987654321 1111111111 0000000000 1212121212 123123123123
abcdefghij abc1234567 aaaaaaaaaa asdfghjkl1 asdfghjkl; zxcvbnm123 q1w2e3r4t5 michael123
computer123 internet123 whatever123 liverpool123 charlie1234 passwordpassword zilchoforge
""".split())


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _scrypt(text: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _SLOTS:
        return hashlib.scrypt(text.encode("utf-8", "surrogatepass"), salt=salt, n=n, r=r, p=p,
                              maxmem=64 * 1024 * 1024, dklen=32)


def hash_password(text: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(_scrypt(text, salt, _N, _R, _P))}"


def verify_password(text: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, wanted = stored.split("$")
        if kind != "scrypt":
            return False
        found = _scrypt(text, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(found, base64.b64decode(wanted))
    except (ValueError, TypeError, OverflowError, MemoryError):
        return False


def _is_common(text: str) -> bool:
    folded = text.casefold().strip()
    if folded in _COMMON:
        return True
    no_sym = folded.rstrip("!@#$%^&*()-_=+")
    if no_sym and no_sym in _COMMON:
        return True
    stripped = folded.rstrip("!@#$%^&*()-_=+0123456789")
    return bool(stripped) and stripped in _COMMON


def _uses_username(text: str, username: str) -> bool:
    user = (username or "").strip().casefold()
    if not user:
        return False
    folded = text.casefold()
    return folded == user or (len(user) >= 3 and user in folded)


def problem(text: str, username: str) -> str:
    """Why this password cannot be used, or "" when it can."""
    if len(text) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if len(text) > MAX_LENGTH:
        return f"Use at most {MAX_LENGTH} characters."
    if not any(c.isupper() for c in text):
        return "Include an uppercase letter (A-Z)."
    if not any(c.islower() for c in text):
        return "Include a lowercase letter (a-z)."
    if not any(c.isdigit() for c in text):
        return "Include a number (0-9)."
    if not any(not c.isalnum() for c in text):
        return "Include a symbol (such as ! @ # $ % - _)."
    if _uses_username(text, username):
        return "Choose a password that does not include your username."
    if _is_common(text):
        return "That password is too common. Choose another one."
    return ""


def strength(text: str, username: str = "") -> str:
    """Plain-words strength level: weak, ok, strong, or super."""
    if not text or problem(text, username):
        return "weak"
    if len(text) >= SUPER_STRONG_LENGTH:
        return "super"
    if len(text) >= RECOMMENDED_LENGTH:
        return "strong"
    return "ok"


def temporary() -> str:
    """Readable 4x4 temporary password that also meets the password rules."""
    chars = [secrets.choice(UPPER), secrets.choice(LOWER), secrets.choice(DIGITS)]
    chars += [secrets.choice(_TEMP_ALPHABET) for _ in range(13)]
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "-".join("".join(chars[i:i + 4]) for i in range(0, 16, 4))
