"""The Waiting page: listing while an item is being handled, "Remove from list" for missing
videos, and keeping a file's owner when it is copied."""
import os
import threading
from pathlib import Path

import pytest

from tests.test_review import Env, samples  # noqa: F401
from tests.test_review_fixes import Api
from zilcho_forge import review as review_mod
from zilcho_forge import safemove


@pytest.fixture
def env(tmp_path, samples):  # noqa: F811
    return Env(tmp_path, samples)


def _list_during(env, monkeypatch, hook_name, action):
    """Run `action`, and start a listing while it is half done (at `hook_name`)."""
    reached, listed, threads = threading.Event(), [], []
    real_lock = review_mod._item_lock

    def spy(item_id):
        if threads and threading.current_thread() is threads[0]:
            reached.set()
        return real_lock(item_id)

    real = getattr(review_mod, hook_name)

    def hook(*args, **kw):
        out = real(*args, **kw)
        if not threads:
            threads.append(threading.Thread(target=lambda: listed.append(env.svc.list_items())))
            threads[0].start()
            assert reached.wait(10)  # the listing has read its rows and wants the item
        return out

    monkeypatch.setattr(review_mod, "_item_lock", spy)
    monkeypatch.setattr(review_mod, hook_name, hook)
    result = action()
    threads[0].join(10)
    assert listed, "the listing did not finish"
    return result, listed[0]


def test_listing_during_restore_does_not_bring_the_item_back_as_missing(env, monkeypatch):
    i = env.item()
    res, listed = _list_during(env, monkeypatch, "prune_empty_dirs", lambda: env.svc.restore(i))
    assert res.ok, res.reason
    assert env.db.review_item(i).status == "restored"
    assert listed["items"] == [] and listed["count"] == 0
    assert env.svc.list_items()["items"] == []


def test_listing_during_delete_does_not_bring_the_item_back_as_missing(env, monkeypatch):
    i = env.item()
    res, listed = _list_during(env, monkeypatch, "prune_empty_dirs", lambda: env.svc.delete(i))
    assert res.ok, res.reason
    assert env.db.review_item(i).status == "deleted"
    assert listed["items"] == []


def test_reset_during_delete_does_not_overwrite_the_result(env, monkeypatch):
    i = env.item()
    started, threads = threading.Event(), []
    real_lock = review_mod._item_lock

    def spy(item_id):
        if threads and threading.current_thread() is threads[0]:
            started.set()
        return real_lock(item_id)

    real = review_mod.prune_empty_dirs

    def hook(*args, **kw):
        real(*args, **kw)
        if not threads:
            threads.append(threading.Thread(target=lambda: env.svc.reset_marker(True)))
            threads[0].start()
            assert started.wait(5)  # the reset waits for the item

    monkeypatch.setattr(review_mod, "_item_lock", spy)
    monkeypatch.setattr(review_mod, "prune_empty_dirs", hook)
    assert env.svc.delete(i).ok
    threads[0].join(10)
    assert env.db.review_item(i).status == "deleted"


# ---- remove from list ------------------------------------------------------

def _stuck(env, rel="Movies/a.mkv"):
    """The row 0.1 could leave behind: marked missing, with nothing in the waiting folder."""
    i = env.item(rel)
    os.remove(env.db.review_item(i).held_path)
    env.db.update_review_item(i, status="missing", note=review_mod.HELD_MISSING)
    return i


def test_a_missing_row_can_be_removed_and_no_file_is_touched(env):
    i = _stuck(env)
    other = env.item("Movies/b.mkv")
    before = {p: p.read_bytes() for base in (env.lib, env.review)
              for p in base.rglob("*") if p.is_file()}
    res = env.svc.dismiss(i)
    assert res.ok, res.reason
    assert env.db.review_item(i).status == "dismissed"
    assert [x["id"] for x in env.svc.list_items()["items"]] == [other]
    assert {p: p.read_bytes() for base in (env.lib, env.review)
            for p in base.rglob("*") if p.is_file()} == before


def test_only_missing_rows_can_be_removed(env):
    i = env.item()
    res = env.svc.dismiss(i)
    assert not res.ok and res.code == "status"
    assert env.db.review_item(i).status == "waiting"
    assert env.svc.delete(i).ok
    assert env.svc.dismiss(i).code == "status"
    assert env.db.review_item(i).status == "deleted"
    assert env.svc.dismiss(999).code == "not_found"


