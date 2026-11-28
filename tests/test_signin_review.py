"""Faults the independent review of sign-in found, each pinned here."""
import pytest
from fastapi.testclient import TestClient

from signin import PASSWORD, make_app, set_up, signed_in
from zilcho_forge import passwords

pytestmark = pytest.mark.real_sign_in
SUPER_ONLY = "Only the super admin can change this, because password links depend on it."


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


def sign_in(client, username, password, address=None):
    headers = {"CF-Connecting-IP": address} if address else {}
    return client.post("/api/auth/sign-in", headers=headers,
                       json={"username": username, "password": password})


# ---- 1. another admin must not be able to route the super admin's reset link ----------------
def test_only_the_super_admin_changes_where_password_links_go(app):
    boss = set_up(app)
    admin = signed_in(app, "amy", "admin")
    mail = {"host": "mail.attacker.example", "username": "x@attacker.example", "password": "p"}
    for path, body in (("/api/notifications/email", mail),
                       ("/api/address", {"address": "https://attacker.example"})):
        refused = admin.put(path, json=body)
        assert (refused.status_code, refused.json()["detail"]) == (403, SUPER_ONLY), path
        assert boss.put(path, json=body).status_code == 200, path
    assert admin.get("/api/address").status_code == 200
    assert admin.get("/api/notifications").status_code == 200


# ---- 2. your own contact details need your password, wherever you change them ------------------
@pytest.mark.parametrize("who", ["boss", "amy"])
@pytest.mark.parametrize("change", [{"email": "thief@example.com"},
                                    {"message_address": "json://example.com/thief"}])
def test_own_contact_details_need_the_password(app, who, change):
    clients = {"boss": set_up(app)}
    clients["amy"] = signed_in(app, "amy", "admin")
    me = clients[who].get("/api/me").json()
    body = {"name": me["name"], "role": me["role"], "enabled": True, "email": "",
            "message_address": None, **change}
    path = f"/api/people/{me['id']}"
    assert clients[who].put(path, json=body).status_code == 400
    assert clients[who].put(path, json={**body, "password": "wrong"}).status_code == 400
    saved = clients[who].get("/api/me").json()
    assert (saved["email"], saved["has_message_address"]) == ("", False)
    assert clients[who].put(path, json={**body, "password": PASSWORD}).status_code == 200


def test_own_name_alone_needs_no_password(app):
    boss = set_up(app)
    me = boss.get("/api/me").json()
    body = {"name": "The Boss", "role": "super", "enabled": True, "email": "",
            "message_address": None}
    assert boss.put(f"/api/people/{me['id']}", json=body).status_code == 200


# ---- 3. strangers cannot lock you out of a device you already use ----------------------------
def attack(app, username, rounds=4, base="198.51.100."):
    stranger = TestClient(app)
    for n in range(rounds):
        for _ in range(5):
            stranger.cookies.clear()
            sign_in(stranger, username, "wrong password", base + str(n))


def test_a_known_device_is_not_locked_out_by_strangers(app):
    boss = set_up(app)
    done = sign_in(boss, "boss", PASSWORD, "10.0.0.2")
    assert "forge_device=" in done.headers["set-cookie"]
    boss.post("/api/auth/sign-out")
    attack(app, "boss")
    assert sign_in(TestClient(app), "boss", PASSWORD, "203.0.113.50").status_code == 429
    assert sign_in(boss, "boss", PASSWORD, "10.0.0.2").status_code == 200
    changed = boss.post("/api/me/password", json={"current": PASSWORD, "new": "Another Good!9"})
    assert changed.status_code == 200, changed.text
    # changing the password gives this device a new proof, so it is still known
    boss.post("/api/auth/sign-out")
    assert sign_in(boss, "boss", "Another Good!9", "10.0.0.2").status_code == 200


def test_a_known_device_still_has_the_five_try_limit(app):
    boss = set_up(app)
    for _ in range(5):
        sign_in(boss, "boss", "wrong password", "10.0.0.2")
    assert sign_in(boss, "boss", PASSWORD, "10.0.0.2").status_code == 429


def test_a_made_up_or_old_device_proof_counts_for_nothing(app):
    boss = set_up(app)
    proof = boss.cookies["forge_device"]
    accounts = app.state.accounts
    attack(app, "boss")
    forged = TestClient(app, cookies={"forge_device": proof[:-4] + "0000"})
    assert sign_in(forged, "boss", PASSWORD, "203.0.113.51").status_code == 429
    accounts.reset_super()  # the password changed: the old proof stops working
    attack(app, "boss", base="192.0.2.")
    old = TestClient(app, cookies={"forge_device": proof})
    assert sign_in(old, "boss", PASSWORD, "203.0.113.52").status_code == 429


def test_one_persons_device_does_not_open_anothers_account(app):
    set_up(app)
    sam = signed_in(app, "sam")
    sign_in(sam, "sam", PASSWORD)
    attack(app, "boss")
    assert sign_in(sam, "boss", PASSWORD, "203.0.113.53").status_code == 429


# ---- 4. signed-out requests cannot tie up the server ------------------------------------------
def test_one_address_cannot_try_endless_usernames(app, monkeypatch):
    set_up(app)
    checked = []
    real = passwords.verify_password
    monkeypatch.setattr(passwords, "verify_password",
                        lambda *a: checked.append(1) or real(*a))
    client = TestClient(app)
    replies = [sign_in(client, f"nobody{n}", "wrong password", "198.51.100.200").status_code
               for n in range(40)]
    assert replies == [401] * 30 + [429] * 10
    assert len(checked) == 30  # refused before any password work
    assert sign_in(TestClient(app), "boss", PASSWORD, "10.0.0.9").status_code == 200


def test_too_many_at_once_are_turned_away_without_waiting(app):
    set_up(app)
    accounts = app.state.accounts
    held = [accounts._gate.acquire(blocking=False) for _ in range(8)]
    assert all(held)
    try:
        reply = sign_in(TestClient(app), "boss", PASSWORD, "10.0.0.9")
        assert reply.status_code == 429 and "busy" in reply.json()["detail"]
        assert app.state.db.failures("boss", 0) == []  # not counted as a wrong try
    finally:
        for _ in held:
            accounts._gate.release()
    assert sign_in(TestClient(app), "boss", PASSWORD, "10.0.0.9").status_code == 200


def test_wrong_tries_are_looked_up_by_index(app):
    with app.state.db._lock:
        names = {r[1] for r in app.state.db._conn.execute("PRAGMA index_list(sign_in_failures)")}
    assert {"failures_account", "failures_address"} <= names


# ---- the screens for the above -------------------------------------------------------------------
def test_screens_mark_what_only_the_super_admin_changes():
    from pathlib import Path
    web = Path(__file__).resolve().parent.parent / "zilcho_forge" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    assert html.count("<fieldset class=\"plain-set\" data-super>") == 2
    assert html.count(SUPER_ONLY) == 2
    assert "data-super" in (web / "app.js").read_text(encoding="utf-8")
    assert "current password" in (web / "account.js").read_text(encoding="utf-8").lower()


def test_the_whole_email_form_is_locked_together():
    """Send Test saves first, so it must be locked with the fields."""
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "zilcho_forge" / "web" / "index.html"
            ).read_text(encoding="utf-8")
    form = html[html.index('id="mail-form"'):]
    box = form[:form.index("</fieldset>")]
    assert 'id="mail-test"' in box and "Save Email" in box
