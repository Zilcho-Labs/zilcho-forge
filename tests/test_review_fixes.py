"""Review-fix tests: restore safety, held-copy checks, unmounted folder, hold-mode full check,
duplicate held files, crash-safe registration, orphans, start-up gate, linked originals."""
import os
import shutil
from pathlib import Path

import pytest

from tests.media import make_video
from tests.test_review import Env, env, samples  # noqa: F401  (fixtures)
from tests.test_review_queue import Api
from tests.test_review_queue import Env as QEnv
from zilcho_forge import convert as cv
from zilcho_forge import review as review_mod
from zilcho_forge import safemove
from zilcho_forge.config import Settings
from zilcho_forge.convert import ConvertResult, cleanup_stale_temp, convert_file
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions, JobQueue
from zilcho_forge.probe import probe
from zilcho_forge.review import (HELD_CHANGED, NOT_AVAILABLE, NOT_OURS, STARTING,
                                 ReviewService, configure_review_dir)


class Crash(BaseException):
    pass


@pytest.fixture
def qenv(tmp_path, samples):  # noqa: F811
    return QEnv(tmp_path, samples)


# ---- C1: restore never touches a video Forge did not make ------------------------------

def test_restore_refuses_when_final_was_replaced(env):  # noqa: F811
    i = env.item()
    final = env.lib / "Movies" / "a.mkv"
    shutil.copy(env.old, final)                    # e.g. an upgrade: a real video, other size
    upgraded = final.read_bytes()
    res = env.svc.restore(i)
    assert not res.ok and res.reason == NOT_OURS
    assert final.read_bytes() == upgraded
    assert Path(env.db.review_item(i).held_path).exists()
    assert env.db.review_item(i).status == "waiting"
    final.write_bytes(b"junk")
    assert env.svc.restore(i).reason == NOT_OURS and final.read_bytes() == b"junk"


def test_restore_different_name_refuses_replaced_final(env):  # noqa: F811
    i = env.item("a.mp4", final_rel="a.mkv")
    (env.lib / "a.mkv").write_bytes(b"someone else's file")
    assert env.svc.restore(i).reason == NOT_OURS
    assert (env.lib / "a.mkv").read_bytes() == b"someone else's file"
    assert not (env.lib / "a.mp4").exists()


def test_restore_same_name_aside_size_mismatch_rolls_back(env, monkeypatch):  # noqa: F811
    i = env.item()
    final = env.lib / "Movies" / "a.mkv"
    monkeypatch.setattr(ReviewService, "_new_is_good", lambda self, item: True)
    shutil.copy(env.old, final)                    # swapped in after the first check
    swapped = final.read_bytes()
    assert not env.svc.restore(i).ok
    assert final.read_bytes() == swapped           # put straight back
    assert not [p for p in env.lib.rglob("*") if ".forge-" in p.name]
    assert Path(env.db.review_item(i).held_path).exists()


def test_restore_different_name_final_changed_late_is_left_in_place(env, monkeypatch):  # noqa: F811
    i = env.item("a.mp4", final_rel="a.mkv")
    monkeypatch.setattr(ReviewService, "_new_is_good", lambda self, item: True)
    (env.lib / "a.mkv").write_bytes(b"changed")
    res = env.svc.restore(i)
    assert res.ok and (env.lib / "a.mkv").read_bytes() == b"changed"
    assert (env.lib / "a.mp4").read_bytes() == env.old.read_bytes()


# ---- I2: held copy must still have its recorded size -----------------------------------

def test_truncated_held_copy_blocks_delete_and_restore(env):  # noqa: F811
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    with open(held, "r+b") as f:
        f.truncate(100)
    final = env.lib / "Movies" / "a.mkv"
    good = final.read_bytes()
    for res in (env.svc.restore(i), env.svc.delete(i), env.svc.delete(i, force=True)):
        assert not res.ok and res.reason == HELD_CHANGED
    assert held.stat().st_size == 100 and final.read_bytes() == good
    assert env.db.review_item(i).status == "waiting"


# ---- I3: an unavailable waiting folder must not flip anything to missing ---------------

def test_unmounted_folder_marks_nothing_missing(env):  # noqa: F811
    i = env.item()
    shutil.rmtree(env.review)
    data = env.svc.list_items()
    assert data["ready"] is False and data["warning"] == NOT_AVAILABLE
    assert [x["status"] for x in data["items"]] == ["waiting"]
    for res in (env.svc.delete(i), env.svc.delete(i, force=True), env.svc.restore(i)):
        assert not res.ok and res.reason == NOT_AVAILABLE
    assert env.db.review_item(i).status == "waiting"


