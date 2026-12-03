"""Waiting folder wired through the job queue, scanner and API."""
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.media import make_video
from zilcho_forge.config import Settings
from zilcho_forge.db import Database
from zilcho_forge.hardware import Encoder
from zilcho_forge.jobqueue import JobOptions, JobQueue
from zilcho_forge.main import create_app
from zilcho_forge.probe import probe
from zilcho_forge.review import ReviewService, configure_review_dir, review_status
from zilcho_forge.scanner import scan

ENCODERS = [Encoder("cpu", "CPU (software)", ["h264", "hevc", "av1"], True, "")]


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    d = tmp_path_factory.mktemp("samples")
    return make_video(d / "h.mp4", "h264", seconds=1), make_video(d / "x.mkv", "hevc", seconds=1)


class Env:
    def __init__(self, tmp_path, samples, review_inside=False):
        self.h264, self.hevc = samples
        self.lib = (tmp_path / "Library").resolve()
        self.lib.mkdir()
        self.review = (self.lib / "_waiting") if review_inside else (tmp_path / "waiting").resolve()
        self.settings = Settings(config_dir=tmp_path, temp_dir=tmp_path / "temp",
                                 library_roots=[self.lib], threads=1, review_dir=self.review)
        configure_review_dir(self.settings)
        self.review = self.settings.review_dir
        self.db = Database(tmp_path / "forge.db")
        review_status(self.settings, self.db)  # as create_app does: makes the marker
        self.queue = JobQueue(self.db, self.settings)

    def add(self, rel):
        p = self.lib / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.h264, p)
        self.db.upsert_file(probe(p))
        return p


@pytest.fixture
def env(tmp_path, samples):
    return Env(tmp_path, samples)


def test_hold_job_registers_item_and_stats(env):
    a = env.add("Movies/a.mp4")
    before = a.read_bytes()
    (jid,) = env.queue.enqueue([a], JobOptions("hevc", "cpu"))
    assert env.queue.run_once()
    job = env.db.job(jid)
    assert job.status == "done", (job.reason, job.detail)
    (item,) = env.db.review_items()
    assert item.status == "waiting" and item.job_id == jid
    assert Path(item.source_path) == a and Path(item.final_path) == env.lib / "Movies" / "a.mkv"
    assert Path(item.held_path) == env.review / "Library" / "Movies" / "a.mp4"
    assert Path(item.held_path).read_bytes() == before
    assert item.original_size == len(before)
    assert item.new_size == (env.lib / "Movies" / "a.mkv").stat().st_size
    assert not a.exists() and env.db.get(a) is None
    assert job.bytes_saved == 0
    s = env.queue.stats()
    assert s["files_waiting_delete"] == 1 and s["bytes_waiting"] == len(before)
    assert s["bytes_saved_total"] == 0                 # nothing is freed while it waits
    svc = ReviewService(env.db, env.settings)
    assert svc.delete(item.id).ok
    s = env.queue.stats()
    assert s["files_waiting_delete"] == 0 and s["bytes_waiting"] == 0
    assert s["bytes_saved_total"] == item.original_size - item.new_size


def test_restored_item_never_counts_as_saved(env):
    a = env.add("a.mp4")
    env.queue.enqueue([a], JobOptions("hevc", "cpu"))
    env.queue.run_once()
    (item,) = env.db.review_items()
    assert ReviewService(env.db, env.settings).restore(item.id).ok
    assert env.queue.stats()["bytes_saved_total"] == 0
    assert a.read_bytes() == env.h264.read_bytes()


def test_delete_mode_job_from_0_1_holds_the_old_video(env):
    a = env.add("a.mp4")
    before = a.read_bytes()
    (jid,) = env.queue.enqueue([a], JobOptions("hevc", "cpu"))
    env.db.update_job(jid, delete_original=1)
    env.queue.run_once()
    (item,) = env.db.review_items()
    assert Path(item.held_path).read_bytes() == before
    assert env.queue.stats()["files_waiting_delete"] == 1


