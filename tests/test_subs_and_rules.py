"""Subtitles from Zilcho Subs, and rules that queue new files."""
import json
import logging
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from media import make_video
from zilcho_forge import rules as rules_mod
from zilcho_forge import subs as subs_mod
from zilcho_forge.config import Settings
from zilcho_forge.hardware import Encoder
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.main import create_app
from zilcho_forge.options import SPEEDS, ConvertOptions
from zilcho_forge.probe import probe

CPU = [Encoder("cpu", "CPU (software)", ["h264", "hevc"], True, "", list(SPEEDS))]
KEY = "zsk_secretkey"
SRT = "1\n00:00:00,100 --> 00:00:00,800\nhello\n"


class FakeSubs:
    """Stands in for Zilcho Subs: writes the subtitle file when told the job is finished."""

    def __init__(self, library: Path):
        self.library, self.asked, self.status, self.down = library, [], "queued", False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, data):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if fake.down:
                    return self.reply(503, {})
                if self.headers.get("X-Api-Key") != KEY:
                    return self.reply(401, {})
                if self.path == "/api/external/status":
                    return self.reply(200, {"app": "Zilcho Subs", "version": "0.16.0"})
                if fake.status == "completed":
                    fake.write()
                self.reply(200, {"status": fake.status, "error": "no speech found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if fake.down:
                    return self.reply(503, {})
                if self.headers.get("X-Api-Key") != KEY:
                    return self.reply(401, {})
                fake.asked.append(body)
                self.reply(200, {"id": f"job{len(fake.asked)}"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def write(self):
        video = Path(self.asked[-1]["path"])
        for code in self.asked[-1]["languages"]:
            (video.parent / f"{video.stem}.{code}.AI.srt").write_text(SRT, encoding="utf-8")


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("clip") / "a.mp4", "h264", seconds=1)


class Env:
    def __init__(self, tmp_path, clip):
        self.lib = (tmp_path / "lib").resolve()
        (self.lib / "Heat (1995)").mkdir(parents=True)
        self.clip = clip
        settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t",
                            library_roots=[self.lib], review_dir=tmp_path / "wait")
        self.app = create_app(settings, detect=lambda: list(CPU), system=lambda: {})
        s = self.app.state
        self.db, self.queue, self.subs, self.rules = s.db, s.queue, s.subs, s.rules
        s.hardware.wait(5)
        self.client = TestClient(self.app)

    def video(self, name="Heat (1995)/Heat.1995.mp4"):
        path = self.lib / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.clip, path)
        self.db.upsert_file(probe(path))
        return path

    def add(self, path, **options):
        return self.queue.enqueue(
            [path], JobOptions("hevc", "cpu", convert=ConvertOptions(**options)))[0]


@pytest.fixture
def env(tmp_path, clip):
    return Env(tmp_path, clip)


@pytest.fixture
def fake(env):
    f = FakeSubs(env.lib)
    env.subs.save(f.url, KEY, ["eng"])
    yield f
    f.server.shutdown()


def tracks(path):
    return [(t.kind, t.language) for t in probe(path).tracks if t.kind == "subtitle"]


# ---- subtitles -------------------------------------------------------------
def test_first_waits_while_other_jobs_carry_on_then_packs_them(env, fake):
    one = env.video()
    other = env.video("Other (2000)/Other.2000.mp4")
    first = env.add(one, subs="first", rename=True)
    second = env.add(other)
    assert env.queue.run_once()  # the second job is not held up
    assert env.db.job(second).status == "done" and env.db.job(first).status == "queued"
    env.subs.step()
    assert fake.asked == [{"path": one.as_posix(), "languages": ["en"]}]
    assert env.db.job(first).subs_state == "waiting" and not env.queue.run_once()
    fake.status = "completed"
    env.subs.step()
    assert env.queue.run_once()
    job = env.db.job(first)
    assert job.status == "done", job.reason
    new = next(one.parent.glob("*.mkv"))
    assert tracks(new) == [("subtitle", "eng")]
    assert not list(one.parent.glob("*.srt"))  # moved to the waiting folder
    res = env.app.state.review.restore(env.db.review_items("waiting")[-1].id)
    assert res.ok, res.reason
    assert one.exists() and list(one.parent.glob("*.srt"))


@pytest.mark.parametrize("how", ["failed", "down", "slow"])
def test_first_converts_anyway_and_says_so(env, fake, how):
    video = env.video()
    job_id = env.add(video, subs="first")
    if how == "down":
        fake.down = True
        for _ in range(subs_mod.TRIES):
            env.subs.step()
    else:
        env.subs.step()
        if how == "failed":
            fake.status = "failed"
        else:
            env.db.update_job(job_id, subs_since=1.0)
        env.subs.step()
    assert env.db.job(job_id).subs_state == "failed"
    assert env.queue.run_once()
    job = env.db.job(job_id)
    assert job.status == "done" and any(w.startswith(subs_mod.MISSING) for w in job.warnings)


def test_nothing_is_asked_when_the_language_is_already_there(env, fake):
    video = env.video()
    (video.parent / "Heat.1995.en.srt").write_text(SRT, encoding="utf-8")
    job_id = env.add(video, subs="first")
    env.subs.step()
    assert not fake.asked and env.db.job(job_id).subs_state == "done"


def test_a_paused_queue_asks_for_nothing_yet(env, fake):
    env.add(env.video(), subs="first")
    env.queue.pause()
    env.subs.step()
    assert not fake.asked


def test_now_asks_for_the_finished_video_and_restore_renames_the_file(env, fake):
    video = env.video()
    job_id = env.add(video, subs="now", rename=True)
    assert env.queue.run_once() and not fake.asked
    new = next(video.parent.glob("*.mkv"))
    env.subs.step()
    assert fake.asked == [{"path": new.as_posix(), "languages": ["en"]}]
    fake.status = "completed"
    env.subs.step()
    assert env.db.job(job_id).subs_state == "done"
    assert (video.parent / f"{new.stem}.en.AI.srt").exists()
    res = env.app.state.review.restore(env.db.review_items("waiting")[0].id)
    assert res.ok, res.reason
    assert (video.parent / "Heat.1995.en.AI.srt").exists()
    assert not (video.parent / f"{new.stem}.en.AI.srt").exists()


def test_a_later_failure_is_added_to_the_finished_job(env, fake):
    job_id = env.add(env.video(), subs="now")
    env.queue.run_once()
    env.subs.step()
    fake.status = "failed"
    env.subs.step()
    job = env.db.job(job_id)
    assert job.status == "done" and "no speech found" in job.warnings[-1]


def test_subs_api_keeps_the_key_to_itself(env, fake, caplog):
    caplog.set_level(logging.DEBUG)
    got = env.client.get("/api/subs").json()
    assert got == {"url": fake.url, "has_key": True, "languages": ["eng"]}
    r = env.client.post("/api/subs/test", json={"url": fake.url})
    assert r.json()["message"] == "Connected to Zilcho Subs 0.16.0."
    assert env.client.put("/api/subs", json={"url": "http://elsewhere:1"}).status_code == 400
    assert env.client.put("/api/subs", json={"url": fake.url,
                                             "languages": ["nonsense"]}).status_code == 400
    assert KEY not in env.client.get("/api/subs").text and KEY not in caplog.text
    r = env.client.put("/api/subs", json={"url": "", "languages": ["spa"]})
    assert r.json() == {"url": "", "has_key": False, "languages": ["spa"]}
    video = env.video()
    r = env.client.post("/api/queue", json={"paths": [video.as_posix()], "codec": "hevc",
                                            "encoder": "cpu", "subs": "first"})
    assert r.status_code == 400 and "Zilcho Subs" in r.json()["detail"]


# ---- rules ------------------------------------------------------------------
DAY = 86400


class Clock:
    def __init__(self):
        self.now = time.time() + 60

    def __call__(self):
        return self.now


@pytest.fixture
def ruled(env):
    env.clock = Clock()
    env.rules._clock = env.clock
    env.rules._free = lambda path: 10 ** 15
    return env


def rule(**changes):
    return {"name": "All", "enabled": True, "codec": "hevc", "encoder": "cpu", "wait_days": 7,
            **changes}


def queued(env):
    return sorted(Path(j.path).name for j in env.db.jobs("queued"))


def test_only_new_files_after_their_waiting_period(ruled):
    ruled.video("Old (1990)/Old.1990.mp4")
    ruled.rules.save([rule()], 50)
    ruled.rules.observe()  # what is there now counts as already there
    ruled.clock.now += 100
    ruled.video("New (2000)/New.2000.mp4")
    ruled.rules.observe()
    assert ruled.rules.evaluate() == 0
    ruled.clock.now += 7 * DAY - 10
    assert ruled.rules.evaluate() == 0
    ruled.clock.now += 20
    assert ruled.rules.evaluate() == 1 and queued(ruled) == ["New.2000.mp4"]


def test_a_changed_file_starts_waiting_again(ruled):
    ruled.rules.save([rule()], 50)
    ruled.rules.observe()
    video = ruled.video()
    ruled.clock.now += 1
    ruled.rules.observe()
    ruled.clock.now += 6 * DAY
    with open(video, "ab") as f:
        f.write(b"upgrade")
    ruled.db.upsert_file(probe(video))
    ruled.rules.observe()
    ruled.clock.now += 2 * DAY
    assert ruled.rules.evaluate() == 0
    ruled.clock.now += 6 * DAY
    assert ruled.rules.evaluate() == 1


def test_a_file_is_queued_once_and_not_after_restore_or_removal(ruled):
    ruled.rules.save([rule(include_existing=True, wait_days=0)], 50)
    video = ruled.video()
    other = ruled.video("Other (2000)/Other.2000.mp4")
    ruled.rules.observe()
    assert ruled.rules.evaluate() == 2
    first, second = ruled.db.jobs("queued")
    ruled.queue.remove([second.id])
    assert ruled.queue.run_once()
    assert ruled.app.state.review.restore(ruled.db.review_items("waiting")[0].id).ok
    ruled.db.upsert_file(probe(video))
    ruled.rules.observe()
    assert ruled.rules.evaluate() == 0 and other.exists()


def test_a_converted_result_is_never_picked_up(ruled):
    ruled.rules.save([rule(codec="copy", include_existing=True, wait_days=0)], 50)
    ruled.video()
    ruled.rules.observe()
    assert ruled.rules.evaluate() == 1
    assert ruled.queue.run_once()
    ruled.rules.observe()
    assert ruled.rules.evaluate() == 0


def test_folder_size_format_and_order(ruled):
    ruled.video("anime/A/a.mp4")
    ruled.video("movies/B/b.mp4")
    ruled.rules.observe()
    anime = (ruled.lib / "anime").as_posix()
    ruled.rules.save([
        rule(name="anime", folder=anime, include_existing=True, wait_days=0, quality="smaller"),
        rule(name="rest", include_existing=True, wait_days=0)], 50)
    assert ruled.rules.evaluate() == 2
    chosen = {Path(j.path).name: j.options.quality for j in ruled.db.jobs("queued")}
    assert chosen == {"a.mp4": "smaller", "b.mp4": "balanced"}
    row = ruled.db.get(ruled.lib / "movies/B/b.mp4")
    base = rules_mod.clean_rule(rule(), 0)
    assert rules_mod.matches(base, row)
    assert not rules_mod.matches({**base, "min_gb": 1}, row)
    assert not rules_mod.matches({**base, "formats": ["mpeg2video"]}, row)
    assert rules_mod.matches({**base, "formats": ["h264"]}, row)
    assert not rules_mod.matches({**base, "codec": "h264"}, row)
    assert not rules_mod.matches({**base, "folder": anime}, row)


def test_low_space_and_switched_off_rules_queue_nothing(ruled):
    ruled.video()
    ruled.rules.observe()
    ruled.rules.save([rule(enabled=False, include_existing=True, wait_days=0)], 50)
    assert ruled.rules.evaluate() == 0
    ruled.rules.save([rule(include_existing=True, wait_days=0)], 50)
    ruled.rules._free = lambda path: 40 * 10 ** 9
    assert ruled.rules.evaluate() == 0 and "GB free" in ruled.rules.message


def test_the_first_look_scans_and_counts_nothing_as_new(ruled):
    path = ruled.lib / "Heat (1995)" / "Heat.1995.mp4"
    shutil.copy(ruled.clip, path)  # not scanned yet
    ruled.rules.save([rule(wait_days=0)], 50)
    assert ruled.rules.run() == 0
    shutil.copy(ruled.clip, path.with_name("Later.2001.mp4"))
    ruled.clock.now += 3600
    assert ruled.rules.run() == 1 and queued(ruled) == ["Later.2001.mp4"]


def test_rules_api_checks_folders_choices_and_previews(ruled, tmp_path):
    ruled.video()
    r = ruled.client.put("/api/rules", json={"rules": [rule(folder=str(tmp_path))]})
    assert r.status_code == 400
    for bad in (rule(name=""), rule(codec="vp9"), rule(wait_days=999), rule(subs="later"),
                rule(formats=["x"])):
        assert ruled.client.put("/api/rules", json={"rules": [bad]}).status_code == 400, bad
    r = ruled.client.put("/api/rules", json={"rules": [rule()], "min_free_gb": 10})
    saved = r.json()["rules"][0]
    assert saved["id"] and saved["wait_days"] == 7 and r.json()["min_free_gb"] == 10
    again = ruled.client.put("/api/rules", json={"rules": [{**saved, "created": 1}]}).json()
    assert again["rules"][0]["created"] == saved["created"]  # not changeable from the page
    got = ruled.client.post("/api/rules/preview",
                            json={"rule": rule(include_existing=True)}).json()
    assert got["count"] == 1 and got["matching_in_library"] == 1
    assert got["files"][0]["from"]  # made today, so it still has to wait out the 7 days
    assert ruled.db.jobs("queued") == []


def test_a_preview_never_decides_what_counts_as_new(ruled):
    ruled.video()
    assert ruled.client.post("/api/rules/preview", json={"rule": rule()}).json()["count"] == 0
    assert ruled.rules.state()["ready"] is False
    later = ruled.lib / "Later (2001)" / "Later.2001.mp4"
    later.parent.mkdir()
    shutil.copy(ruled.clip, later)  # arrived before the first scan the rules make
    ruled.rules.save([rule(wait_days=0)], 50)
    assert ruled.rules.run() == 0
