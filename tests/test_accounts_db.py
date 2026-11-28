"""Accounts, sign-ins and links in the database, and who added each job."""
import shutil
import sqlite3

import pytest

from media import make_video
from zilcho_forge.config import Settings
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions, JobQueue
from zilcho_forge.probe import probe

# the jobs table exactly as 0.8 made it
JOBS_0_8 = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, codec TEXT NOT NULL,
    encoder_id TEXT NOT NULL, delete_original INTEGER NOT NULL, device TEXT,
    priority INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '', warnings TEXT NOT NULL DEFAULT '[]',
    bytes_saved INTEGER NOT NULL DEFAULT 0, original_size INTEGER NOT NULL DEFAULT 0,
    new_size INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, started_at REAL,
    finished_at REAL, options TEXT NOT NULL DEFAULT '{}',
    archived INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL DEFAULT '', quality REAL,
    quality_note TEXT NOT NULL DEFAULT '', subs_state TEXT NOT NULL DEFAULT '',
    subs_id TEXT NOT NULL DEFAULT '', subs_path TEXT NOT NULL DEFAULT '',
    subs_note TEXT NOT NULL DEFAULT '', subs_since REAL,
    subs_tries INTEGER NOT NULL DEFAULT 0
)
"""


def add_user(db, name, **more):
    fields = {"username": name, "name": name.title(), "role": "user", "password": "x",
              "created_at": 1.0}
    return db.add_user(**{**fields, **more})


def test_upgrade_from_0_8(tmp_path):
    old = sqlite3.connect(tmp_path / "forge.db")
    old.execute(JOBS_0_8)
    for status in ("queued", "done"):
        old.execute("INSERT INTO jobs (path, codec, encoder_id, delete_original, status, "
                    "created_at) VALUES (?, 'hevc', 'cpu', 0, ?, 1)",
                    (f"/m/{status}.mkv", status))
    old.commit()
    old.close()
    db = Database(tmp_path / "forge.db")
    assert [(j.status, j.user_id, j.user_name) for j in db.jobs()] == [
        ("queued", None, ""), ("done", None, "")]
    new = db.add_job("/m/new.mkv", "hevc", "cpu", False, None, 0, 5, user_id=7,
                     user_name="Sam")
    assert (db.job(new).user_id, db.job(new).user_name) == (7, "Sam")


def test_usernames_ignore_case(tmp_path):
    db = Database(tmp_path / "forge.db")
    number = add_user(db, "Sam")
    with pytest.raises(sqlite3.IntegrityError):
        add_user(db, "sam")
    assert db.user_by_name("SAM")["id"] == number


def test_one_email_each_but_many_without(tmp_path):
    db = Database(tmp_path / "forge.db")
    add_user(db, "a")
    add_user(db, "b")  # two accounts without an email are fine
    add_user(db, "c", email="c@example.com")
    with pytest.raises(sqlite3.IntegrityError):
        add_user(db, "d", email="C@Example.com")
    assert db.user_by_email("C@EXAMPLE.COM")["username"] == "c"
    assert db.user_by_email("") is None


def test_only_known_columns_change(tmp_path):
    db = Database(tmp_path / "forge.db")
    number = add_user(db, "sam")
    db.update_user(number, name="Samantha", enabled=0)
    assert db.user(number)["name"] == "Samantha"
    with pytest.raises(ValueError):
        db.update_user(number, id=5)


def test_numbers_are_never_reused(tmp_path):
    db = Database(tmp_path / "forge.db")
    first = add_user(db, "a")
    db.delete_user(first)
    assert add_user(db, "b") > first


def test_delete_user(tmp_path):
    db = Database(tmp_path / "forge.db")
    number = add_user(db, "sam")
    db.add_session("s", number, 1.0, False)
    db.add_reset_link("l", number, 1.0, 100.0)
    job = db.add_job("/m/a.mkv", "hevc", "cpu", False, None, 0, 5, user_id=number,
                     user_name="Sam")
    db.delete_user(number)
    assert db.user(number) is None and db.session("s") is None and db.reset_link("l") is None
    assert (db.job(job).user_id, db.job(job).user_name) == (None, "Sam")


def test_sessions_links_and_failures(tmp_path):
    db = Database(tmp_path / "forge.db")
    number = add_user(db, "sam")
    db.add_session("keep", number, 1.0, False)
    db.add_session("other", number, 1.0, True)
    assert db.session("other")["pending"] == 1
    db.confirm_session("other")
    db.touch_session("other", 9.0)
    assert (db.session("other")["pending"], db.session("other")["last_used"]) == (0, 9.0)
    db.delete_user_sessions(number, keep="keep")
    assert db.session("keep") and db.session("other") is None
    db.delete_session("keep")
    assert db.session("keep") is None

    db.add_reset_link("one", number, 10.0, 99.0)
    db.add_reset_link("two", number, 20.0, 99.0)
    assert db.count_reset_links(number, 15.0) == 1
    db.expire_reset_links(number)  # they stay counted, but no longer work
    assert db.reset_link("one")["expires"] == 0 and db.count_reset_links(number, 0) == 2
    db.delete_reset_links(number)
    assert db.reset_link("two") is None

    db.add_failure("sam", "1.1.1.1", 5.0)
    db.add_failure("sam", "2.2.2.2", 50.0)
    db.add_failure("ann", "1.1.1.1", 50.0)
    assert [f["address"] for f in db.failures("sam", 10.0)] == ["2.2.2.2"]
    db.prune_failures(10.0)
    assert len(db.failures("sam", 0)) == 1
    db.clear_failures("sam")
    assert db.failures("sam", 0) == [] and len(db.failures("ann", 0)) == 1


def test_retry_and_remove_own_only(tmp_path):
    lib = (tmp_path / "lib").resolve()
    lib.mkdir()
    clip = make_video(tmp_path / "clip.mp4", "h264", seconds=1)
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t", library_roots=[lib])
    db = Database(tmp_path / "forge.db")
    queue = JobQueue(db, settings)
    paths = []
    for name in ("a", "b"):
        path = lib / f"{name}.mp4"
        shutil.copy(clip, path)
        db.upsert_file(probe(path))
        paths.append(path)
    mine = queue.enqueue([paths[0]], JobOptions("hevc", "cpu"), user_id=2, user_name="Me")[0]
    theirs = queue.enqueue([paths[1]], JobOptions("hevc", "cpu"), user_id=3, user_name="Them")[0]
    for number, path in ((mine, paths[0]), (theirs, paths[1])):
        db.update_job(number, status="failed")
        db.set_state(path, "failed")
    assert queue.retry_failed(only_user=2) == 1
    assert (db.job(mine).status, db.job(theirs).status) == ("queued", "failed")
    assert queue.remove([mine, theirs], only_user=2) == 1
    assert db.job(mine).archived and not db.job(theirs).archived
