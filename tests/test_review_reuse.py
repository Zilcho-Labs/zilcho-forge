"""Only files Forge registered are ever reused; failures never remove the old video."""
import shutil
import sqlite3
from pathlib import Path

import pytest

from tests.test_review import Env, env, samples  # noqa: F401  (fixtures)
from tests.test_review_queue import Api
from tests.test_review_queue import Env as QEnv
from zilcho_forge import review as review_mod
from zilcho_forge import safemove
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.review import (CHANGED_NOTE, DIFFERENT_FOLDER, MARKER_NAME, NOT_RECORDED,
                                 ReviewService, count_untracked, review_status)


@pytest.fixture
def qenv(tmp_path, samples):  # noqa: F811
    return QEnv(tmp_path, samples)


# ---- I1: never reuse a file Forge did not register -------------------------------------

def test_default_predicate_never_reuses(tmp_path):
    src, wanted = tmp_path / "s.bin", tmp_path / "w" / "s.bin"
    wanted.parent.mkdir()
    src.write_bytes(b"x" * 2000)
    wanted.write_bytes(b"x" * 2000)                 # byte-identical, but not Forge's
    placed, _ = safemove.move_to_review(src, wanted)
    assert placed.name == "s (2).bin" and wanted.read_bytes() == b"x" * 2000


def test_predicate_false_never_reuses_true_does(tmp_path):
    for ours, name in ((False, "s (2).bin"), (True, "s.bin")):
        d = tmp_path / str(ours)
        d.mkdir()
        src, wanted = d / "s.bin", d / "w" / "s.bin"
        wanted.parent.mkdir()
        src.write_bytes(b"q" * 2000)
        wanted.write_bytes(b"q" * 2000)
        placed, _ = safemove.move_to_review(src, wanted, is_ours=lambda p, o=ours: o)
        assert placed.name == name


def test_foreign_identical_file_is_left_alone_and_never_registered(qenv):
    a = qenv.add("Movies/a.mp4")
    foreign = qenv.review / "Library" / "Movies" / "a.mp4"
    foreign.parent.mkdir(parents=True)
    shutil.copy(a, foreign)                          # the user's own backup, same bytes
    qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    (item,) = qenv.db.review_items()
    assert Path(item.held_path) == foreign.with_name("a (2).mp4")
    assert Path(item.held_path).read_bytes() == foreign.read_bytes()
    assert foreign.exists() and qenv.db.review_item_by_held(foreign) is None
    assert ReviewService(qenv.db, qenv.settings).delete(item.id).ok
    assert foreign.exists()                          # the user's file survives the delete


def test_startup_does_not_adopt_foreign_identical_file(qenv):
    a = qenv.add("a.mp4")
    new = qenv.lib / "a.mkv"
    shutil.copy(qenv.hevc, new)
    foreign = qenv.review / "Library" / "a.mp4"
    foreign.parent.mkdir(parents=True)
    shutil.copy(a, foreign)
    old = qenv.lib / "a.mp4.abcd1234.forge-hold"
    a.rename(old)
    qenv.queue.cleanup_temp()
    (item,) = qenv.db.review_items()
    assert Path(item.held_path).name == "a (2).mp4" and foreign.exists()
    assert qenv.db.review_item_by_held(foreign) is None


# ---- minor 1: a failed registration never removes the old video ------------------------

def test_failed_registration_leaves_original_beside_new_video(qenv, monkeypatch):
    a = qenv.add("Movies/a.mp4")
    before = a.read_bytes()

    def broken(*args, **kw):
        raise RuntimeError("database is locked")

    real = qenv.queue._on_held
    monkeypatch.setattr(qenv.queue, "_on_held", broken)
    (jid,) = qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    job = qenv.db.job(jid)
    assert job.status == "failed"
    assert job.reason == ("The old video could not be recorded, so it was left next to the "
                          "new one as a.mp4.original.")
    kept = qenv.lib / "Movies" / "a.mp4.original"
    assert kept.read_bytes() == before                        # original safe at once
    assert not list(qenv.lib.rglob("*.forge-hold"))
    assert not [p for p in qenv.review.rglob("*") if p.is_file() and p.name != MARKER_NAME]
    assert qenv.db.review_items() == []
    assert qenv.db.get(qenv.lib / "Movies" / "a.mkv").state == "done"   # the new file shows up
    monkeypatch.setattr(qenv.queue, "_on_held", real)
    qenv.queue.cleanup_temp()
    assert kept.read_bytes() == before and qenv.db.review_items() == []


def test_startup_settle_failed_registration_keeps_original(qenv, monkeypatch):
    a = qenv.add("a.mp4")
    shutil.copy(qenv.hevc, qenv.lib / "a.mkv")
    old = qenv.lib / "a.mp4.abcd1234.forge-hold"
    a.rename(old)
    monkeypatch.setattr(qenv.queue, "_on_held",
                        lambda *x, **k: (_ for _ in ()).throw(RuntimeError("locked")))
    before = old.read_bytes()
    qenv.queue.cleanup_temp()
    assert not old.exists() and (qenv.lib / "a.mp4.original").read_bytes() == before
    assert not [p for p in qenv.review.rglob("*") if p.is_file() and p.name != MARKER_NAME]


