import re

import pytest

from zilcho_forge import totp

RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890" (RFC 6238, SHA-1)


@pytest.mark.parametrize("when,code", [(59, "287082"), (1111111109, "081804"),
                                       (1234567890, "005924")])
def test_rfc6238_values(when, code):
    assert totp.code_at(RFC_SECRET, when) == code


def test_step_window():
    now = 1_000_000_020.0  # inside step 33333334
    step = int(now // 30)
    for offset in (-1, 0, 1):
        code = totp.code_at(RFC_SECRET, now + offset * 30)
        assert totp.matching_step(RFC_SECRET, code, now) == step + offset
    assert totp.matching_step(RFC_SECRET, totp.code_at(RFC_SECRET, now - 60), now) is None
    assert totp.matching_step(RFC_SECRET, totp.code_at(RFC_SECRET, now + 60), now) is None


def test_spaces_are_ignored_and_rubbish_refused():
    code = totp.code_at(RFC_SECRET, 59)
    assert totp.matching_step(RFC_SECRET, f" {code[:3]} {code[3:]} ", 59) == 1
    for rubbish in ("", "abcdef", "28708", "2870820", "²⁸⁷⁰⁸²"):
        assert totp.matching_step(RFC_SECRET, rubbish, 59) is None


def test_new_secret_and_backup_codes():
    assert re.fullmatch(r"[A-Z2-7]{32}", totp.new_secret())
    assert totp.new_secret() != totp.new_secret()
    codes = totp.new_backup_codes()
    assert len(set(codes)) == 8
    assert all(re.fullmatch(r"[a-hjkmnp-z2-9]{5}-[a-hjkmnp-z2-9]{5}", c) for c in codes)


def test_qr():
    uri = totp.uri(RFC_SECRET, "sam")
    assert uri.startswith("otpauth://totp/Zilcho%20Forge:sam?")
    assert f"secret={RFC_SECRET}" in uri
    assert totp.qr_svg(uri).startswith("<svg")