def test_a_row_whose_old_video_is_back_is_not_removed(env):
    i = env.item()
    env.db.update_review_item(i, status="missing", note=review_mod.HELD_MISSING)
    res = env.svc.dismiss(i)
    assert not res.ok and res.reason == review_mod.BACK_AGAIN
    assert env.db.review_item(i).status == "waiting"
    assert Path(env.db.review_item(i).held_path).exists()


def test_a_missing_row_from_another_waiting_folder_can_be_removed(env):
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    env.db.update_review_item(i, status="missing", marker_id="an-older-folder")
    assert env.svc.dismiss(i).ok
    assert held.exists()


def test_dismiss_api_single_and_many(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples)
    one, two, three = a.item("a.mkv"), a.item("b.mkv"), a.item("c.mkv")
    for i in (one, two):
        os.remove(a.db.review_item(i).held_path)
        a.db.update_review_item(i, status="missing", note=review_mod.HELD_MISSING)
    r = a.client.post(f"/api/review/{three}/dismiss")
    assert r.status_code == 409 and "detail" in r.json()
    assert a.client.post("/api/review/999/dismiss").status_code == 404
    r = a.client.post(f"/api/review/{one}/dismiss")
    assert r.status_code == 200 and r.json()["ok"] is True
    r = a.client.post("/api/review/dismiss", json={"ids": [two, three, two]})
    assert r.status_code == 200 and r.json()["removed"] == 1
    assert [(x["id"], x["ok"]) for x in r.json()["results"]] == [(two, True), (three, False)]
    assert [x["id"] for x in a.client.get("/api/review").json()["items"]] == [three]
    assert a.client.post("/api/review/dismiss", json={"ids": []}).status_code == 400


# ---- keeping the owner -----------------------------------------------------

@pytest.fixture
def chowns(monkeypatch):
    calls = []
    monkeypatch.setattr(safemove.os, "chown", lambda p, u, g: calls.append((Path(p), u, g)),
                        raising=False)
    return calls


def _owners(monkeypatch, table):
    """Pretend files have these owners; `table` maps a test of the path to (uid, gid)."""
    def owner_of(path):
        for match, owner in table:
            if match(Path(path)):
                return owner
        return (0, 0)

    monkeypatch.setattr(safemove, "owner_of", owner_of)


def test_a_copy_keeps_the_owner(tmp_path, monkeypatch, chowns):
    src, dst = tmp_path / "a.bin", tmp_path / "b.bin"
    src.write_bytes(b"x" * 100)
    _owners(monkeypatch, [(lambda p: p == src, (99, 100))])
    safemove.copy_verified(src, dst)
    assert chowns == [(dst, 99, 100)]


def test_an_owner_that_cannot_be_set_does_not_fail_the_copy(tmp_path, monkeypatch):
    def refuse(*a):
        raise PermissionError("not allowed")

    monkeypatch.setattr(safemove.os, "chown", refuse, raising=False)
    src, dst = tmp_path / "a.bin", tmp_path / "b.bin"
    src.write_bytes(b"x")
    safemove.copy_verified(src, dst)
    assert dst.read_bytes() == b"x"


def test_cross_device_move_into_the_waiting_folder_keeps_the_owner(tmp_path, monkeypatch,
                                                                   chowns):
    def no_link(*a, **k):
        raise OSError("another drive")

    monkeypatch.setattr(safemove.os, "link", no_link)
    src = tmp_path / "a.bin"
    src.write_bytes(b"x" * 100)
    _owners(monkeypatch, [(lambda p: p == src, (99, 100))])
    placed, removed = safemove.move_to_review(src, tmp_path / "w" / "a.bin")
    assert removed and placed.exists()
    assert [(u, g) for _, u, g in chowns] == [(99, 100)]


def test_restore_keeps_the_held_owner(env, monkeypatch, chowns):
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    _owners(monkeypatch, [(lambda p: p == held, (99, 100))])
    assert env.svc.restore(i).ok
    assert [(u, g) for _, u, g in chowns] == [(99, 100)]


def test_restore_of_a_root_owned_held_copy_takes_the_new_videos_owner(env, monkeypatch, chowns):
    # 0.1 left held copies owned by root; the converted file still has the original's owner
    i = env.item()
    final = Path(env.db.review_item(i).final_path)
    _owners(monkeypatch, [(lambda p: p == final, (99, 100))])
    assert env.svc.restore(i).ok
    assert [(u, g) for _, u, g in chowns][-1] == (99, 100)