# ---- minors 2 and 3: untracked count and junk names -------------------------------------

def test_os_junk_is_ignored_for_emptiness_and_count(tmp_path, samples):  # noqa: F811
    waiting = tmp_path / "waiting"
    (waiting / "@eaDir").mkdir(parents=True)
    (waiting / "@eaDir" / "thumb.jpg").write_bytes(b"j")
    for n in ("Thumbs.db", "desktop.ini", ".DS_Store"):
        (waiting / n).write_bytes(b"j")
    a = Api(tmp_path, samples)
    r = a.client.get("/api/review").json()
    assert r["ready"] is True and r["untracked_files"] == 0
    assert (waiting / MARKER_NAME).is_file()


def test_untracked_count_is_cached_and_ignores_deleted_items(env, monkeypatch):  # noqa: F811
    i = env.item("a.mkv")
    clock = [10.0]
    monkeypatch.setattr(review_mod, "STATUS_TTL", 60.0)
    monkeypatch.setattr(review_mod.time, "monotonic", lambda: clock[0])
    review_mod.invalidate_status_cache()
    walks = []
    real = review_mod._other_files
    monkeypatch.setattr(review_mod, "_other_files", lambda r: (walks.append(1), real(r))[1])
    assert env.svc.list_items()["untracked_files"] == 0
    n = len(walks)
    env.svc.list_items()
    env.svc.list_items()
    assert len(walks) == n                                    # reused within the minute
    clock[0] += 61
    env.svc.list_items()
    assert len(walks) > n
    # The raw scan finds the closed item. The review list reopens and protects it.
    held = Path(env.db.review_item(i).held_path)
    env.db.update_review_item(i, status="deleted")
    review_mod.invalidate_status_cache()
    assert count_untracked(env.db, env.review) == 1 and held.exists()
    listed = env.svc.list_items()
    assert listed["untracked_files"] == 0
    (item,) = listed["items"]
    assert item["id"] == i and item["status"] == "waiting" and item["locked"]
    assert "found after deletion" in item["note"]
    assert not env.svc.delete(i, force=True).ok and held.exists()
    assert env.svc.set_locked(i, False).ok
    assert env.svc.delete(i).ok and not held.exists()


def test_reappeared_path_with_a_different_size_stays_untracked(env):  # noqa: F811
    i = env.item("a.mkv")
    held = Path(env.db.review_item(i).held_path)
    assert env.svc.delete(i).ok
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(b"A different file")
    listed = env.svc.list_items()
    assert listed["untracked_files"] == 1 and listed["items"] == []
    assert held.read_bytes() == b"A different file"


def test_deleted_row_does_not_reclaim_a_file_after_a_waiting_folder_reset(env):  # noqa: F811
    i = env.item("a.mkv")
    held = Path(env.db.review_item(i).held_path)
    original = held.read_bytes()
    assert env.svc.delete(i).ok
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(original)
    assert env.svc.reset_marker(True).ok
    listed = env.svc.list_items()
    assert listed["untracked_files"] == 1 and listed["items"] == []
    assert env.db.review_item(i).status == "deleted"


def test_delete_keeps_row_locked_when_file_remains_after_unlink(env, monkeypatch):  # noqa: F811
    i = env.item("a.mkv")
    held = Path(env.db.review_item(i).held_path)
    remove = review_mod.os.remove

    def unlink_and_reappear(path, *args, **kwargs):
        if path == held:
            before = held.read_bytes()
            remove(path)
            held.write_bytes(before)
        else:
            remove(path, *args, **kwargs)

    monkeypatch.setattr(review_mod.os, "remove", unlink_and_reappear)
    result = env.svc.delete(i)
    assert not result.ok and "found after deletion" in result.reason
    assert env.db.review_item(i).status == "waiting" and env.db.review_item(i).locked
    assert held.exists()


# ---- minor 4: items belong to the waiting folder they were made for ---------------------

def test_items_carry_marker_id_and_takeover_blocks_old_ones(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples)
    i = a.item("a.mkv")
    assert a.db.review_item(i).marker_id == a.db.get_meta("review_marker") != ""
    held = Path(a.db.review_item(i).held_path)
    assert a.client.post("/api/review/reset-marker", json={"confirm": True}).status_code == 200
    row = a.db.review_item(i)
    assert row.status == "missing" and row.note == CHANGED_NOTE
    for path in (f"/api/review/{i}/delete", f"/api/review/{i}/restore"):
        r = a.client.post(path, json={"force": True})
        assert r.status_code == 409 and r.json()["detail"] == DIFFERENT_FOLDER
    a.client.get("/api/review")                                # the file is there: still blocked
    assert a.db.review_item(i).status == "missing" and held.exists()
    j = a.item("b.mkv")                                         # new items use the new id
    assert a.db.review_item(j).marker_id == a.db.get_meta("review_marker")
    assert a.client.post(f"/api/review/{j}/delete").status_code == 200
    assert held.exists()


