"""Setup, sign-in, lockouts, temporary passwords, roles, two-step codes and reset links."""
import logging
import re

import pytest

from zilcho_forge import totp
from zilcho_forge.accounts import Accounts, AuthError
from zilcho_forge.db import Database

WRONG = "That username or password is not right."
PASSWORD = "Super Secret!9"
HOME, AWAY = "10.0.0.2", "203.0.113.9"


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Env:
    def __init__(self, tmp_path):
        self.dir = tmp_path / "cfg"
        self.dir.mkdir()
        self.clock = Clock()
        self.db = Database(self.dir / "forge.db")
        self.accounts = Accounts(self.db, self.dir, clock=self.clock)

    def setup(self):
        token = self.accounts.create_super(self.accounts.setup_code(), "Boss", PASSWORD,
                                           "boss@example.com")
        return self.accounts.user_for(token)

    def person(self, boss, name="sam", role="user", password="Chosen Pass!1", **more):
        """Someone who has already chosen their own password."""
        user, temp = self.accounts.add(boss, name, name.title(), role, **more)
        token, _ = self.accounts.sign_in(name, temp, HOME)
        self.accounts.change_password(self.accounts.user_for(token), None, password, token)
        return self.accounts.user_for(token), token

    def code(self, user):
        return totp.code_at(self.db.user(user.id)["totp_secret"], self.clock.now)

    def codes_on(self, user, token, password="Chosen Pass!1"):
        self.accounts.start_codes(user, password)
        backup = self.accounts.confirm_codes(user, self.code(user), token)
        self.clock.now += 30  # the confirming code is used up
        return backup


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def fails(call, text=None, status=None):
    with pytest.raises(AuthError) as caught:
        call()
    if text:
        assert text in str(caught.value)
    if status:
        assert caught.value.status == status
    return caught.value


# ---- first start ------------------------------------------------------------
def test_setup_needs_the_code(env):
    a = env.accounts
    assert a.setup_needed()
    code = a.setup_code()
    assert a.setup_code() == code
    assert code in (env.dir / "setup-code.txt").read_text()
    fails(lambda: a.create_super("nope", "Boss", PASSWORD), status=403)
    fails(lambda: a.create_super(code, "no spaces please", PASSWORD))
    fails(lambda: a.create_super(code, "Boss", "short"))
    assert a.setup_needed()
    token = a.create_super(f"  {code.upper()} ", "Boss", PASSWORD)
    user = a.user_for(token)
    assert (user.username, user.role, user.is_admin, user.must_change) == (
        "Boss", "super", True, False)
    assert not a.setup_needed()
    assert not (env.dir / "setup-code.txt").exists()
    fails(lambda: a.create_super(code, "Other", PASSWORD), status=409)


def test_setup_code_file_comes_back_if_removed(env):
    code = env.accounts.setup_code()
    (env.dir / "setup-code.txt").unlink()
    assert env.accounts.setup_code() == code
    assert (env.dir / "setup-code.txt").is_file()


# ---- signing in --------------------------------------------------------------
def test_sign_in_failures_all_look_the_same(env):
    boss = env.setup()
    user, _ = env.person(boss)
    a = env.accounts
    for name, password in (("sam", "wrong password"), ("nobody", "wrong password")):
        error = fails(lambda: a.sign_in(name, password, HOME), status=401)
        assert str(error) == WRONG
    token, needs_code = a.sign_in("SAM", "Chosen Pass!1", HOME)
    assert not needs_code and a.user_for(token).id == user.id
    a.edit(boss, user.id, "Sam", "user", False, "", None)
    assert str(fails(lambda: a.sign_in("sam", "Chosen Pass!1", HOME), status=401)) == WRONG


@pytest.mark.parametrize("name", ["sam", "nobody"])
def test_five_wrong_tries_from_one_address_wait_15_minutes(env, name):
    env.person(env.setup())
    a = env.accounts
    for _ in range(5):
        fails(lambda: a.sign_in(name, "wrong password", HOME), status=401)
    fails(lambda: a.sign_in(name, "Chosen Pass!1", HOME), "Wait 15 minutes", 429)
    if name == "sam":
        a.sign_in(name, "Chosen Pass!1", AWAY)  # elsewhere is not held up
    env.clock.now += 899
    fails(lambda: a.sign_in(name, "Chosen Pass!1", HOME), status=429)
    env.clock.now += 2
    if name == "sam":
        a.sign_in(name, "Chosen Pass!1", HOME)