def test_missing_item_comes_back_when_file_reappears(env):  # noqa: F811
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    keep = held.read_bytes()
    held.unlink()
    assert env.svc.list_items()["items"][0]["status"] == "missing"
    held.write_bytes(b"short")                      # wrong size: stays missing
    assert env.svc.list_items()["items"][0]["status"] == "missing"
    held.write_bytes(keep)
    data = env.svc.list_items()
    assert data["items"][0]["status"] == "waiting" and data["count"] == 1
    assert env.svc.delete(i).ok


def test_api_reports_unavailable_folder(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples)
    a.item()
    shutil.rmtree(a.review)
    r = a.client.get("/api/review").json()
    assert r["ready"] is False and r["warning"] == NOT_AVAILABLE
    assert r["items"][0]["status"] == "waiting"
    assert a.client.post("/api/review/1/delete").status_code == 409


# ---- I4: hold mode runs the full decode check ------------------------------------------

def _fake(calls):
    def convert(src, codec, enc, temp, delete, threads, device=None, on_progress=None,
                should_cancel=None, full_check=False, **kw):
        calls.append({"full_check": full_check, "delete": delete, "kw": sorted(kw)})
        return ConvertResult(False, "stub")
    return convert


def test_hold_mode_uses_full_check(qenv):
    calls = []
    q = JobQueue(qenv.db, qenv.settings, convert=_fake(calls))
    q.enqueue([qenv.add("a.mp4")], JobOptions("hevc", "cpu"))
    q.run_once()
    assert calls[0]["full_check"] is True and "review_dir" in calls[0]["kw"]


def test_full_check_also_without_a_waiting_folder(qenv):
    calls = []
    qenv.settings.review_ready = False
    q = JobQueue(qenv.db, qenv.settings, convert=_fake(calls))
    q.enqueue([qenv.add("a.mp4")], JobOptions("hevc", "cpu"))
    q.run_once()
    assert calls[0]["full_check"] is True
    assert calls[0]["kw"] == ["hw_read", "on_stage", "score_quality"]  # no waiting-folder ones


# ---- I5: an identical file already in the waiting folder is reused ---------------------

def test_move_reuses_identical_target(tmp_path):
    src, wanted = tmp_path / "s.bin", tmp_path / "w" / "s.bin"
    wanted.parent.mkdir()
    src.write_bytes(b"x" * 3000)
    wanted.write_bytes(b"x" * 3000)
    placed, removed = safemove.move_to_review(src, wanted, is_ours=lambda p: True)
    assert placed == wanted and removed and not src.exists()
    assert [p.name for p in wanted.parent.iterdir()] == ["s.bin"]


def test_move_reuses_hard_linked_target(tmp_path):
    src, wanted = tmp_path / "s.bin", tmp_path / "w" / "s.bin"
    wanted.parent.mkdir()
    src.write_bytes(b"y" * 3000)
    try:
        os.link(src, wanted)
    except OSError:
        pytest.skip("hard links not available")
    placed, removed = safemove.move_to_review(src, wanted, is_ours=lambda p: True)
    assert placed == wanted and removed and not src.exists()
    assert wanted.read_bytes() == b"y" * 3000 and len(list(wanted.parent.iterdir())) == 1


def test_move_same_size_different_bytes_gets_suffix(tmp_path):
    src, wanted = tmp_path / "s.bin", tmp_path / "w" / "s.bin"
    wanted.parent.mkdir()
    src.write_bytes(b"a" * 3000)
    wanted.write_bytes(b"b" * 3000)
    placed, _ = safemove.move_to_review(src, wanted)
    assert placed.name == "s (2).bin" and wanted.read_bytes() == b"b" * 3000


def test_cleanup_reuses_duplicate_held_file_and_registers_once(qenv):
    a = qenv.add("Movies/a.mp4")
    new = qenv.lib / "Movies" / "a.mkv"
    shutil.copy(qenv.hevc, new)
    held = qenv.review / "Library" / "Movies" / "a.mp4"
    held.parent.mkdir(parents=True)
    shutil.copy(a, held)
    qenv.db.add_review_item(a, new, held, held.stat().st_size, new.stat().st_size)
    old = qenv.lib / "Movies" / "a.mp4.abcd1234.forge-hold"
    a.rename(old)
    qenv.queue.cleanup_temp()
    assert not old.exists()
    assert [p.name for p in held.parent.iterdir()] == ["a.mp4"]
    assert len(qenv.db.review_items()) == 1


# ---- I6: crash-safe registration and orphan reconciliation -----------------------------

