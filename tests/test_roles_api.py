"""What users see and own: their jobs, their samples, and less detail about connections."""
import json
import shutil

import pytest

from media import make_video
from signin import make_app, set_up, signed_in
from zilcho_forge.hardware import Encoder
from zilcho_forge.probe import probe
from zilcho_forge.config import Settings
from zilcho_forge.main import create_app

pytestmark = pytest.mark.real_sign_in
CPU = Encoder("cpu", "CPU (software)", ["h264", "hevc"], True, "")
KEY = "k3y-that-must-not-travel"


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("clip") / "a.mp4", "h264", seconds=2)


class Env:
    def __init__(self, tmp_path, clip):
        self.lib = (tmp_path / "lib").resolve()
        self.lib.mkdir()
        settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "temp",
                            library_roots=[self.lib])
        self.app = create_app(settings, detect=lambda: [CPU], system=lambda: {})
        assert self.app.state.hardware.wait(10)
        self.files = []
        for name in "abc":
            path = self.lib / f"{name}.mp4"
            shutil.copy(clip, path)
            self.app.state.db.upsert_file(probe(path))
            self.files.append(path)
        self.boss = set_up(self.app)
        self.sam = signed_in(self.app, "sam")
        self.ann = signed_in(self.app, "ann")

    def body(self, path, **more):
        return {"paths": [path.as_posix()], "codec": "hevc", "encoder": "cpu", **more}

    def add(self, client, path, **more) -> int:
        reply = client.post("/api/queue", json=self.body(path, **more))
        assert reply.status_code == 200, reply.text
        return reply.json()["job_ids"][0]

    def jobs(self, client) -> dict:
        return {j["id"]: j for j in client.get("/api/queue").json()["jobs"]}


@pytest.fixture
def env(tmp_path, clip):
    e = Env(tmp_path, clip)
    yield e
    e.app.state.samples.wipe()


def test_jobs_show_who_added_them(env):
    mine = env.add(env.sam, env.files[0])
    theirs = env.add(env.ann, env.files[1])
    seen = env.jobs(env.sam)
    assert (seen[mine]["added_by"], seen[mine]["mine"]) == ("Sam", True)
    assert (seen[theirs]["added_by"], seen[theirs]["mine"]) == ("Ann", False)
    assert "user_id" not in seen[mine]


def test_users_cannot_jump_the_queue(env):
    number = env.add(env.sam, env.files[0], priority=9)
    boss = env.add(env.boss, env.files[1], priority=9)
    assert env.app.state.db.job(number).priority == 0
    assert env.app.state.db.job(boss).priority == 9


def test_cancel_remove_and_retry_own_only(env):
    mine = env.add(env.sam, env.files[0])
    theirs = env.add(env.ann, env.files[1])
    db = env.app.state.db
    refused = env.sam.post(f"/api/queue/{theirs}/cancel")
    assert (refused.status_code, refused.json()["detail"]) == (403, "Only an admin can do that.")
    assert env.sam.post("/api/queue/remove", json={"ids": [theirs]}).json() == {"removed": 0}
    assert db.job(theirs).status == "queued"
    assert env.sam.post(f"/api/queue/{mine}/cancel").status_code == 200
    assert db.job(mine).status == "cancelled"
    for number, path in ((mine, env.files[0]), (theirs, env.files[1])):
        db.update_job(number, status="failed")
        db.set_state(path, "failed")
    assert env.sam.post("/api/queue/retry").json() == {"retried": 1}
    assert db.job(theirs).status == "failed"
    assert env.boss.post(f"/api/queue/{mine}/cancel").status_code == 200
    assert env.boss.post("/api/queue/retry").json()["retried"] >= 1