def test_blank_marker_id_counts_as_current(env):  # noqa: F811
    i = env.item()
    env.db.update_review_item(i, marker_id="")
    assert env.svc.delete(i).ok


def test_old_review_table_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE review_items (id INTEGER PRIMARY KEY AUTOINCREMENT, source_path "
                "TEXT NOT NULL, final_path TEXT NOT NULL, held_path TEXT NOT NULL, original_size "
                "INTEGER NOT NULL DEFAULT 0, new_size INTEGER NOT NULL DEFAULT 0, created_at REAL "
                "NOT NULL, status TEXT NOT NULL DEFAULT 'waiting', note TEXT NOT NULL DEFAULT '', "
                "job_id INTEGER)")
    con.execute("INSERT INTO review_items (source_path, final_path, held_path, created_at) "
                "VALUES ('s','f','h',1.0)")
    con.commit()
    con.close()
    db = Database(path)
    (row,) = db.review_items()
    assert row.marker_id == "" and row.linked is False and row.status == "waiting"


# ---- minor 5: rows from earlier dev versions ----------------------------------------------

def test_rows_without_final_path_are_ignored_after_restart(tmp_path, env):  # noqa: F811
    held = env.review / "Library" / "x.mkv"
    held.parent.mkdir(parents=True)
    held.write_bytes(b"x" * 100)
    i = env.db.add_review_item("", "", held, 100, 0)
    db2 = Database(tmp_path / "forge.db")                       # next start-up, same database
    row = db2.review_item(i)
    assert row.status == "missing" and "earlier test version" in row.note
    svc = ReviewService(db2, env.settings)
    assert svc.delete(i, force=True).reason == NOT_RECORDED
    assert svc.restore(i).reason == NOT_RECORDED
    assert held.read_bytes() == b"x" * 100
    assert db2.review_bytes_saved() == 0


# ---- a stale row at the same held path never swallows a new original -----------------------

def _stale(qenv, status="missing", marker_id=""):
    held = qenv.review / "Library" / "a.mp4"
    i = qenv.db.add_review_item("old-src", "old-final", held, 10, 5)
    qenv.db.update_review_item(i, status=status, marker_id=marker_id)
    return i, held


@pytest.mark.parametrize("status,marker", [("missing", ""), ("waiting", "other-folder")])
def test_stale_row_at_same_path_is_superseded_by_new_item(qenv, status, marker):
    stale_id, held = _stale(qenv, status, marker)
    a = qenv.add("a.mp4")
    before = a.read_bytes()
    qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    items = {i.id: i for i in qenv.db.review_items()}
    new = [i for i in items.values() if i.id != stale_id]
    assert len(new) == 1 and new[0].status == "waiting" and Path(new[0].held_path) == held
    assert items[stale_id].status == "superseded"
    assert items[stale_id].note == "Replaced by a newer conversion."
    assert held.read_bytes() == before                        # the only copy is tracked
    svc = ReviewService(qenv.db, qenv.settings)
    assert not svc.delete(stale_id, force=True).ok            # the stale row is never deletable
    assert held.exists()
    assert svc.delete(new[0].id).ok and not held.exists()


def test_on_held_is_idempotent_for_a_live_item(qenv):
    held = qenv.review / "Library" / "a.mp4"
    held.parent.mkdir(parents=True)
    held.write_bytes(b"x" * 10)
    new = qenv.lib / "a.mkv"
    shutil.copy(qenv.hevc, new)
    for _ in range(3):
        qenv.queue._on_held(qenv.lib / "a.mp4", held, new, 10)
    items = qenv.db.review_items()
    assert len(items) == 1 and items[0].status == "waiting"


def test_settle_hold_reports_a_failed_aside_removal(qenv, monkeypatch):
    a = qenv.add("a.mp4")
    shutil.copy(qenv.hevc, qenv.lib / "a.mkv")
    aside = qenv.lib / "a.mp4.abcd1234.forge-hold"
    a.rename(aside)
    real = safemove.os.remove

    def picky(p, *args, **kw):
        if str(p).endswith(".forge-hold"):
            raise PermissionError("locked")
        return real(p, *args, **kw)

    monkeypatch.setattr(safemove.os, "remove", picky)
    report = []
    from zilcho_forge.convert import cleanup_stale_temp
    cleanup_stale_temp(qenv.settings.temp_dir, [qenv.lib], report, review_dir=qenv.review,
                       on_held=qenv.queue._on_held, is_ours=qenv.queue._is_ours)
    assert aside.exists()
    assert any("could not be removed" in r for r in report)
    assert not any(r.startswith("Moved") for r in report)
    monkeypatch.undo()
    qenv.queue.cleanup_temp()                                  # next start: reused, finished
    assert not aside.exists() and len(qenv.db.review_items()) == 1
