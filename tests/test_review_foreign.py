"""Forge never auto-registers files it did not put in the waiting folder."""
import shutil
from pathlib import Path

import pytest

from tests.test_review import Env, env, samples  # noqa: F401  (fixtures)
from tests.test_review_queue import Api
from tests.test_review_queue import Env as QEnv
from zilcho_forge import convert as cv
from zilcho_forge import review as review_mod
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.probe import probe
from zilcho_forge.review import (FOREIGN_WARNING, HELD_CHANGED, MARKER_META, MARKER_NAME,
                                 MARKER_WARNING, RESET_BLOCKED, count_untracked)


class Crash(BaseException):
    pass


@pytest.fixture
def qenv(tmp_path, samples):  # noqa: F811
    return QEnv(tmp_path, samples)


def _foreign_api(tmp_path, samples):  # noqa: F811
    """An API whose waiting folder is an existing folder full of someone's files."""
    keep = tmp_path / "waiting"
    (keep / "sub").mkdir(parents=True)
    (keep / "backup.mkv").write_bytes(b"precious backup")
    (keep / "sub" / "notes.txt").write_bytes(b"notes")
    return Api(tmp_path, samples), keep


def test_non_empty_folder_is_not_ready_and_nothing_is_registered(tmp_path, samples):  # noqa: F811
    a, keep = _foreign_api(tmp_path, samples)
    r = a.client.get("/api/review").json()
    assert r["ready"] is False and r["warning"] == FOREIGN_WARNING and r["items"] == []
    assert r["untracked_files"] == 2 and "no active review entry for 2 files" in r["untracked_note"]
    assert not (keep / MARKER_NAME).exists() and a.db.get_meta(MARKER_META) is None
    assert a.db.review_items() == []
    # nothing in there can be deleted or restored through the app: they are not items
    res = a.client.post("/api/review/delete", json={"ids": [1, 2, 3], "force": True}).json()
    assert [x["ok"] for x in res["results"]] == [False, False, False]
    assert a.client.post("/api/review/1/restore").status_code == 404
    assert (keep / "backup.mkv").read_bytes() == b"precious backup"
    assert (keep / "sub" / "notes.txt").read_bytes() == b"notes"


def test_jobs_are_refused_with_foreign_folder_even_ones_from_0_1(tmp_path, samples):  # noqa: F811
    a, keep = _foreign_api(tmp_path, samples)
    src = a.lib / "a.mp4"
    shutil.copy(a.h264, src)
    a.db.upsert_file(probe(src))
    q = a.app.state.queue
    (jid,) = q.enqueue([src], JobOptions("hevc", "cpu"))
    q.run_once()
    job = a.db.job(jid)
    assert job.status == "failed" and job.reason == FOREIGN_WARNING
    assert src.exists() and not list(a.lib.glob("*.original")) and not (a.lib / "a.mkv").exists()
    (jid,) = q.enqueue([src], JobOptions("hevc", "cpu"))
    a.db.update_job(jid, delete_original=1)
    q.run_once()
    assert a.db.job(jid).status == "failed" and src.exists()
    assert (keep / "backup.mkv").read_bytes() == b"precious backup"


def test_existing_marker_with_empty_db_is_never_adopted(tmp_path, samples):  # noqa: F811
    keep = tmp_path / "waiting"
    keep.mkdir()
    (keep / MARKER_NAME).write_text("another forge")
    a = Api(tmp_path, samples)
    r = a.client.get("/api/review").json()
    assert r["ready"] is False and r["warning"] == MARKER_WARNING
    assert a.db.get_meta(MARKER_META) is None
    assert (keep / MARKER_NAME).read_text() == "another forge"


def test_reset_marker_takes_over_folder_writing_only_the_marker(tmp_path, samples):  # noqa: F811
    a, keep = _foreign_api(tmp_path, samples)
    r = a.client.post("/api/review/reset-marker")
    assert r.status_code == 409 and r.json()["detail"] == RESET_BLOCKED
    assert not (keep / MARKER_NAME).exists()
    r = a.client.post("/api/review/reset-marker", json={"confirm": True})
    assert r.status_code == 200
    assert sorted(p.name for p in keep.iterdir()) == [MARKER_NAME, "backup.mkv", "sub"]
    assert a.db.review_items() == []                         # files are NOT registered
    j = a.client.get("/api/review").json()
    assert j["ready"] is True and j["items"] == [] and j["untracked_files"] == 2
    assert a.client.post("/api/review/delete", json={"ids": [1], "force": True}).json()["deleted"] == 0
    assert (keep / "backup.mkv").read_bytes() == b"precious backup"


