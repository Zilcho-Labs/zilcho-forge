"""Hold asides (.forge-hold) are never deleted; stale items are not ours; unmapped folders."""
import os
import shutil
from pathlib import Path

import pytest

from tests.media import make_video
from tests.test_review import Env, env, samples  # noqa: F401  (fixtures)
from tests.test_review_queue import Api
from tests.test_review_queue import Env as QEnv
from zilcho_forge import review as review_mod
from zilcho_forge.config import Settings, load_settings
from zilcho_forge.convert import cleanup_stale_temp
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions, JobQueue
from zilcho_forge.review import (MARKER_NAME, MARKER_WARNING, NOT_MOUNTED, RESET_BLOCKED,
                                 configure_review_dir)
from zilcho_forge.scanner import _is_candidate


@pytest.fixture
def qenv(tmp_path, samples):  # noqa: F811
    return QEnv(tmp_path, samples)


def _all_bytes(*folders):
    return [p.read_bytes() for f in folders for p in Path(f).rglob("*")
            if p.is_file() and p.name != MARKER_NAME]


# ---- I1: a hold aside is never deleted --------------------------------------------------

def test_registration_failure_then_review_dir_cleared_keeps_original(qenv, monkeypatch):
    a = qenv.add("a.mp4")
    before = a.read_bytes()
    monkeypatch.setattr(qenv.queue, "_on_held",
                        lambda *x, **k: (_ for _ in ()).throw(RuntimeError("locked")))
    qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    monkeypatch.undo()
    qenv.settings.review_dir = None                   # the user clears REVIEW_DIR
    qenv.settings.review_ready = False
    qenv.queue.cleanup_temp()
    assert (qenv.lib / "a.mp4.original").read_bytes() == before
    assert (qenv.lib / "a.mkv").exists()


@pytest.mark.parametrize("state", ["off", "unwritable", "marker", "foreign", "ready_move_fails",
                                   "ready"])
