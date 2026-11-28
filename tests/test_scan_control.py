import shutil
import threading
import time

from tests.test_convert import make_video
from zilcho_forge import scanner
from zilcho_forge.db import Database
from zilcho_forge.services import ScanManager


def _library(tmp_path, count=3):
    lib = tmp_path / "lib"
    lib.mkdir()
    first = make_video(lib / "a0.mkv", "h264", seconds=1)
    for n in range(1, count):
        shutil.copy(first, lib / f"a{n}.mkv")
    return lib, Database(tmp_path / "f.db")


def _wait(check):
    for _ in range(600):
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_a_cancelled_scan_removes_nothing_and_keeps_what_it_read(tmp_path):
    lib, db = _library(tmp_path)
    scanner.scan(lib, db)
    (lib / "a2.mkv").unlink()  # a full scan would drop this row
    asked = []
    res = scanner.scan(lib, db, keep_going=lambda: (asked.append(1), len(asked) < 2)[1])
    assert res.cancelled and res.files == 1
    assert db.count_files() == 3


def test_pause_holds_the_scan_and_resume_finishes_it(tmp_path):
    lib, db = _library(tmp_path)
    scans = ScanManager(db)
    reached, release = threading.Event(), threading.Event()
    real = scanner.probe

    def slow(path):
        reached.set()
        release.wait(5)
        return real(path)

    scanner.probe = slow
    try:
        assert scans.start([lib])
        assert reached.wait(5)
        assert scans.pause() and scans.progress()["paused"]
        release.set()
        time.sleep(0.3)
        assert scans.progress()["running"] and db.count_files() == 1
        assert scans.resume()
        _wait(lambda: not scans.progress()["running"])
    finally:
        scanner.probe = real
    assert db.count_files() == 3 and not scans.progress()["cancelled"]


def test_cancel_while_paused_ends_the_scan(tmp_path):
    lib, db = _library(tmp_path)
    scans = ScanManager(db)
    scans.start([lib])
    scans.pause()
    assert scans.cancel()
    _wait(lambda: not scans.progress()["running"])
    assert scans.progress()["cancelled"]
    assert not scans.pause() and not scans.resume() and not scans.cancel()


def test_a_file_added_while_the_scan_runs_is_not_removed(tmp_path):
    lib, db = _library(tmp_path)
    scanner.scan(lib, db)
    added = lib / "0new.mkv"  # sorts before the others: the walk has already passed it
    done = []

    def during():
        if len(done) == 1:
            shutil.copy(lib / "a0.mkv", added)
            db.upsert_file(scanner.probe(added), state="done")
        done.append(1)
        return True

    scanner.scan(lib, db, keep_going=during)
    assert db.get(added) is not None
