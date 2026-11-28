"""The weekly schedule, and the queue and damage check keeping to it."""
from datetime import datetime

from fastapi.testclient import TestClient

from test_arr import clip, env, radarr  # noqa: F401  (fixtures)

from zilcho_forge import schedule
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions, JobQueue

MON_NOON = datetime(2026, 11, 30, 12, 30)  # a Monday


def week(**hours):
    days = ["0" * 24] * 7
    for day, allowed in hours.items():
        n = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(day)
        days[n] = "".join("1" if h in allowed else "0" for h in range(24))
    return schedule.Schedule(True, tuple(days))


def test_off_means_always_allowed(tmp_path):
    db = Database(tmp_path / "f.db")
    assert schedule.load(db) == schedule.Schedule()
    assert schedule.allowed(schedule.load(db), MON_NOON)
    assert schedule.waiting_reason(db, MON_NOON) == ""


def test_next_allowed_hour_and_the_reason(tmp_path):
    s = week(mon=[1, 2], tue=[1])
    assert not schedule.allowed(s, MON_NOON)
    assert schedule.next_allowed(s, MON_NOON) == datetime(2026, 12, 1, 1, 0)
    assert schedule.allowed(s, datetime(2026, 11, 30, 2, 59))
    assert not schedule.allowed(s, datetime(2026, 11, 30, 3, 0))
    db = Database(tmp_path / "f.db")
    schedule.save(db, s)
    assert schedule.waiting_reason(db, MON_NOON) == \
        "Waiting for the schedule: starts Tuesday at 1:00 AM."
    later_today = datetime(2026, 11, 30, 0, 5)
    assert "today at 1:00 AM" in schedule.waiting_reason(db, later_today)
    schedule.save(db, week())
    assert "no allowed hours" in schedule.waiting_reason(db, MON_NOON)


def test_a_week_later_is_found():
    s = week(mon=[1])
    assert schedule.next_allowed(s, MON_NOON) == datetime(2026, 12, 7, 1, 0)


def test_damaged_saved_data_means_no_schedule(tmp_path):
    db = Database(tmp_path / "f.db")
    for bad in ("x", "{}", '{"enabled": true, "days": ["1"]}', '{"enabled": 1, "days": []}'):
        db.set_meta("schedule", bad)
        assert schedule.load(db) == schedule.Schedule()


def test_a_held_queue_starts_nothing(env):
    reason = ["Waiting."]
    queue = JobQueue(env.db, env.app.state.settings, gate=lambda: reason[0],
                     convert=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ran")))
    queue.enqueue([env.video], JobOptions("hevc", "cpu"))
    assert queue.run_once() is False and queue.waiting_reason == "Waiting."
    assert env.db.jobs("queued")
    reason[0] = ""
    assert queue.run_once() is True and queue.waiting_reason == ""


def test_the_gate_is_not_asked_with_nothing_waiting(env):
    asked = []
    queue = JobQueue(env.db, env.app.state.settings, gate=lambda: (asked.append(1), "")[1])
    assert queue.run_once() is False and not asked


def test_api_round_trip_and_bad_weeks(env):
    client: TestClient = env.client
    got = client.get("/api/schedule").json()
    assert got["enabled"] is False and len(got["days"]) == 7 and got["server_time"]
    days = ["0" * 24] * 7
    r = client.put("/api/schedule", json={"enabled": True, "days": days})
    assert r.status_code == 200 and r.json()["days"] == days
    for bad in (days[:6], ["x" * 24] * 7, ["1" * 23] * 7):
        assert client.put("/api/schedule",
                          json={"enabled": True, "days": bad}).status_code == 400