def test_nobody_owns_a_job_from_before_sign_in(env):
    old = env.app.state.queue.enqueue([env.files[0]],
                                      __import__("zilcho_forge.jobqueue", fromlist=["x"])
                                      .JobOptions("hevc", "cpu"))[0]
    assert env.sam.post(f"/api/queue/{old}/cancel").status_code == 403
    assert env.jobs(env.sam)[old]["added_by"] == ""
    assert env.boss.post(f"/api/queue/{old}/cancel").status_code == 200


def test_users_get_no_connection_details(env):
    db = env.app.state.db
    saved = {"url": "http://10.9.8.7:7878", "key": KEY}
    db.set_meta("zilcho_subs", json.dumps({**saved, "languages": ["eng"]}))
    env.app.state.arr._saved = lambda: {"radarr": saved}
    subs = env.sam.get("/api/subs")
    connections = env.sam.get("/api/connections")
    for reply in (subs, connections):
        assert reply.status_code == 200
        assert "10.9.8.7" not in reply.text and KEY not in reply.text
    assert (subs.json()["has_key"], subs.json()["url"]) == (True, "")
    assert subs.json()["languages"] == env.boss.get("/api/subs").json()["languages"]
    found = connections.json()
    assert found["radarr"] == {"url": "", "has_key": True}
    assert found["sonarr"] == {"url": "", "has_key": False}
    assert "pending" in found
    assert env.boss.get("/api/connections").json()["radarr"]["url"] == "http://10.9.8.7:7878"
    assert env.boss.get("/api/subs").json()["url"] == "http://10.9.8.7:7878"


# ---- Try First ------------------------------------------------------------
def start(env, client, path, **more):
    return client.post("/api/samples", json=env.body(path, **more))


def test_a_sample_belongs_to_whoever_made_it(env):
    number = start(env, env.sam, env.files[0]).json()["id"]
    env.app.state.samples.wait(120)
    assert env.sam.get("/api/samples").json()["sample"]["id"] == number
    assert env.boss.get("/api/samples").json()["sample"]["id"] == number
    assert env.ann.get("/api/samples").json() == {"sample": None}
    for method, path, body in (
            ("GET", f"/api/samples/{number}/compare/0/new.png", None),
            ("POST", f"/api/samples/{number}/clip", {"index": 0}),
            ("POST", f"/api/samples/{number}/cancel", None),
            ("DELETE", f"/api/samples/{number}", None)):
        reply = env.ann.request(method, path, json=body)
        assert reply.status_code == 404, (method, path)
    assert env.sam.get(f"/api/samples/{number}/compare/0/new.png").status_code == 200
    assert env.sam.delete(f"/api/samples/{number}").status_code == 200


def test_someone_else_must_wait_ten_minutes(env):
    clock = [1000.0]
    env.app.state.samples._clock = lambda: clock[0]
    assert start(env, env.sam, env.files[0]).status_code == 200
    env.app.state.samples.wait(120)
    refused = start(env, env.ann, env.files[1], take_over=True)  # users cannot take over
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Sam is using Try First. Try again in a few minutes."
    clock[0] += 599
    env.sam.get("/api/samples")  # looking at it keeps it theirs
    clock[0] += 599
    assert start(env, env.ann, env.files[1]).status_code == 409
    clock[0] += 2
    assert start(env, env.ann, env.files[1]).status_code == 200


def test_an_admin_may_take_over(env):
    assert start(env, env.sam, env.files[0]).status_code == 200
    env.app.state.samples.wait(120)
    assert start(env, env.boss, env.files[1]).status_code == 409
    assert start(env, env.boss, env.files[1], take_over=True).status_code == 200


def test_your_own_sample_is_simply_replaced(env):
    assert start(env, env.sam, env.files[0]).status_code == 200
    assert start(env, env.sam, env.files[1]).status_code == 200


def test_a_closed_sample_holds_nobody_up(env):
    number = start(env, env.sam, env.files[0]).json()["id"]
    env.sam.delete(f"/api/samples/{number}")
    assert start(env, env.ann, env.files[1]).status_code == 200
