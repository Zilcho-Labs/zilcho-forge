"""Removing, clearing and reordering the queue, and the history list."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from media import make_video
from zilcho_forge.config import Settings
from zilcho_forge.db import Database
from zilcho_forge.hardware import Encoder
from zilcho_forge.jobqueue import JobOptions, JobQueue
from zilcho_forge.main import create_app
from zilcho_forge.options import SPEEDS
from zilcho_forge.probe import probe

CPU = [Encoder("cpu", "CPU (software)", ["h264", "hevc"], True, "", list(SPEEDS))]


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("clip") / "a.mp4", "h264", seconds=1)


@pytest.fixture
def env(tmp_path, clip):
    import shutil
    lib = (tmp_path / "lib").resolve()
    lib.mkdir()
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t", library_roots=[lib])
    app = create_app(settings, detect=lambda: list(CPU))
    paths = []
    for name in "abcde":
        p = lib / f"{name}.mp4"
        shutil.copy(clip, p)
        app.state.db.upsert_file(probe(p))
        paths.append(p)

    class E:
        db = app.state.db
        queue = app.state.queue
        client = TestClient(app)
        files = paths

        def add(self, which=paths):
            return self.queue.enqueue(list(which), JobOptions("hevc", "cpu"))

        def order(self):
            return [j.id for j in self.db.jobs("queued")]

    return E()


def test_move_top_bottom_up_down(env):
    a, b, c, d, e = env.add()
    env.queue.move([c, d], "top")
    assert env.order() == [c, d, a, b, e]
    env.queue.move([c], "bottom")
    assert env.order() == [d, a, b, e, c]
    env.queue.move([b, e], "up")
    assert env.order() == [d, b, e, a, c]
    env.queue.move([d, b], "down")
    assert env.order() == [e, d, b, a, c]


def test_moving_up_at_the_top_changes_nothing(env):
    ids = env.add()
    env.queue.move(ids[:2], "up")
    assert env.order() == ids


def test_move_before_another_job(env):
    a, b, c, d, e = env.add()
    env.queue.move([e], "before", before=b)
    assert env.order() == [a, e, b, c, d]


def test_new_jobs_go_after_reordered_ones(env):
    first = env.add(env.files[:3])
    env.queue.move([first[2]], "top")
    later = env.add(env.files[3:])
    assert env.order() == [first[2], first[0], first[1], *later]


def test_the_next_job_taken_follows_the_new_order(env):
    ids = env.add()
    env.queue.move([ids[3]], "top")
    assert env.queue._claim().id == ids[3]


def test_a_running_job_is_not_moved_removed_or_cleared(env):
    ids = env.add()
    running = env.queue._claim().id
    env.queue.move([running], "bottom")
    assert env.queue.remove([running]) == 0
    assert env.queue.clear() == 4
    assert env.db.job(running).status == "running"
    assert [j.id for j in env.db.queue_jobs(50)] == [running]
    assert set(ids) - {running} == {j.id for j in env.db.history_jobs(50)}


def test_removed_job_goes_to_history_and_the_file_is_free_again(env):
    ids = env.add()
    assert env.queue.remove([ids[0], 999999]) == 1
    job = env.db.job(ids[0])
    assert (job.status, job.archived) == ("cancelled", True)
    assert env.db.get(env.files[0]).state == "pending"
    assert env.add(env.files[:1])  # can be queued again


def test_cancelled_and_failed_stay_until_cleared_and_are_not_retried_after(env):
    ids = env.add(env.files[:2])
    env.queue.cancel(ids[0])
    env.db.update_job(ids[1], status="failed", finished_at=1.0)
    env.db.set_state(env.files[1], "failed", "x")
    assert {j.id for j in env.db.queue_jobs(50)} == set(ids)
    assert env.db.history_jobs(50) == []
    assert env.queue.clear() == 2
    assert env.db.queue_jobs(50) == []
    assert env.queue.retry_failed() == 0


def test_finished_job_leaves_the_queue(env):
    ids = env.add(env.files[:1])
    env.db.update_job(ids[0], status="done", finished_at=1.0)
    assert env.db.queue_jobs(50) == []
    assert [j.id for j in env.db.history_jobs(50)] == ids


def test_queue_lists_the_next_jobs_first(env):
    ids = env.add()
    assert [j.id for j in env.db.queue_jobs(2)] == ids[:2]


def test_database_from_0_3_gains_the_column(tmp_path):
    path = tmp_path / "old.db"
    Database(path)
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE jobs DROP COLUMN archived")
    con.execute("INSERT INTO jobs (path, codec, encoder_id, delete_original, status, created_at) "
                "VALUES ('x', 'hevc', 'cpu', 0, 'done', 1)")
    con.commit()
    con.close()
    db = Database(path)
    assert db.history_jobs(5)[0].archived is False


def test_api_move_remove_clear_and_history(env):
    ids = env.add()
    c = env.client
    assert c.post("/api/queue/move", json={"ids": [ids[4]], "where": "top"}).status_code == 200
    got = c.get("/api/queue").json()
    assert [j["id"] for j in got["jobs"]][:2] == [ids[4], ids[0]]
    assert got["queued_total"] == 5
    assert c.post("/api/queue/move", json={"ids": ids, "where": "sideways"}).status_code == 400
    assert c.post("/api/queue/move", json={"ids": [], "where": "top"}).status_code == 400
    assert c.post("/api/queue/move", json={"ids": ids[:1], "where": "before"}).status_code == 400
    assert c.post("/api/queue/remove", json={"ids": ids[:2]}).json() == {"removed": 2}
    assert c.post("/api/queue/clear").json() == {"removed": 3}
    history = c.get("/api/history").json()
    assert history["total"] == 5
    assert {j["status"] for j in history["jobs"]} == {"cancelled"}


def test_history_says_where_the_original_is(env):
    ids = env.add(env.files[:3])
    for i in ids:
        env.db.update_job(i, status="done", finished_at=float(i))
    held = env.db.add_review_item("s", "f", "h", 10, 5, ids[0])
    env.db.update_review_item(held, status="deleted")
    env.db.add_review_item("s2", "f2", "h2", 10, 5, ids[1])
    jobs = {j["id"]: j["original"] for j in env.client.get("/api/history").json()["jobs"]}
    assert jobs == {ids[0]: "deleted", ids[1]: "waiting", ids[2]: ""}