def test_twenty_wrong_tries_from_anywhere_hold_the_account(env):
    env.person(env.setup())
    a = env.accounts
    for n in range(20):
        fails(lambda: a.sign_in("sam", "wrong password", f"198.51.100.{n}"), status=401)
    fails(lambda: a.sign_in("sam", "Chosen Pass!1", AWAY), status=429)
    env.clock.now += 901
    a.sign_in("sam", "Chosen Pass!1", AWAY)


def test_a_good_sign_in_forgets_the_wrong_tries(env):
    env.person(env.setup())
    a = env.accounts
    for _ in range(3):
        for _ in range(4):
            fails(lambda: a.sign_in("sam", "wrong password", HOME), status=401)
        a.sign_in("sam", "Chosen Pass!1", HOME)


# ---- sessions -------------------------------------------------------------------
def test_session_lasts_30_days_since_last_use(env):
    _, token = env.person(env.setup())
    a = env.accounts
    for _ in range(3):
        env.clock.now += 29 * 86400
        assert a.user_for(token)
    env.clock.now += 31 * 86400
    assert a.user_for(token) is None
    assert a.user_for("") is None and a.user_for("made-up") is None


def test_only_a_hash_of_the_token_is_stored(env):
    _, token = env.person(env.setup())
    stored = [r["token_hash"] for r in env.db._all("SELECT token_hash FROM sessions")]
    assert stored and token not in stored


def test_sign_out_and_sign_out_others(env):
    user, token = env.person(env.setup())
    a = env.accounts
    second, _ = a.sign_in("sam", "Chosen Pass!1", AWAY)
    a.sign_out_others(user, token)
    assert a.user_for(token) and a.user_for(second) is None
    a.sign_out(token)
    assert a.user_for(token) is None


# ---- temporary passwords --------------------------------------------------------
def test_temporary_password_must_be_changed_and_expires(env):
    boss = env.setup()
    a = env.accounts
    user, temp = a.add(boss, "sam", "Sam", "user")
    assert user.must_change
    token, _ = a.sign_in("sam", temp, HOME)
    me = a.user_for(token)
    assert me.must_change
    fails(lambda: a.change_password(me, None, temp, token), "different")
    env.clock.now += 72 * 3600 + 1
    assert str(fails(lambda: a.sign_in("sam", temp, HOME), status=401)) == WRONG


def test_changing_a_password(env):
    user, token = env.person(env.setup())
    a = env.accounts
    other, _ = a.sign_in("sam", "Chosen Pass!1", AWAY)
    fails(lambda: a.change_password(user, None, "Another Pass!2", token), "current password")
    fails(lambda: a.change_password(user, "wrong", "Another Pass!2", token), "current password")
    fails(lambda: a.change_password(user, "Chosen Pass!1", "short", token))
    a.change_password(user, "Chosen Pass!1", "Another Pass!2", token)
    assert a.user_for(token) and a.user_for(other) is None
    a.sign_in("sam", "Another Pass!2", HOME)


def test_guessing_the_current_password_is_held_up_too(env):
    user, token = env.person(env.setup())
    a = env.accounts
    for _ in range(5):
        fails(lambda: a.change_password(user, "wrong", "Another Pass!2", token))
    fails(lambda: a.change_password(user, "Chosen Pass!1", "Another Pass!2", token),
          status=429)


# ---- roles ------------------------------------------------------------------------
def test_nobody_else_can_touch_the_super_admin(env):
    boss = env.setup()
    admin, _ = env.person(boss, "ann", "admin")
    a = env.accounts
    fails(lambda: a.edit(admin, boss.id, "X", "super", True, "", None), status=403)
    fails(lambda: a.reset(admin, boss.id), status=403)
    fails(lambda: a.remove(admin, boss.id), status=403)
    fails(lambda: a.remove(boss, boss.id))
    fails(lambda: a.edit(boss, boss.id, "Boss", "admin", True, "", None))
    fails(lambda: a.edit(boss, boss.id, "Boss", "super", False, "", None))
    assert a.edit(boss, boss.id, "The Boss", "super", True, "boss@example.com", None).name == \
        "The Boss"