def test_review_not_ready_keeps_old_original_behaviour(tmp_path, samples):
    e = Env(tmp_path, samples)
    e.settings.review_ready = False
    a = e.add("a.mkv")
    e.queue.enqueue([a], JobOptions("hevc", "cpu"))
    e.queue.run_once()
    assert (e.lib / "a.mkv.original").exists() and e.db.review_items() == []


def test_startup_recovery_registers_leftover_original(env):
    a = env.add("Movies/a.mp4")
    new = env.lib / "Movies" / "a.mkv"
    shutil.copy(env.hevc, new)
    old = env.lib / "Movies" / "a.mp4.abcd1234.forge-hold"
    a.rename(old)
    env.queue.cleanup_temp()
    (item,) = env.db.review_items()
    assert Path(item.source_path) == a and Path(item.final_path) == new
    assert Path(item.held_path) == env.review / "Library" / "Movies" / "a.mp4"
    assert Path(item.held_path).exists() and not old.exists()
    assert item.original_size == env.h264.stat().st_size and item.job_id is None
    env.queue.cleanup_temp()                            # a second start-up changes nothing
    assert len(env.db.review_items()) == 1


# ---- waiting folder inside the library -------------------------------------------------

def test_scanner_skips_waiting_folder_inside_library(tmp_path, samples):
    e = Env(tmp_path, samples, review_inside=True)
    e.add("a.mkv")
    held = e.review / "Library" / "old.mkv"
    held.parent.mkdir(parents=True)
    shutil.copy(e.h264, held)
    res = scan(e.lib, e.db, exclude=[e.review])
    assert res.files == 1 and e.db.get(held) is None
    assert e.db.get(e.lib / "a.mkv") is not None
    # without the exclusion the video would be picked up (proves the guard does the work)
    scan(e.lib, e.db)
    assert e.db.get(held) is not None


# ---- API ----------------------------------------------------------------------------------

class Api:
    def __init__(self, tmp_path, samples, review="outside", configured=True):
        self.h264, self.hevc = samples
        self.lib = (tmp_path / "Library").resolve()
        self.lib.mkdir()
        rd = None
        if configured:
            rd = (self.lib / "_waiting") if review == "inside" else tmp_path / "waiting"
        self.settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "temp",
                                 library_roots=[self.lib], threads=1, review_dir=rd)
        self.app = create_app(self.settings, detect=lambda: list(ENCODERS))
        self.client = TestClient(self.app)
        self.db = self.app.state.db
        self.review = self.settings.review_dir

    def item(self, rel="a.mkv", job_id=None):
        final = self.lib / rel
        held = self.review / "Library" / rel
        held.parent.mkdir(parents=True, exist_ok=True)
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.h264, held)
        shutil.copy(self.hevc, final)
        self.db.upsert_file(probe(final))
        return self.db.add_review_item(final, final, held, held.stat().st_size,
                                       final.stat().st_size, job_id)


@pytest.fixture
def api(tmp_path, samples):
    return Api(tmp_path, samples)


def test_settings_endpoint_reports_review_state(api):
    s = api.client.get("/api/settings").json()
    assert s["review_dir"] == api.review.as_posix()
    assert s["review_ready"] is True and s["review_warning"] == ""


def test_delete_many_keeps_locked_originals_even_with_force(api):
    locked = api.item("locked.mkv")
    unlocked = api.item("unlocked.mkv")
    protected = Path(api.db.review_item(locked).held_path)
    current = Path(api.db.review_item(unlocked).final_path)
    assert api.client.post(f"/api/review/{locked}/lock", json={"locked": True}).status_code == 200
    res = api.client.post("/api/review/delete", json={"ids": [locked, unlocked]}).json()
    assert res["deleted"] == 1 and current.exists()
    assert api.client.post(f"/api/review/{locked}/delete", json={"force": True}).status_code == 409
    assert protected.exists()
    assert api.client.get("/api/review").json()["items"][0]["locked"] is True
    assert api.client.post(f"/api/review/{locked}/lock", json={"locked": False}).status_code == 200
    assert api.client.post(f"/api/review/{locked}/delete").status_code == 200