def test_hold_aside_is_never_deleted_in_any_state(qenv, monkeypatch, state):
    a = qenv.add("a.mp4")
    shutil.copy(qenv.hevc, qenv.lib / "a.mkv")
    aside = qenv.lib / "a.mp4.abcd1234.forge-hold"
    a.rename(aside)
    before = aside.read_bytes()
    if state == "off":
        qenv.settings.review_dir, qenv.settings.review_ready = None, False
    elif state == "unwritable":
        shutil.rmtree(qenv.review)
    elif state == "marker":
        (qenv.review / MARKER_NAME).unlink()
        qenv.db.add_review_item("x", "y", qenv.review / "h.mkv", 1, 1)
    elif state == "foreign":
        (qenv.review / MARKER_NAME).unlink()
        qenv.db._conn.execute("DELETE FROM meta")      # nothing recorded: a never-used folder
        qenv.db._conn.commit()
        (qenv.review / "theirs.txt").write_bytes(b"t")
    elif state == "ready_move_fails":
        from zilcho_forge import convert as cv
        monkeypatch.setattr(cv, "move_to_review",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    qenv.queue.cleanup_temp()
    assert not aside.exists()
    assert before in _all_bytes(qenv.lib, qenv.review)
    if state == "ready":
        assert qenv.db.review_items() and not list(qenv.lib.glob("*.original"))
    else:
        assert (qenv.lib / "a.mp4.original").read_bytes() == before


def test_hold_aside_with_bad_final_restores_original_name(qenv):
    a = qenv.add("a.mp4")
    aside = qenv.lib / "a.mp4.abcd1234.forge-hold"
    before = a.read_bytes()
    a.rename(aside)                                   # crashed before the new file existed
    qenv.queue.cleanup_temp()
    assert (qenv.lib / "a.mp4").read_bytes() == before and not aside.exists()


def test_hold_aside_original_name_taken_uses_tagged_name(tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    make_video(lib / "a.mkv", "hevc", seconds=1)
    (lib / "a.mp4.original").write_bytes(b"someone's")
    aside = lib / "a.mp4.abcd1234.forge-hold"
    aside.write_bytes(b"old")
    cleanup_stale_temp(tmp_path / "t", [lib])
    assert (lib / "a.mp4.original").read_bytes() == b"someone's"
    assert (lib / "a.mp4.abcd1234.original").read_bytes() == b"old"


def test_delete_mode_old_aside_behaviour_unchanged(qenv):
    shutil.copy(qenv.hevc, qenv.lib / "a.mkv")
    old = qenv.lib / "a.mp4.abcd1234.forge-old"
    old.write_bytes(b"old")
    qenv.queue.cleanup_temp()                          # even with a ready waiting folder
    assert not old.exists() and not list(qenv.lib.glob("*.original"))
    assert qenv.db.review_items() == []


def test_hold_mode_uses_the_hold_mark_and_scanner_ignores_it(qenv, monkeypatch):
    from zilcho_forge import convert as cv
    seen = []
    real = cv.move_to_review
    monkeypatch.setattr(cv, "move_to_review", lambda src, *a, **k: (seen.append(src.name),
                                                                    real(src, *a, **k))[1])
    a = qenv.add("a.mp4")
    qenv.queue.enqueue([a], JobOptions("hevc", "cpu"))
    qenv.queue.run_once()
    assert seen and seen[0].endswith(".forge-hold")
    assert _is_candidate("a.mp4.abcd1234.forge-hold") is False


# ---- I2: only live items of the current folder are "ours" -------------------------------

def test_is_ours_requires_live_current_item(qenv):
    q, db = qenv.queue, qenv.db
    held = qenv.review / "Library" / "a.mp4"
    i = db.add_review_item("s", "f", held, 5, 5)
    assert q._is_ours(held) is True
    db.update_review_item(i, status="missing")
    assert q._is_ours(held) is False
    db.update_review_item(i, status="waiting", marker_id="old-folder")
    assert q._is_ours(held) is False
    db.update_review_item(i, marker_id="")
    assert q._is_ours(held) is True
    db.update_review_item(i, final_path="")
    assert q._is_ours(held) is False


def test_takeover_never_reuses_old_folder_file(tmp_path, samples):  # noqa: F811
    a = Api(tmp_path, samples)
    old = a.item("a.mkv")
    old_held = Path(a.db.review_item(old).held_path)
    assert a.client.post("/api/review/reset-marker", json={"confirm": True}).status_code == 200
    src = a.lib / "a.mkv"
    src.unlink()
    shutil.copy(a.h264, src)                              # same bytes as the old held file
    a.db.upsert_file(probe_of(src))
    q = a.app.state.queue
    q.enqueue([src], JobOptions("hevc", "cpu"))
    q.run_once()
    items = {i.id: i for i in a.db.review_items()}
    new = [i for i in items.values() if i.id != old][0]
    assert Path(new.held_path) == old_held.with_name("a (2).mkv")
    assert Path(new.held_path).read_bytes() == a.h264.read_bytes()
    assert old_held.exists() and items[old].status == "missing"
    assert new.status == "waiting" and new.marker_id == a.db.get_meta("review_marker")


def probe_of(p):
    from zilcho_forge.probe import probe
    return probe(p)


# ---- wording ---------------------------------------------------------------------------

def test_warning_wording_names_the_ui_button():
    assert MARKER_WARNING.endswith(
        "If you deliberately chose this folder, press 'Reset Waiting Folder Check' to take it "
        "over.")
    assert "looks empty or different" in MARKER_WARNING
    assert "Reset Waiting Folder Check" in RESET_BLOCKED


# ---- REVIEW_REQUIRE_MOUNT ---------------------------------------------------------------

def _mount_settings(tmp_path, require=True):
    lib = tmp_path / "Library"
    lib.mkdir(exist_ok=True)
    return Settings(config_dir=tmp_path, temp_dir=tmp_path / "t", library_roots=[lib],
                    review_dir=tmp_path / "review", review_require_mount=require)


def test_unmapped_folder_is_not_ready_and_falls_back(tmp_path, samples, monkeypatch):  # noqa: F811
    monkeypatch.setattr(review_mod, "_IS_WINDOWS", False)
    monkeypatch.setattr(review_mod, "_device_of", lambda p: 1)       # same device as "/"
    monkeypatch.setattr(review_mod.os.path, "ismount", lambda p: False)
    s = _mount_settings(tmp_path)
    configure_review_dir(s)
    assert s.review_ready is False and s.review_warning == NOT_MOUNTED
    db = Database(tmp_path / "x.db")
    assert review_mod.review_status(s, db) == ("unwritable", NOT_MOUNTED)
    lib = s.library_roots[0]
    src = lib / "a.mkv"
    shutil.copy(samples[0], src)
    db.upsert_file(probe_of(src))
    q = JobQueue(db, s)
    q.enqueue([src], JobOptions("hevc", "cpu"))
    q.run_once()
    assert (lib / "a.mkv.original").exists() and db.review_items() == []


def test_mapped_folder_is_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(review_mod, "_IS_WINDOWS", False)
    monkeypatch.setattr(review_mod.os.path, "ismount", lambda p: False)
    monkeypatch.setattr(review_mod, "_device_of",
                        lambda p: 2 if "review" in str(p) else 1)   # a different device
    s = _mount_settings(tmp_path)
    configure_review_dir(s)
    assert s.review_ready is True and s.review_warning == ""
    assert review_mod.review_status(s, Database(tmp_path / "x.db"))[0] == "ready"


def test_mount_point_is_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(review_mod, "_IS_WINDOWS", False)
    monkeypatch.setattr(review_mod, "_device_of", lambda p: 1)
    monkeypatch.setattr(review_mod.os.path, "ismount", lambda p: str(p).endswith("review"))
    s = _mount_settings(tmp_path)
    configure_review_dir(s)
    assert s.review_ready is True


def test_env_unset_means_no_mount_check(tmp_path, monkeypatch):
    monkeypatch.setattr(review_mod, "_IS_WINDOWS", False)
    monkeypatch.setattr(review_mod, "_device_of", lambda p: 1)
    monkeypatch.setattr(review_mod.os.path, "ismount", lambda p: False)
    s = _mount_settings(tmp_path, require=False)
    configure_review_dir(s)
    assert s.review_ready is True


def test_require_mount_env_parsing_and_windows_skip(tmp_path, monkeypatch):
    assert load_settings({"REVIEW_REQUIRE_MOUNT": "1"}).review_require_mount is True
    assert load_settings({"REVIEW_REQUIRE_MOUNT": "0"}).review_require_mount is False
    assert load_settings({}).review_require_mount is False
    monkeypatch.setattr(review_mod, "_IS_WINDOWS", True)
    s = _mount_settings(tmp_path)
    configure_review_dir(s)
    assert s.review_ready is True                         # not checked on Windows


def test_unmapped_warning_shows_in_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from zilcho_forge.main import create_app
    monkeypatch.setattr(review_mod, "_IS_WINDOWS", False)
    monkeypatch.setattr(review_mod, "_device_of", lambda p: 1)
    monkeypatch.setattr(review_mod.os.path, "ismount", lambda p: False)
    s = _mount_settings(tmp_path)
    s.config_dir = tmp_path / "cfg"
    c = TestClient(create_app(s, detect=lambda: []))
    j = c.get("/api/settings").json()
    assert j["review_ready"] is False and j["review_warning"] == NOT_MOUNTED