def test_admin_limits(env):
    boss = env.setup()
    admin, _ = env.person(boss, "ann", "admin")
    user, _ = env.person(boss, "sam")
    a = env.accounts
    fails(lambda: a.add(user, "zed", "Zed", "user"), status=403)
    fails(lambda: a.edit(user, admin.id, "x", "user", True, "", None), status=403)
    fails(lambda: a.add(admin, "zed", "Zed", "super"))
    fails(lambda: a.edit(admin, user.id, "Sam", "super", True, "", None))
    fails(lambda: a.edit(admin, admin.id, "Ann", "user", True, "", None))
    fails(lambda: a.remove(admin, admin.id))
    fails(lambda: a.reset(admin, admin.id))
    fails(lambda: a.add(admin, "SAM", "Other", "user"), "username")
    a.add(admin, "zed", "Zed", "user", email="zed@example.com")
    fails(lambda: a.add(admin, "zee", "Zee", "user", email="ZED@example.com"), "email")
    fails(lambda: a.add(admin, "zee", "Zee", "user", email="not an address"))
    fails(lambda: a.add(admin, "zee", "Zee", "user", message_address="file://x"))
    fails(lambda: a.edit(admin, 999, "x", "user", True, "", None), status=404)
    assert [p.username for p in a.people()] == ["Boss", "ann", "sam", "zed"]


def test_turning_off_or_changing_role_ends_sign_ins(env):
    boss = env.setup()
    user, token = env.person(boss)
    a = env.accounts
    a.edit(boss, user.id, "Sam", "user", True, "", None)
    assert a.user_for(token)
    a.edit(boss, user.id, "Sam", "admin", True, "", None)
    assert a.user_for(token) is None
    token, _ = a.sign_in("sam", "Chosen Pass!1", HOME)
    a.edit(boss, user.id, "Sam", "admin", False, "", None)
    assert a.user_for(token) is None


def test_message_address_kept_cleared_or_changed(env):
    boss = env.setup()
    a = env.accounts
    user, _ = a.add(boss, "sam", "Sam", "user", message_address="json://example.com")
    same = a.edit(boss, user.id, "Sam", "user", True, "", None)
    assert same.message_address == "json://example.com"
    assert a.edit(boss, user.id, "Sam", "user", True, "", "").message_address == ""


def test_remove(env):
    boss = env.setup()
    user, token = env.person(boss)
    env.accounts.remove(boss, user.id)
    assert env.accounts.user_for(token) is None
    assert [p.username for p in env.accounts.people()] == ["Boss"]


def test_admin_reset(env):
    boss = env.setup()
    user, token = env.person(boss)
    env.codes_on(user, token)
    a = env.accounts
    for _ in range(5):
        fails(lambda: a.sign_in("sam", "wrong password", HOME))
    _, temp = a.reset(boss, user.id)
    assert a.user_for(token) is None
    new, needs_code = a.sign_in("sam", temp, HOME)  # no longer held up
    assert needs_code
    _, temp = a.reset(boss, user.id, drop_codes=True)
    _, needs_code = a.sign_in("sam", temp, HOME)
    assert not needs_code


def test_own_profile(env):
    boss = env.setup()
    user, _ = env.person(boss)
    a = env.accounts
    saved = a.save_profile(user, "", "Samuel", "", ["ready", "space", "connection", "bogus"])
    assert saved.name == "Samuel" and saved.events == ("ready",)
    fails(lambda: a.save_profile(saved, "", "Samuel", "s@example.com", []), "current password")
    saved = a.save_profile(saved, "Chosen Pass!1", "Samuel", "s@example.com", [])
    assert saved.email == "s@example.com"
    assert "space" in a.save_profile(boss, "", "Boss", "boss@example.com", ["space"]).events
    fails(lambda: a.save_profile(saved, "", " ", "s@example.com", []))


# ---- two-step codes -----------------------------------------------------------------
def test_two_step_codes(env):
    user, token = env.person(env.setup())
    a = env.accounts
    fails(lambda: a.start_codes(user, "wrong"))
    a.start_codes(user, "Chosen Pass!1")
    fails(lambda: a.confirm_codes(user, "000000" if env.code(user) != "000000" else "111111",
                                  token))
    assert not a.user_for(token).totp_on
    other, _ = a.sign_in("sam", "Chosen Pass!1", AWAY)
    used = env.code(user)
    backup = a.confirm_codes(user, used, token)
    assert len(backup) == 8 and a.user_for(token).totp_on and a.user_for(other) is None
    assert all(c not in env.db.user(user.id)["backup_codes"] for c in backup)

    pending, needs = a.sign_in("sam", "Chosen Pass!1", HOME)
    assert needs and a.user_for(pending) is None
    fails(lambda: a.finish_code(pending, used, HOME), status=401)  # used already
    env.clock.now += 30
    full = a.finish_code(pending, env.code(user), HOME)
    assert a.user_for(full) and a.user_for(pending) is None

    pending, _ = a.sign_in("sam", "Chosen Pass!1", HOME)
    a.finish_code(pending, f" {backup[0].upper()} ", HOME)
    pending, _ = a.sign_in("sam", "Chosen Pass!1", HOME)
    fails(lambda: a.finish_code(pending, backup[0], HOME), status=401)

    fresh = a.new_backup(user, "Chosen Pass!1")
    fails(lambda: a.finish_code(pending, backup[1], HOME), status=401)
    a.finish_code(pending, fresh[0], HOME)
    a.stop_codes(user, "Chosen Pass!1")
    assert not a.sign_in("sam", "Chosen Pass!1", HOME)[1]