_REDO = {"codec": "h264", "encoder": "cpu", "speed": "medium", "quality": "best"}


def test_redo_uses_held_original_and_keeps_lock_and_held_subtitles(api):
    from zilcho_forge.options import ConvertOptions

    previous = api.db.add_job(api.lib / "original.mkv", "hevc", "cpu", False, None, 0,
                              api.h264.stat().st_size,
                              ConvertOptions(pack_subtitles=True, move_subtitles=True))
    api.db.update_job(previous, status="done")
    item_id = api.item("original.mkv", job_id=previous)
    item = api.db.review_item(item_id)
    held, final = Path(item.held_path), Path(item.final_path)
    tagged = final.with_name("tagged.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(final), "-map", "0", "-c", "copy",
                    "-metadata", "title=Test title", str(tagged)], check=True, capture_output=True)
    tagged.replace(final)
    api.db.update_review_item(item_id, new_size=final.stat().st_size)
    current, original = final.read_bytes(), held.read_bytes()
    sub = held.with_name("original.en.forced.srt")
    sub.write_text("1\n00:00:00,200 --> 00:00:00,600\nTest\n", encoding="utf-8")
    api.db.update_review_item(item_id, locked=1,
                              sidecars=[{"source": str(final.with_suffix(".en.forced.srt")),
                                         "held": str(sub), "size": sub.stat().st_size}])
    response = api.client.post(f"/api/review/{item_id}/redo", json=_REDO)
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    assert api.client.post(f"/api/review/{item_id}/redo", json=_REDO).status_code == 409
    assert api.client.post(f"/api/review/{item_id}/restore").status_code == 409
    assert api.client.post(f"/api/review/{item_id}/compare").status_code == 200
    assert final.read_bytes() == current
    assert api.app.state.queue.run_once()
    job = api.db.job(job_id)
    assert job.status == "done", (job.reason, job.detail)
    item = api.db.review_item(item_id)
    assert item.job_id == job_id and item.status == "waiting" and item.locked
    assert held.read_bytes() == original and sub.is_file()
    assert final.read_bytes() != current and item.new_size == final.stat().st_size
    info = probe(final)
    assert info.video_codec == "h264" and info.subtitle_tracks == 1
    tags = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=title",
                           "-of", "default=nw=1:nk=1", str(final)], check=True,
                          capture_output=True, text=True)
    assert tags.stdout.strip() == "Test title"
    stale = api.client.get(f"/api/review/{item_id}/compare/0/new.png")
    assert stale.status_code == 409 and "changed" in stale.json()["detail"]
    row = api.client.get("/api/review").json()["items"][0]
    assert row["redo_status"] == "" and row["redo_settings"]["quality"] == "best"


def test_failed_redo_keeps_current_copy_and_original(api, monkeypatch):
    from zilcho_forge.convert import ConvertResult

    item_id = api.item()
    item = api.db.review_item(item_id)
    held, final = Path(item.held_path), Path(item.final_path)
    original, current = held.read_bytes(), final.read_bytes()
    response = api.client.post(f"/api/review/{item_id}/redo", json=_REDO)
    assert response.status_code == 200
    assert api.client.post(f"/api/review/{item_id}/delete", json={"force": True}).status_code == 409
    monkeypatch.setattr(api.app.state.queue, "_convert",
                        lambda *a, **kw: ConvertResult(False, "The playback check failed."))
    assert api.app.state.queue.run_once()
    job = api.db.job(response.json()["job_id"])
    assert job.status == "failed" and job.reason == "The playback check failed."
    assert held.read_bytes() == original and final.read_bytes() == current
    assert api.db.review_item(item_id) == item


