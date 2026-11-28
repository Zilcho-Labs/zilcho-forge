"""Deciding when to tell people something."""
import pytest

from zilcho_forge import events
from zilcho_forge.config import Settings
from zilcho_forge.db import Database
from zilcho_forge.events import EventWatch
from zilcho_forge.main import connection_checks, create_app


class Clock:
    def __init__(self):
        self.now = 10_000.0

    def __call__(self):
        return self.now


class Told:
    def __init__(self):
        self.messages = []

    def publish(self, event, title, body):
        self.messages.append((event, title, body))

    def kinds(self):
        return [m[0] for m in self.messages]


@pytest.fixture
def made(tmp_path, monkeypatch):
    db = Database(tmp_path / "f.db")
    settings = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t",
                        review_dir=tmp_path / "wait")
    monkeypatch.setattr(events, "review_status", lambda *a, **k: ("ready", ""))
    clock, told, free = Clock(), Told(), [10 ** 12]
    checks = {}

    def watch():
        return EventWatch(db, settings, told, lambda: checks, clock=clock,
                          free_bytes=lambda p: free[0])

    def job(name, status="done", held=True):
        number = db.add_job(tmp_path / "lib" / name, "hevc", "cpu", False, None, 0, 100)
        db.update_job(number, status=status,
                      finished_at=None if status in ("queued", "running") else clock.now)
        if status == "done" and held:
            db.add_review_item(name, name, f"held-{number}", 100, 50, number)
        return number

    w = watch()
    w.tick()
    return type("M", (), dict(db=db, clock=clock, told=told, free=free, checks=checks,
                              watch=staticmethod(watch), job=staticmethod(job), w=w))


def later(m, seconds=30, watch=None):
    m.clock.now += seconds
    (watch or m.w).tick()


def test_first_ever_look_is_silent(tmp_path, made):
    assert made.told.messages == []
    db = Database(tmp_path / "other.db")
    number = db.add_job(tmp_path / "a.mkv", "hevc", "cpu", False, None, 0, 1)
    db.update_job(number, status="failed", finished_at=1.0)
    told = Told()
    watch = EventWatch(db, Settings(config_dir=tmp_path, temp_dir=tmp_path), told, dict,
                       clock=made.clock)
    watch.tick()
    watch.tick()
    assert told.messages == []


def test_grouped_when_the_queue_ends(made):
    waiting = made.job("later.mkv", "queued")
    made.clock.now += 10
    made.job("a.mkv")
    made.job("b.mkv")
    made.job("c.mkv", "failed")
    later(made)
    assert made.told.messages == []  # still working
    made.db.update_job(waiting, status="cancelled", finished_at=made.clock.now)
    later(made)
    assert made.told.kinds() == ["ready", "failed", "finished"]
    ready, failed = made.told.messages[0][2], made.told.messages[1][2]
    assert ready.startswith("2 files are ready for you to check") and "a.mkv" in ready
    assert failed.startswith("1 conversion failed") and "c.mkv" in failed
    later(made)
    assert len(made.told.messages) == 3


def test_grouped_after_thirty_minutes_while_working(made):
    made.job("later.mkv", "queued")
    made.clock.now += 10
    for n in range(12):
        made.job(f"{n:02}.mkv")
    later(made)
    later(made, 1700)
    assert made.told.messages == []
    later(made, 100)
    assert made.told.kinds() == ["ready"]
    body = made.told.messages[0][2]
    assert body.startswith("12 files are ready") and "and 2 more" in body


def test_cancelling_is_neither_failure_nor_a_finished_queue(made):
    made.clock.now += 10
    made.job("a.mkv", "cancelled")
    later(made)
    assert made.told.messages == []


def test_done_without_a_waiting_original_still_finishes_the_queue(made):
    made.clock.now += 10
    made.job("a.mkv", held=False)
    later(made)
    assert made.told.kinds() == ["finished"]


def test_restart_neither_repeats_nor_loses(made):
    waiting = made.job("later.mkv", "queued")
    made.clock.now += 10
    made.job("a.mkv")
    later(made)
    again = made.watch()  # after a restart, with one file still to report
    later(made, watch=again)
    made.db.update_job(waiting, status="cancelled", finished_at=made.clock.now)
    later(made, watch=again)
    assert made.told.kinds() == ["ready", "finished"]
    later(made, watch=made.watch())
    assert len(made.told.messages) == 2


def test_low_space_once_until_recovered(made):
    made.free[0] = 49 * 10 ** 9
    later(made)
    later(made)
    assert made.told.kinds() == ["space"] and "50 GB" in made.told.messages[0][2]
    made.free[0] = 60 * 10 ** 9
    later(made)
    made.free[0] = 1
    later(made)
    assert made.told.kinds() == ["space", "space"]


def test_a_connection_down_fifteen_minutes_is_told_once(made):
    state = {"up": False}

    def check():
        if not state["up"]:
            raise RuntimeError("no answer")

    made.checks["Sonarr"] = check
    for _ in range(3):
        later(made, 300)
    assert made.told.messages == []
    later(made, 300)
    later(made, 300)
    assert made.told.kinds() == ["connection"] and "Sonarr" in made.told.messages[0][1]
    state["up"] = True
    later(made, 300)
    state["up"] = False
    for _ in range(5):
        later(made, 300)
    assert made.told.kinds() == ["connection", "connection"]


def test_connections_are_asked_every_five_minutes(made):
    asked = []
    made.checks["Plex"] = lambda: asked.append(1)
    later(made, 300)
    later(made, 30)
    assert len(asked) == 1


def test_messages_use_names_not_folders(made, tmp_path):
    made.clock.now += 10
    made.job("a.mkv", "failed")
    later(made)
    assert str(tmp_path.name) not in "".join(m[2] for m in made.told.messages)


def test_one_broken_part_does_not_stop_the_others(made, monkeypatch):
    monkeypatch.setattr(made.db, "jobs_finished_since",
                        lambda *_: (_ for _ in ()).throw(OSError("db")))
    made.free[0] = 1
    later(made)
    assert made.told.kinds() == ["space"]


def test_only_configured_connections_are_checked(tmp_path):
    app = create_app(Settings(config_dir=tmp_path / "c", temp_dir=tmp_path / "t"),
                     detect=lambda: [], system=lambda: {})
    s = app.state
    assert connection_checks(s.arr, s.streams, s.subs) == {}
    s.arr.save("sonarr", "http://10.0.0.1:8989", "abc")
    s.streams.save("jellyfin", "http://10.0.0.1:8096", "abc")
    s.subs.save("http://10.0.0.1:8766", "abc", ["eng"])
    assert sorted(connection_checks(s.arr, s.streams, s.subs)) == [
        "Jellyfin", "Sonarr", "Zilcho Subs"]