def test_waiting_for_a_code_ends_after_five_minutes(env):
    user, token = env.person(env.setup())
    env.codes_on(user, token)
    pending, _ = env.accounts.sign_in("sam", "Chosen Pass!1", HOME)
    env.clock.now += 301
    fails(lambda: env.accounts.finish_code(pending, env.code(user), HOME), "Sign in again", 401)


def test_wrong_codes_are_counted(env):
    user, token = env.person(env.setup())
    env.codes_on(user, token)
    a = env.accounts
    for _ in range(5):
        pending, _ = a.sign_in("sam", "Chosen Pass!1", HOME)
        fails(lambda: a.finish_code(pending, "abcde-fghjk", HOME), status=401)
    fails(lambda: a.sign_in("sam", "Chosen Pass!1", HOME), status=429)


# ---- forgotten passwords ----------------------------------------------------------------
def test_reset_link(env):
    boss = env.setup()
    user, token = env.person(boss, email="sam@example.com")
    env.codes_on(user, token)
    a = env.accounts
    found, first = a.reset_link("sam@example.com")
    assert found.id == user.id
    _, second = a.reset_link(" SAM ")
    fails(lambda: a.use_reset_link(first, "Brand New!3"), "no longer works")
    fails(lambda: a.use_reset_link(second, "short"))
    a.use_reset_link(second, "Brand New!3")  # a refused password did not use it up
    fails(lambda: a.use_reset_link(second, "Brand New!3 2"), "no longer works")
    assert a.user_for(token) is None
    assert a.sign_in("sam", "Brand New!3", HOME)[1]  # two-step codes stay on


def test_reset_link_limits(env):
    boss = env.setup()
    env.person(boss, email="sam@example.com")
    a = env.accounts
    for _ in range(3):
        assert a.reset_link("sam")
    assert a.reset_link("sam") is None
    env.clock.now += 3601
    _, link = a.reset_link("sam")
    env.clock.now += 3601
    fails(lambda: a.use_reset_link(link, "Brand New!3"), "no longer works")


def test_no_reset_link_for_unknown_off_or_unreachable(env):
    boss = env.setup()
    off, _ = env.person(boss, "off", email="off@example.com")
    env.person(boss, "quiet")
    env.accounts.edit(boss, off.id, "Off", "user", False, "off@example.com", None)
    for who in ("nobody", "off", "quiet", "", "off@example.com"):
        assert env.accounts.reset_link(who) is None


# ---- the console ------------------------------------------------------------------------
def test_reset_super(env):
    fails(env.accounts.reset_super)
    boss = env.setup()
    a = env.accounts
    token, _ = a.sign_in("boss", PASSWORD, HOME)
    a.start_codes(boss, PASSWORD)
    a.confirm_codes(boss, env.code(boss), token)
    for _ in range(5):
        fails(lambda: a.sign_in("boss", "wrong password", HOME))
    username, temp = a.reset_super()
    assert username == "Boss" and a.user_for(token) is None
    new, needs_code = a.sign_in("boss", temp, HOME)
    assert not needs_code and a.user_for(new).must_change


# ---- the log ------------------------------------------------------------------------------
def test_log_names_people_but_no_secrets(env, caplog):
    caplog.set_level(logging.INFO)
    boss = env.setup()
    a = env.accounts
    user, temp = a.add(boss, "sam", "Sam", "user", email="sam@example.com")
    token, _ = a.sign_in("sam", temp, AWAY)
    a.change_password(a.user_for(token), None, "Chosen Pass!1", token)
    for _ in range(6):
        with pytest.raises(AuthError):
            a.sign_in("sam", "my wrong guess", HOME)
    _, link = a.reset_link("sam")
    a.edit(boss, user.id, "Sam", "admin", True, "", None)
    _, again = a.reset(boss, user.id)
    a.remove(boss, user.id)
    text = caplog.text
    for word in ("signed in", "wrong", "held", "added", "changed", "reset", "removed"):
        assert re.search(word, text), word
    assert AWAY in text and "'sam'" in text
    code_line = [line for line in text.splitlines() if "setup code" in line.lower()]
    assert code_line  # the setup code is meant to be there
    for secret in (PASSWORD, temp, again, link, token, "Chosen Pass!1", "my wrong guess"):
        assert secret not in text