def test_crash_between_copy_and_remove_keeps_everything_recoverable(qenv, monkeypatch):
    a = qenv.add("Movies/a.mp4")
    before = a.read_bytes()
    real = cv.move_to_review

    def crashy(src, wanted, before_remove=None, **kw):
        def stop(placed):
            before_remove(placed)
            raise Crash()
        return real(src, wanted, before_remove=stop, **kw)

    monkeypatch.setattr(cv, "move_to_review", crashy)
    qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    with pytest.raises(Crash):
        qenv.queue.run_once()
    (item,) = qenv.db.review_items()                  # registered BEFORE the aside went
    held = Path(item.held_path)
    assert held.read_bytes() == before
    assert len(list((qenv.lib / "Movies").glob("*.forge-hold"))) == 1
    monkeypatch.undo()
    qenv.queue.cleanup_temp()                          # start-up after the crash
    assert not list(qenv.lib.rglob("*.forge-hold"))
    assert [p.name for p in held.parent.iterdir()] == ["a.mp4"]   # reused, no "(2)"
    assert len(qenv.db.review_items()) == 1 and held.read_bytes() == before


# ---- I7: nothing is deleted or restored before start-up cleanup is done -----------------

def test_service_waits_for_startup(env):  # noqa: F811
    import threading
    i = env.item()
    gate = threading.Event()
    svc = ReviewService(env.db, env.settings, gate)
    for res in (svc.delete(i), svc.restore(i)):
        assert not res.ok and res.reason == STARTING and res.code == "starting"
    assert Path(env.db.review_item(i).held_path).exists()
    gate.set()
    assert svc.delete(i).ok


def test_queue_start_clears_and_sets_startup_done(qenv):
    q = qenv.queue
    assert q.startup_done.is_set()                     # never started: treated as done
    q.start()
    assert q.startup_done.wait(10)
    q.stop()


def test_api_blocks_until_startup_done(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples)
    i = a.item()
    a.app.state.queue.startup_done.clear()
    for path in (f"/api/review/{i}/delete", f"/api/review/{i}/restore"):
        r = a.client.post(path)
        assert r.status_code == 409 and r.json()["detail"] == "Still starting up. Try again in a moment."
    assert a.client.post("/api/review/delete", json={"ids": [i]}).json()["results"][0]["ok"] is False
    a.app.state.queue.startup_done.set()
    assert a.client.post(f"/api/review/{i}/delete").status_code == 200


# ---- minor ---------------------------------------------------------------------------

def test_linked_original_warns_and_never_counts_as_saved(qenv):
    a = qenv.add("a.mp4")
    try:
        os.link(a, qenv.lib / "other-copy.mp4")
    except OSError:
        pytest.skip("hard links not available")
    qenv.db.upsert_file(probe(a))
    qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    (jid,) = [j.id for j in qenv.db.jobs()]
    assert any("linked to another copy" in w for w in qenv.db.job(jid).warnings)
    (item,) = qenv.db.review_items()
    assert item.linked is True
    assert ReviewService(qenv.db, qenv.settings).delete(item.id).ok
    assert qenv.queue.stats()["bytes_saved_total"] == 0


def test_relative_review_dir_is_rejected(tmp_path):
    s = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t", review_dir=Path("review"))
    with pytest.raises(ValueError, match="REVIEW_DIR must be a full folder path"):
        configure_review_dir(s)


def test_failed_removal_of_held_after_restore_sets_note_keeps_restored(env, monkeypatch):  # noqa: F811
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    real = os.remove

    def picky(p, *a, **k):
        if Path(p) == held:
            raise PermissionError("locked")
        return real(p, *a, **k)

    monkeypatch.setattr(review_mod.os, "remove", picky)
    res = env.svc.restore(i)
    assert res.ok
    row = env.db.review_item(i)
    assert row.status == "restored"
    assert "The old copy could not be removed from the waiting folder." in row.note
    assert (env.lib / "Movies" / "a.mkv").read_bytes() == env.old.read_bytes()


# ---- crash recovery of a half-finished same-name restore -------------------------------

def test_settle_new_gives_converted_file_its_name_back(tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    conv = make_video(lib / "a.mkv", "hevc", seconds=1)
    data = conv.read_bytes()
    aside = lib / "a.mkv.abcd1234.forge-new"
    conv.rename(aside)
    (lib / "a.mkv.abcd1234.forge-tmp").write_bytes(b"staged original")
    report = []
    cleanup_stale_temp(tmp_path / "temp", [lib], report)
    assert (lib / "a.mkv").read_bytes() == data
    assert not aside.exists() and not list(lib.glob("*.forge-tmp"))
    assert any("Put the converted video back" in r for r in report)


def test_settle_new_leaves_aside_when_name_is_taken(tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    (lib / "a.mkv").write_bytes(b"original already back")
    aside = lib / "a.mkv.abcd1234.forge-new"
    aside.write_bytes(b"converted")
    report = []
    cleanup_stale_temp(tmp_path / "temp", [lib], report)
    assert aside.read_bytes() == b"converted"
    assert (lib / "a.mkv").read_bytes() == b"original already back"
    assert any("alone" in r for r in report)