def test_redo_recovers_after_publish_before_database_commit(api, monkeypatch):
    class Interrupted(BaseException):
        pass

    item_id = api.item()
    item = api.db.review_item(item_id)
    response = api.client.post(f"/api/review/{item_id}/redo", json=_REDO)
    assert response.status_code == 200
    finish = api.db.finish_review_redo

    def interrupt(*args):
        raise Interrupted

    monkeypatch.setattr(api.db, "finish_review_redo", interrupt)
    with pytest.raises(Interrupted):
        api.app.state.queue.run_once()
    job_id = response.json()["job_id"]
    assert api.db.job(job_id).status == "running"
    assert probe(item.final_path).video_codec == "h264"
    monkeypatch.setattr(api.db, "finish_review_redo", finish)
    api.app.state.queue.cleanup_temp()
    assert api.db.job(job_id).status == "done"
    assert api.db.review_item(item_id).job_id == job_id
    assert Path(item.held_path).is_file()


def test_settings_endpoint_without_review_dir(tmp_path, samples):
    a = Api(tmp_path, samples, configured=False)
    s = a.client.get("/api/settings").json()
    assert s["review_dir"] is None and s["review_ready"] is False
    r = a.client.get("/api/review").json()
    assert r["configured"] is False and r["ready"] is False and r["items"] == []


def test_invalid_review_dir_stops_app_creation(tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    s = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t", library_roots=[lib],
                 review_dir=lib)
    with pytest.raises(ValueError, match="The waiting folder cannot be your media folder."):
        create_app(s, detect=lambda: list(ENCODERS))


def test_unwritable_review_dir_warns_in_settings(tmp_path, samples):
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    lib = tmp_path / "Library"
    lib.mkdir()
    s = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t", library_roots=[lib],
                 review_dir=blocker / "r")
    c = TestClient(create_app(s, detect=lambda: list(ENCODERS)))
    j = c.get("/api/settings").json()
    assert j["review_ready"] is False and "cannot be written to" in j["review_warning"]
    r = c.get("/api/review").json()
    assert r["configured"] is True and r["ready"] is False and r["warning"]


def test_get_review_lists_items(api):
    i = api.item("Movies/a.mkv")
    r = api.client.get("/api/review").json()
    assert r["configured"] and r["ready"] and r["dir"] == api.review.as_posix()
    (it,) = r["items"]
    row = api.db.review_item(i)
    assert it == {"id": i, "name": "Movies/a.mkv", "source_path": row.source_path,
                  "size_original": row.original_size, "size_new": row.new_size,
                  "saved": row.original_size - row.new_size, "created_at": row.created_at,
                  "status": "waiting", "note": "", "held_present": True, "new_present": True,
                  "linked": False, "quality": None, "quality_note": "", "audio_note": "",
                  "repair_note": "", "locked": False, "redo_status": "",
                  "redo_settings": {"codec": "hevc", "encoder": "cpu", "quality": "balanced", "quality_value": None,
                                    "speed": "medium", "output_bit_depth": None}}
    assert r["count"] == 1 and r["bytes_waiting"] == row.original_size


def test_successful_repair_note_is_saved_in_history_and_waiting_to_delete(api, monkeypatch):
    queue = api.app.state.queue
    real = queue._convert
    note = "The original had an extra audio tail. Forge verified the full picture."

    def convert(*args, **kwargs):
        result = real(*args, **kwargs)
        if result.ok:
            result.repair_note = note
        return result

    monkeypatch.setattr(queue, "_convert", convert)
    source = api.lib / "a.mp4"
    shutil.copy(api.h264, source)
    api.db.upsert_file(probe(source))
    (job_id,) = queue.enqueue([source], JobOptions("hevc", "cpu"))
    assert queue.run_once()
    job = api.db.job(job_id)
    assert job.status == "done", (job.reason, job.detail)
    assert job.repair_note == note
    assert api.client.get("/api/history").json()["jobs"][0]["repair_note"] == note
    assert api.client.get("/api/review").json()["items"][0]["repair_note"] == note


