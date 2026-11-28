import re

import pytest

from zilcho_forge import passwords


def test_hash_round_trip():
    stored = passwords.hash_password("Correct Horse!9")
    assert passwords.verify_password("Correct Horse!9", stored)
    assert not passwords.verify_password("Correct Horse!8", stored)
    assert stored.startswith("scrypt$")
    assert "Correct Horse" not in stored
    assert passwords.hash_password("Correct Horse!9") != stored


@pytest.mark.parametrize("stored", ["", "x", "scrypt$1$2$3", "scrypt$a$b$c$d$e",
                                    "scrypt$16385$8$1$AAAA$AAAA"])
def test_unreadable_hash_is_never_a_match(stored):
    assert not passwords.verify_password("x", stored)


@pytest.mark.parametrize("text", [
    "Ab1!xyz",            # too short (7)
    "A1!" + "x" * 200,    # too long (203)
    "alllower1!",         # missing uppercase
    "ALLUPPER1!",         # missing lowercase
    "NoDigitsHere!",      # missing digit
    "NoSymbols123",       # missing symbol
    "BigSamSmith!1",      # contains username
    "Password123!",       # common password with suffix
    "Admin123!",          # common password with suffix
    "ZilchoForge!1",      # common password with suffix
])
def test_refused_passwords(text):
    assert passwords.problem(text, "bigsamsmith")
    assert passwords.strength(text, "bigsamsmith") == "weak"


def test_good_passwords_and_strength_levels():
    assert passwords.problem("GoodPw!1", "sam") == ""
    assert passwords.strength("GoodPw!1", "sam") == "ok"
    assert passwords.strength("BetterPass!9", "sam") == "strong"
    assert passwords.strength("SuperStrongPass!99", "sam") == "super"
    assert passwords.problem("A1!" + "x" * 197, "sam") == ""


def test_temporary_passwords():
    made = {passwords.temporary() for _ in range(200)}
    assert len(made) == 200
    for text in made:
        assert re.fullmatch(r"([a-hjkmnp-zA-HJKMNP-Z2-9]{4}-){3}[a-hjkmnp-zA-HJKMNP-Z2-9]{4}", text)
        assert passwords.problem(text, "") == ""