def test_untracked_count_ignores_own_files_and_empty_dirs(env):  # noqa: F811
    env.item("a.mkv")
    (env.review / "Library" / "empty").mkdir()
    (env.review / "x.mkv.deadbeef.forge-tmp").write_bytes(b"t")
    (env.review / ".forge-write-test-1234abcd").write_bytes(b"t")
    assert count_untracked(env.db, env.review) == 0
    (env.review / "Library" / "stray.mkv").write_bytes(b"s")
    (env.review / "other.txt").write_bytes(b"s")
    assert count_untracked(env.db, env.review) == 2
    data = env.svc.list_items()
    assert data["untracked_files"] == 2 and data["count"] == 1
    assert env.svc.delete(1).ok                              # deleting tracked leaves the rest
    assert (env.review / "other.txt").exists() and (env.review / "Library" / "stray.mkv").exists()


def test_startup_settle_registers_before_removing_the_aside(qenv, monkeypatch):
    a = qenv.add("Movies/a.mp4")
    before = a.read_bytes()
    new = qenv.lib / "Movies" / "a.mkv"
    shutil.copy(qenv.hevc, new)
    old = qenv.lib / "Movies" / "a.mp4.abcd1234.forge-hold"
    a.rename(old)
    real = cv.move_to_review

    def crashy(src, wanted, before_remove=None, **kw):
        def stop(placed):
            before_remove(placed)
            raise Crash()
        return real(src, wanted, before_remove=stop, **kw)

    monkeypatch.setattr(cv, "move_to_review", crashy)
    with pytest.raises(Crash):
        qenv.queue.cleanup_temp()
    (item,) = qenv.db.review_items()                          # recorded before the removal
    assert old.read_bytes() == before and Path(item.held_path).read_bytes() == before
    monkeypatch.undo()
    qenv.queue.cleanup_temp()
    assert not old.exists() and len(qenv.db.review_items()) == 1
    assert [p.name for p in Path(item.held_path).parent.iterdir()] == ["a.mp4"]


def test_status_check_is_cached_for_list_calls_only(env, monkeypatch):  # noqa: F811
    i = env.item()
    clock = [1000.0]
    monkeypatch.setattr(review_mod, "STATUS_TTL", 60.0)
    monkeypatch.setattr(review_mod.time, "monotonic", lambda: clock[0])
    review_mod.invalidate_status_cache()
    assert env.svc.list_items()["ready"] is True
    (env.review / MARKER_NAME).unlink()
    assert env.svc.list_items()["ready"] is True              # cached, no new disk probe
    clock[0] += 30
    assert env.svc.list_items()["ready"] is True
    assert env.svc.delete(i).reason == MARKER_WARNING         # deleting always checks afresh
    clock[0] += 31
    assert env.svc.list_items()["ready"] is False


def test_stale_cached_ready_never_marks_items_missing(env, monkeypatch):  # noqa: F811
    env.item()
    monkeypatch.setattr(review_mod, "STATUS_TTL", 60.0)
    review_mod.invalidate_status_cache()
    assert env.svc.list_items()["ready"] is True
    shutil.rmtree(env.review)                                 # drive vanishes within the TTL
    assert env.svc.list_items()["items"][0]["status"] == "waiting"


def test_size_errors_become_plain_answers_not_crashes(env, monkeypatch):  # noqa: F811
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    real = review_mod.os.path.getsize

    def picky(p):
        if Path(p) == held:
            raise PermissionError("locked")
        return real(p)

    monkeypatch.setattr(review_mod.os.path, "getsize", picky)
    for res in (env.svc.delete(i), env.svc.restore(i)):
        assert not res.ok and res.reason == HELD_CHANGED
    assert env.svc.list_items()["items"][0]["held_present"] is False
    monkeypatch.undo()
    assert held.exists()