def test_delete_route(api):
    i = api.item()
    held = Path(api.db.review_item(i).held_path)
    r = api.client.post(f"/api/review/{i}/delete", json={"force": False})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert not held.exists() and (api.lib / "a.mkv").exists()
    assert api.client.get("/api/review").json()["items"] == []
    again = api.client.post(f"/api/review/{i}/delete", json={})
    assert again.status_code == 409 and again.json()["detail"]


def test_delete_route_blocked_then_forced(api):
    i = api.item()
    (api.lib / "a.mkv").unlink()
    r = api.client.post(f"/api/review/{i}/delete")             # no body at all
    assert r.status_code == 409 and "Delete Anyway" in r.json()["detail"]
    assert Path(api.db.review_item(i).held_path).exists()
    r = api.client.post(f"/api/review/{i}/delete", json={"force": True})
    assert r.status_code == 200


def test_delete_route_unknown_id_is_404(api):
    r = api.client.post("/api/review/777/delete", json={})
    assert r.status_code == 404 and r.json() == {"detail": "That item was not found."}
    assert api.client.post("/api/review/777/restore").status_code == 404


def test_bulk_delete_route(api):
    a, b = api.item("a.mkv"), api.item("b.mkv")
    (api.lib / "b.mkv").unlink()
    r = api.client.post("/api/review/delete", json={"ids": [a, b, 999], "force": False})
    assert r.status_code == 200
    body = r.json()
    assert body["deleted"] == 1
    assert [x["ok"] for x in body["results"]] == [True, False, False]
    assert all(x["reason"] for x in body["results"] if not x["ok"])


def test_bulk_delete_route_validation(api):
    assert api.client.post("/api/review/delete", json={"ids": []}).status_code == 400
    r = api.client.post("/api/review/delete", json={"ids": list(range(501))})
    assert r.status_code == 400
    assert api.client.post("/api/review/delete", json={"ids": ["../etc"]}).status_code == 400
    assert api.client.post("/api/review/delete", json={"paths": ["/x"]}).status_code == 400


def test_restore_route(api):
    i = api.item()
    r = api.client.post(f"/api/review/{i}/restore")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert (api.lib / "a.mkv").read_bytes() == api.h264.read_bytes()
    assert api.client.post(f"/api/review/{i}/restore").status_code == 409


def test_review_folder_inside_library_is_never_listed_or_scannable(tmp_path, samples):
    a = Api(tmp_path, samples, review="inside")
    a.item("Movies/m.mkv")
    top = a.client.get("/api/folders", params={"path": a.lib.as_posix()}).json()
    assert [f["name"] for f in top["folders"]] == ["Movies"]
    bad = a.client.get("/api/folders", params={"path": a.review.as_posix()})
    assert bad.status_code == 400
    assert a.client.post("/api/scan", json={"path": a.review.as_posix()}).status_code == 400
    assert a.client.post("/api/queue", json={"paths": [(a.review / "Library").as_posix()],
                                            "codec": "hevc", "encoder": "cpu"}).status_code == 400
    a.app.state.scans.start([a.lib])
    for _ in range(100):
        if not a.app.state.scans.progress()["running"]:
            break
        time.sleep(0.1)
    held = a.review / "Library" / "Movies" / "m.mkv"
    assert a.db.get(held) is None
    assert a.db.get(a.lib / "Movies" / "m.mkv") is not None


def test_stats_endpoint_has_waiting_numbers(api):
    api.item()
    s = api.client.get("/api/stats").json()
    assert s["files_waiting_delete"] == 1 and s["bytes_waiting"] > 0
