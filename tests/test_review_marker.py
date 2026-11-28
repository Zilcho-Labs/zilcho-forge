"""Waiting-folder readiness marker: a wrong or empty-but-writable folder must never be used."""
import shutil
from pathlib import Path

import pytest

from tests.test_review import Env, env, samples  # noqa: F401  (fixtures)
from tests.test_review_queue import Api
from tests.test_review_queue import Env as QEnv
from zilcho_forge.config import Settings
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.review import (MARKER_META, MARKER_NAME, MARKER_WARNING, RESET_BLOCKED,
                                 configure_review_dir, review_status)
from zilcho_forge.scanner import _is_candidate


@pytest.fixture
def qenv(tmp_path, samples):  # noqa: F811
    return QEnv(tmp_path, samples)


def _marker(e) -> Path:
    return e.review / MARKER_NAME


def test_normal_startup_creates_and_records_marker(env):  # noqa: F811
    assert _marker(env).read_text().strip() == env.db.get_meta(MARKER_META) != ""
    assert env.svc.list_items()["ready"] is True


def test_create_app_creates_marker(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples)
    assert (a.review / MARKER_NAME).is_file()
    assert a.db.get_meta(MARKER_META) == (a.review / MARKER_NAME).read_text().strip()


def test_fresh_empty_folder_without_recorded_marker_gets_one(tmp_path):
    s = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t", review_dir=tmp_path / "w")
    configure_review_dir(s)
    db = Database(tmp_path / "x.db")
    assert not (tmp_path / "w" / MARKER_NAME).exists()
    assert review_status(s, db) == ("ready", "")
    assert (tmp_path / "w" / MARKER_NAME).is_file()


def test_marker_removed_with_items_waiting_is_not_ready_and_nothing_goes_missing(env):  # noqa: F811
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    _marker(env).unlink()
    data = env.svc.list_items()
    assert data["ready"] is False and data["warning"] == MARKER_WARNING
    assert [x["status"] for x in data["items"]] == ["waiting"]
    held.unlink()                                  # even a really absent file is not flagged
    assert env.svc.list_items()["items"][0]["status"] == "waiting"
    for res in (env.svc.delete(i), env.svc.delete(i, force=True), env.svc.restore(i)):
        assert not res.ok and res.reason == MARKER_WARNING
    assert env.db.review_item(i).status == "waiting"


def test_marker_back_makes_it_ready_again(env):  # noqa: F811
    i = env.item()
    keep = _marker(env).read_text()
    _marker(env).unlink()
    assert env.svc.list_items()["ready"] is False
    _marker(env).write_text(keep)
    assert env.svc.list_items()["ready"] is True
    assert env.svc.delete(i).ok


def test_different_marker_is_not_ready(env):  # noqa: F811
    env.item()
    _marker(env).write_text("some other folder")
    assert review_status(env.settings, env.db) == ("marker", MARKER_WARNING)


def test_recorded_marker_but_file_gone_is_not_ready_even_without_items(env):  # noqa: F811
    _marker(env).unlink()
    assert review_status(env.settings, env.db)[0] == "marker"


def test_hold_job_is_refused_when_marker_wrong_and_original_untouched(qenv):
    a = qenv.add("a.mp4")
    before = a.read_bytes()
    qenv.db.add_review_item("x", "y", qenv.review / "held.mkv", 1, 1)   # something is waiting
    _marker(qenv).unlink()
    (jid,) = qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    job = qenv.db.job(jid)
    assert job.status == "failed" and job.reason == MARKER_WARNING
    assert a.read_bytes() == before
    assert sorted(p.name for p in qenv.lib.iterdir()) == ["a.mp4"]       # no .original, no mkv
    assert not [p for p in qenv.review.rglob("*") if p.is_file()]


def test_unwritable_folder_at_run_time_falls_back_to_original_file(qenv):
    a = qenv.add("a.mkv")
    shutil.rmtree(qenv.review)
    qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    assert (qenv.lib / "a.mkv.original").exists() and qenv.db.review_items() == []
    assert not qenv.review.exists()


def test_delete_job_from_0_1_is_refused_when_marker_wrong(qenv):
    a = qenv.add("a.mp4")
    before = a.read_bytes()
    qenv.db.add_review_item("x", "y", qenv.review / "held.mkv", 1, 1)
    _marker(qenv).unlink()
    (jid,) = qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.db.update_job(jid, delete_original=1)
    qenv.queue.run_once()
    assert qenv.db.job(jid).status == "failed" and a.read_bytes() == before


def test_startup_cleanup_keeps_hold_aside_as_original_when_marker_wrong(qenv):
    qenv.add("a.mp4")
    shutil.copy(qenv.hevc, qenv.lib / "a.mkv")
    old = qenv.lib / "a.mp4.abcd1234.forge-hold"
    (qenv.lib / "a.mp4").rename(old)
    qenv.db.add_review_item("x", "y", qenv.review / "held.mkv", 1, 1)
    _marker(qenv).unlink()
    before = old.read_bytes()
    qenv.queue.cleanup_temp()
    assert not old.exists() and (qenv.lib / "a.mp4.original").read_bytes() == before
    assert not [p for p in qenv.review.rglob("*") if p.is_file()]


def test_scanner_ignores_marker_name():
    assert _is_candidate(MARKER_NAME) is False


def test_reset_marker_rules(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples)
    i = a.item()
    (a.review / MARKER_NAME).unlink()
    r = a.client.post("/api/review/reset-marker")
    assert r.status_code == 409 and r.json()["detail"] == RESET_BLOCKED
    assert a.client.get("/api/review").json()["ready"] is False
    r = a.client.post("/api/review/reset-marker", json={"confirm": True})
    assert r.status_code == 200
    assert a.client.get("/api/review").json()["ready"] is True
    # the old item now belongs to the old folder: blocked, never deleted
    assert a.client.post(f"/api/review/{i}/delete").status_code == 409
    assert a.db.review_item(i).status == "missing"
    assert Path(a.db.review_item(i).held_path).exists()
    # with nothing waiting or listed, no confirmation is needed
    a.db.update_review_item(i, status="deleted")
    (a.review / MARKER_NAME).unlink()
    shutil.rmtree(a.review / "Library")
    assert a.client.post("/api/review/reset-marker").status_code == 200
    assert (a.review / MARKER_NAME).is_file()


def test_reset_marker_needs_a_configured_folder(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples, configured=False)
    assert a.client.post("/api/review/reset-marker", json={"confirm": True}).status_code == 409
