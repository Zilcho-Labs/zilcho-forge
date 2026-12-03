import os
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.media import make_video
from zilcho_forge import __version__
from zilcho_forge.config import Settings
from zilcho_forge.hardware import Encoder
from zilcho_forge.main import create_app
from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import probe

OUTSIDE = "That folder is outside your media library."

ENCODERS = [
    Encoder("cpu", "CPU (software)", ["h264", "hevc", "av1"], True, ""),
    Encoder("qsv", "Intel QuickSync", ["h264", "hevc"], True, "Intel QuickSync cannot encode AV1."),
    Encoder("nvenc", "NVIDIA NVENC", [], False, "No NVIDIA graphics card found."),
    Encoder("vaapi", "Graphics chip (VAAPI)", [], False, "No graphics device found."),
]

SYSTEM = {"processor": "Test processor", "threads": 8, "graphics_checked": True,
          "graphics": [{"maker": "Intel", "name": None, "usable": True}]}


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")
    return make_video(d / "h.mp4", "h264", seconds=1), make_video(d / "x.mkv", "hevc", seconds=1)


class Env:
    def __init__(self, tmp_path, clips, detect=lambda: list(ENCODERS), wait=True,
                 system=lambda: dict(SYSTEM)):
        self.tmp = tmp_path
        self.lib = (tmp_path / "lib").resolve()
        self.lib.mkdir()
        (self.lib / "Movies" / "Action").mkdir(parents=True)
        (self.lib / "Movies" / "Comedy").mkdir(parents=True)
        (self.lib / "Empty").mkdir()
        (self.lib / ".hidden").mkdir()
        self.h264, self.hevc = clips
        self.settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "temp",
                                 library_roots=[self.lib], max_jobs=2, threads=1)
        self.app = create_app(self.settings, detect=detect, system=system)
        self.client = TestClient(self.app)
        if wait:
            assert self.app.state.hardware.wait(10)

    def video(self, rel, src):
        import shutil
        p = self.lib / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, p)
        return p

    def scan(self):
        r = self.client.post("/api/scan")
        assert r.status_code == 202
        deadline = time.time() + 30
        while time.time() < deadline:
            p = self.client.get("/api/scan").json()
            if not p["running"]:
                return p
            time.sleep(0.05)
        raise AssertionError("scan did not finish")


@pytest.fixture
def env(tmp_path, clips):
    e = Env(tmp_path, clips)
    e.video("Movies/Action/a.mp4", e.h264)
    e.video("Movies/Action/b.mkv", e.hevc)
    e.video("Movies/Comedy/c.mp4", e.h264)
    (e.lib / "Movies" / "Comedy" / "notes.txt").write_text("hi")
    e.scan()
    return e


def posix(p):
    return Path(p).as_posix()


def folders_by_name(body):
    return {f["name"]: f for f in body["folders"]}


def test_folders_endpoint_returns_status_colours(env):
    body = env.client.get("/api/folders", params={"path": posix(env.lib / "Movies"),
                                                   "target": "hevc"}).json()
    f = folders_by_name(body)
    assert f["Action"]["status"] == "blue"      # one of two already hevc
    assert f["Comedy"]["status"] == "grey"
    assert f["Action"]["files"] == 2 and f["Action"]["converted"] == 1
    assert f["Comedy"]["files"] == 1  # notes.txt is not a row
    s = f["Action"]["savings"]
    assert set(s) == {"current_bytes", "estimated_bytes", "saved_bytes", "low_saved",
                      "high_saved", "based_on", "sampled"}
    assert s["saved_bytes"] > 0 or s["current_bytes"] > 0
    assert body["path"] == posix(env.lib / "Movies")
    assert body["parent"] == posix(env.lib)
    assert body["files"] == []


def test_folders_rollup_parent_child(env):
    body = env.client.get("/api/folders", params={"path": posix(env.lib), "target": "hevc"}).json()
    f = folders_by_name(body)
    assert f["Movies"]["files"] == 3 and f["Movies"]["converted"] == 1
    assert f["Movies"]["status"] == "blue"
    assert f["Empty"]["status"] == "grey" and f["Empty"]["files"] == 0
    assert ".hidden" not in f
    assert body["parent"] is None  # a library root has no parent
    # the same Action folder, seen as a target of h264: only a.mp4 + c.mp4 match
    body = env.client.get("/api/folders", params={"path": posix(env.lib), "target": "h264"}).json()
    assert folders_by_name(body)["Movies"]["converted"] == 2


def test_folder_files_listed_with_details(env):
    body = env.client.get("/api/folders", params={"path": posix(env.lib / "Movies" / "Action"),
                                                   "target": "h265"}).json()
    files = {x["name"]: x for x in body["files"]}
    assert set(files) == {"a.mp4", "b.mkv"}
    a = files["a.mp4"]
    assert a["video_codec"] == "h264" and a["status"] == "grey" and a["state"] == "pending"
    assert files["b.mkv"]["status"] == "green"
    assert a["path"] == posix(env.lib / "Movies" / "Action" / "a.mp4")
    for key in ("size_bytes", "width", "height", "bit_depth", "hdr", "dolby_vision",
                "hardlinked", "duration_s", "savings", "fail_reason", "warnings"):
        assert key in a
    assert a["warnings"] == []


def test_hardlinked_file_gets_warning(env):
    src = env.lib / "Movies" / "Action" / "a.mp4"
    link = env.lib / "Movies" / "Action" / "link.mp4"
    try:
        os.link(src, link)
    except OSError:
        pytest.skip("hard links are not available here")
    env.scan()
    body = env.client.get("/api/folders", params={"path": posix(src.parent)}).json()
    f = {x["name"]: x for x in body["files"]}["link.mp4"]
    assert f["hardlinked"] is True
    assert any("hard link" in w.lower() for w in f["warnings"])


def test_no_path_lists_library_roots(env):
    body = env.client.get("/api/folders").json()
    assert body["path"] is None and body["files"] == []
    assert [f["path"] for f in body["folders"]] == [posix(env.lib)]


def test_path_outside_library_rejected(env):
    for bad in (str(env.tmp), posix(env.lib / ".." ), posix(env.lib / "Movies" / ".." / ".." ),
                "..", "../..", "C:foo", "C:\\Windows", "/etc", "\\\\server\\share", "a\x00b"):
        r = env.client.get("/api/folders", params={"path": bad})
        assert r.status_code == 400, bad
        assert r.json() == {"detail": OUTSIDE}, bad
    assert env.client.post("/api/scan", json={"path": str(env.tmp)}).status_code == 400
    r = env.client.post("/api/queue", json={"paths": [str(env.tmp)], "codec": "hevc",
                                            "encoder": "cpu"})
    assert r.status_code == 400 and r.json() == {"detail": OUTSIDE}


def test_sibling_prefix_directory_rejected(env):
    sibling = env.lib.parent / (env.lib.name + "-evil")
    sibling.mkdir()
    r = env.client.get("/api/folders", params={"path": posix(sibling)})
    assert r.status_code == 400 and r.json() == {"detail": OUTSIDE}


def test_symlink_escape_rejected(env):
    outside = env.tmp / "outside"
    outside.mkdir()
    link = env.lib / "escape"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform (needs Windows developer mode)")
    r = env.client.get("/api/folders", params={"path": posix(link)})
    assert r.status_code == 400 and r.json() == {"detail": OUTSIDE}
    r = env.client.post("/api/queue", json={"paths": [posix(link)], "codec": "hevc",
                                            "encoder": "cpu"})
    assert r.status_code == 400


def test_missing_folder_inside_library_is_404(env):
    r = env.client.get("/api/folders", params={"path": posix(env.lib / "Nope")})
    assert r.status_code == 404 and "detail" in r.json()


def test_unknown_target_rejected(env):
    r = env.client.get("/api/folders", params={"path": posix(env.lib), "target": "vp9"})
    assert r.status_code == 400 and "detail" in r.json()


def test_queue_post_marks_files_queued(env):
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib / "Movies" / "Action" / "a.mp4")],
                                            "codec": "hevc", "encoder": "cpu"})
    assert r.status_code == 200
    body = r.json()
    assert body["queued"] == 1 and body["skipped"] == 0 and len(body["job_ids"]) == 1
    f = env.client.get("/api/folders", params={"path": posix(env.lib / "Movies" / "Action")}).json()
    states = {x["name"]: x["state"] for x in f["files"]}
    assert states["a.mp4"] == "queued"
    jobs = env.client.get("/api/queue").json()
    assert jobs["paused"] is False
    assert jobs["jobs"][0]["status"] == "queued" and jobs["jobs"][0]["name"] == "a.mp4"
    assert jobs["jobs"][0]["id"] == body["job_ids"][0]
    # a queued file colours its folder yellow
    parent = env.client.get("/api/folders", params={"path": posix(env.lib / "Movies")}).json()
    assert folders_by_name(parent)["Action"]["status"] == "yellow"


def test_queue_folder_expansion_skips_files_already_in_target(env):
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib / "Movies")],
                                            "codec": "h265", "encoder": "cpu"})
    body = r.json()
    assert r.status_code == 200
    assert body["queued"] == 2          # a.mp4 and c.mp4; b.mkv is already hevc
    assert body["skipped"] == 1


def test_same_codec_can_be_queued_for_a_supported_bit_depth_change(tmp_path, clips):
    cpu = Encoder("cpu", "Processor", ["h264", "hevc"], True, "", ten_bit_codecs=["h264"])
    env = Env(tmp_path, clips, detect=lambda: [cpu])
    source = env.video("a.mp4", env.h264)
    env.scan()
    body = {"paths": [posix(source)], "codec": "h264", "encoder": "cpu"}
    assert env.client.post("/api/queue", json=body).json()["queued"] == 0
    unsupported = env.client.post("/api/queue", json={**body, "codec": "hevc", "output_bit_depth": 10})
    assert unsupported.status_code == 400 and "10-bit test" in unsupported.json()["detail"]
    queued = env.client.post("/api/queue", json={**body, "output_bit_depth": 10})
    assert queued.status_code == 200 and queued.json()["queued"] == 1
    job = env.app.state.db.job(queued.json()["job_ids"][0])
    assert job.options.output_bit_depth == 10


def test_queue_duplicate_paths_and_active_jobs_counted_skipped(env):
    a = posix(env.lib / "Movies" / "Action" / "a.mp4")
    body = env.client.post("/api/queue", json={"paths": [a, a], "codec": "hevc",
                                               "encoder": "cpu"}).json()
    assert body["queued"] == 1
    again = env.client.post("/api/queue", json={"paths": [a], "codec": "hevc",
                                                "encoder": "cpu"}).json()
    assert again["queued"] == 0 and again["skipped"] == 1


def test_queue_rejects_unavailable_encoder(env):
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib)], "codec": "hevc",
                                            "encoder": "nvenc"})
    assert r.status_code == 400
    assert "NVIDIA NVENC" in r.json()["detail"]
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib)], "codec": "hevc",
                                            "encoder": "bogus"})
    assert r.status_code == 400 and "detail" in r.json()


def test_queue_rejects_av1_on_encoder_without_it(env):
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib)], "codec": "av1",
                                            "encoder": "qsv"})
    assert r.status_code == 400
    assert r.json()["detail"] == ("Your server cannot make AV1 with the graphics chip. "
                                  "Choose H.265 or the processor.")


def test_queue_rejects_bad_codec_and_unknown_file(env):
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib)], "codec": "vp9",
                                            "encoder": "cpu"})
    assert r.status_code == 400 and "detail" in r.json()
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib / "ghost.mkv")],
                                            "codec": "hevc", "encoder": "cpu"})
    assert r.status_code in (400, 404) and "detail" in r.json()


def test_hardware_not_ready_gives_409_for_non_cpu(tmp_path, clips):
    import threading
    gate = threading.Event()

    def slow():
        gate.wait(10)
        return list(ENCODERS)

    e = Env(tmp_path, clips, detect=slow, wait=False)
    try:
        e.video("a.mp4", e.h264)
        e.scan()
        hw = e.client.get("/api/hardware").json()
        assert hw["ready"] is False and hw["encoders"] == []
        body = {"paths": [posix(e.lib)], "codec": "hevc", "encoder": "qsv"}
        r = e.client.post("/api/queue", json=body)
        assert r.status_code == 409
        assert r.json() == {"detail": "Still checking your hardware. Try again in a moment."}
        # cpu is always allowed while detection runs
        r = e.client.post("/api/queue", json={**body, "encoder": "cpu"})
        assert r.status_code == 200 and r.json()["queued"] == 1
    finally:
        gate.set()


def test_hardware_endpoint_shape(env):
    hw = env.client.get("/api/hardware").json()
    assert hw["ready"] is True
    assert [e["id"] for e in hw["encoders"]] == ["cpu", "qsv", "nvenc", "vaapi"]
    assert set(hw["encoders"][0]) == {"id", "label", "codecs", "available", "reason", "speeds", "ten_bit_codecs"}
    assert hw["recommended"] == {"encoder_id": "qsv", "codec": "hevc"}
    assert isinstance(hw["av1_note"], str) and "AV1" in hw["av1_note"]


def test_hardware_recommends_cpu_when_no_hardware(tmp_path, clips):
    cpu_only = [ENCODERS[0], *[Encoder(e.id, e.label, [], False, "none") for e in ENCODERS[1:]]]
    e = Env(tmp_path, clips, detect=lambda: cpu_only)
    assert e.client.get("/api/hardware").json()["recommended"] == {"encoder_id": "cpu", "codec": "hevc"}


def test_hardware_detect_crash_does_not_kill_api(tmp_path, clips, caplog):
    def boom():
        raise RuntimeError("no ffmpeg")

    with caplog.at_level("ERROR", logger="zilcho_forge"):
        e = Env(tmp_path, clips, detect=boom)
    hw = e.client.get("/api/hardware").json()
    assert hw["ready"] is True
    cpu = hw["encoders"][0]
    assert cpu["id"] == "cpu" and cpu["available"] is True and cpu["codecs"] == ["h264", "hevc"]
    assert all(not x["available"] for x in hw["encoders"][1:])
    assert any("Hardware detection crashed" in r.message for r in caplog.records)
    assert hw["recommended"] == {"encoder_id": "cpu", "codec": "hevc"}


def test_hardware_reports_the_computer_and_a_suggestion(env):
    hw = env.client.get("/api/hardware").json()
    assert hw["system"] == SYSTEM
    assert hw["recommendation"]["use_gpu"] is True
    assert hw["recommendation"]["codec"] == "hevc"


def test_hardware_suggestion_changes_nothing(env):
    before = env.client.get("/api/defaults").json()
    env.client.get("/api/hardware")
    assert env.client.get("/api/defaults").json() == before


def test_unreadable_computer_does_not_hide_the_test_results(tmp_path, clips, caplog):
    def boom():
        raise RuntimeError("no /proc")

    with caplog.at_level("ERROR", logger="zilcho_forge"):
        e = Env(tmp_path, clips, system=boom)
    hw = e.client.get("/api/hardware").json()
    assert hw["system"] == {"processor": None, "threads": None, "graphics": [],
                            "graphics_checked": False}
    assert [x["id"] for x in hw["encoders"] if x["available"]] == ["cpu", "qsv"]
    assert hw["recommendation"]["use_gpu"] is True


def test_no_suggestion_while_still_checking(tmp_path, clips):
    gate = threading.Event()
    e = Env(tmp_path, clips, detect=lambda: (gate.wait(10), list(ENCODERS))[1], wait=False)
    try:
        hw = e.client.get("/api/hardware").json()
        assert hw["system"] is None and hw["recommendation"] is None
    finally:
        gate.set()


def test_settings_endpoint(env):
    s = env.client.get("/api/settings").json()
    assert s == {"library_roots": [posix(env.lib)], "max_jobs": 2, "threads": 1,
                 "review_dir": None, "review_ready": False, "review_warning": "",
                 "version": __version__}


def test_scan_endpoint_runs_and_reports_progress(env):
    env.video("Movies/Comedy/d.mp4", env.h264)
    done = env.scan()
    assert done["running"] is False
    assert done["files"] >= 4 and done["errors"] == 0
    assert done["finished"] is not None and done["started"] is not None
    # scanning one folder inside the library works too
    r = env.client.post("/api/scan", json={"path": posix(env.lib / "Movies" / "Comedy")})
    assert r.status_code == 202


def test_scan_unknown_folder_404(env):
    r = env.client.post("/api/scan", json={"path": posix(env.lib / "Nope")})
    assert r.status_code == 404


def test_stats_totals(env):
    env.client.post("/api/queue", json={"paths": [posix(env.lib / "Movies" / "Action" / "a.mp4")],
                                        "codec": "hevc", "encoder": "cpu"})
    s = env.client.get("/api/stats").json()
    assert s["files_total"] == 3
    assert s["jobs_queued"] == 1 and s["jobs_running"] == 0
    assert s["files_failed"] == 0 and s["bytes_saved_total"] == 0


def test_pause_resume_retry_cancel(env):
    a = posix(env.lib / "Movies" / "Action" / "a.mp4")
    ids = env.client.post("/api/queue", json={"paths": [a], "codec": "hevc",
                                              "encoder": "cpu"}).json()["job_ids"]
    assert env.client.post("/api/queue/pause").json() == {"paused": True}
    assert env.client.get("/api/queue").json()["paused"] is True
    assert env.client.post("/api/queue/resume").json() == {"paused": False}
    assert env.client.get("/api/queue").json()["paused"] is False

    assert env.client.post(f"/api/queue/{ids[0]}/cancel").status_code == 200
    job = env.client.get("/api/queue").json()["jobs"][0]
    assert job["status"] == "cancelled"
    assert env.client.post("/api/queue/9999/cancel").status_code == 404

    # retry: fail the job through the queue's own database, then retry it
    q = env.app.state.queue
    jid = env.client.post("/api/queue", json={"paths": [a], "codec": "hevc",
                                              "encoder": "cpu"}).json()["job_ids"][0]
    db = env.app.state.db
    db.update_job(jid, status="failed", reason="boom")
    db.set_state(a, "failed", "boom")
    assert env.client.post("/api/queue/retry").json() == {"retried": 1}
    assert db.job(jid).status == "queued"
    assert q.stats()["jobs_queued"] == 1


def test_start_workers_flag_starts_queue(tmp_path, clips, monkeypatch):
    from zilcho_forge import jobqueue
    started = []
    monkeypatch.setattr(jobqueue.JobQueue, "start", lambda self: started.append(1))
    Env(tmp_path, clips)
    assert started == []
    settings = Settings(config_dir=tmp_path / "c2", temp_dir=tmp_path / "t2", library_roots=[])
    create_app(settings, start_workers=True, detect=lambda: [])
    assert started == [1]


def test_errors_never_leak_stack_traces(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(env.app.state.queue, "stats", boom)
    c = TestClient(env.app, raise_server_exceptions=False)
    r = c.get("/api/stats")
    assert r.status_code == 500
    assert "secret" not in r.text and "Traceback" not in r.text
    assert "detail" in r.json()


def test_main_settings_from_env():
    from zilcho_forge.__main__ import server_address
    assert server_address({}) == ("0.0.0.0", 8787)
    assert server_address({"PORT": "9000"}) == ("0.0.0.0", 9000)
    with pytest.raises(ValueError, match="PORT"):
        server_address({"PORT": "abc"})
    with pytest.raises(ValueError, match="PORT"):
        server_address({"PORT": "70000"})


# ---- saved defaults ----------------------------------------------------------

DEFAULTS = {"use_gpu": True, "codec": "hevc", "speed": "medium", "quality": "balanced",
            "audio_langs": None, "sub_langs": None, "pack_subtitles": False,
            "level_audio": False, "boost": "off", "rename": True, "unmonitor": True, "subs": "off"}


def test_defaults_start_as_recommended_and_are_saved(env):
    assert env.client.get("/api/defaults").json() == DEFAULTS
    new = {**DEFAULTS, "use_gpu": False, "codec": "h265", "speed": "slow", "quality": "best",
           "audio_langs": ["en", "und", "eng"], "sub_langs": [], "pack_subtitles": True,
           "level_audio": True, "boost": "high"}
    r = env.client.put("/api/defaults", json=new)
    assert r.status_code == 200
    saved = {**new, "codec": "hevc", "audio_langs": ["eng", "und"]}
    assert r.json() == saved
    assert env.client.get("/api/defaults").json() == saved
    assert env.app.state.db.get_meta("defaults")


@pytest.mark.parametrize("bad", [
    {"codec": "vp9"}, {"speed": "warp"}, {"quality": "perfect"}, {"boost": "max"},
    {"use_gpu": "yes"}, {"pack_subtitles": 1}, {"level_audio": None},
    {"audio_langs": "eng"}, {"audio_langs": ["klingon"]}, {"sub_langs": [3]},
    {"audio_langs": ["eng"] * 500},
])
def test_invalid_defaults_are_refused(env, bad):
    r = env.client.put("/api/defaults", json={**DEFAULTS, **bad})
    assert r.status_code == 400 and isinstance(r.json()["detail"], str)
    assert env.client.get("/api/defaults").json() == DEFAULTS


def test_unreadable_saved_defaults_give_the_recommended_ones(env):
    for text in ("garbage", "[1]", '{"speed": "warp"}'):
        env.app.state.db.set_meta("defaults", text)
        assert env.client.get("/api/defaults").json() == DEFAULTS


# ---- languages in a selection --------------------------------------------------

def test_track_summary_counts_languages_per_file(env):
    from tests.media import make_multitrack
    folder = env.lib / "Multi"
    for name in ("m1.mkv", "m2.mkv"):
        make_multitrack(folder / name, seconds=1)
    for name in ("m1.en.srt", "m1.fr.srt", "m1.fr.forced.srt", "m2.srt", "other.de.srt"):
        (folder / name).write_text("1\n00:00:00,000 --> 00:00:00,500\nx\n", encoding="utf-8")
    env.scan()
    r = env.client.post("/api/queue/tracks", json={"paths": [posix(folder),
                                                             posix(folder / "m1.mkv")]})
    assert r.status_code == 200
    assert r.json() == {
        "audio": [{"language": "eng", "files": 2}, {"language": "jpn", "files": 2}],
        "subtitles": [{"language": "eng", "files": 2}],
        "subtitle_files": [{"language": "eng", "files": 1}, {"language": "fre", "files": 1},
                           {"language": "und", "files": 1}],
        "unscanned": 0,
    }


def test_track_summary_reads_each_folder_once(env, monkeypatch):
    folder = env.lib / "Many"
    names = ["e1.mkv", "e2.mkv", "e3.mkv"]
    for name in names:
        env.video(f"Many/{name}", env.h264)
    (folder / "e2.en.srt").write_text("1\n00:00:00,000 --> 00:00:00,500\nx\n", encoding="utf-8")
    env.scan()
    reads = []
    real = os.scandir

    def counting(path="."):
        reads.append(Path(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", counting)
    body = env.client.post("/api/queue/tracks",
                           json={"paths": [posix(folder / n) for n in names]}).json()
    assert body["subtitle_files"] == [{"language": "eng", "files": 1}]
    assert reads.count(folder) == 1


def test_track_summary_counts_files_not_yet_checked(env):
    db = env.app.state.db
    db._conn.execute("UPDATE files SET tracks=NULL WHERE path LIKE '%a.mp4'")
    db._conn.commit()
    body = env.client.post("/api/queue/tracks", json={"paths": [posix(env.lib)]}).json()
    assert body["unscanned"] == 1


@pytest.mark.parametrize("paths", [[], ["/etc"], ["../.."], ["x\x00y"]])
def test_track_summary_has_the_queue_path_safety(env, paths):
    r = env.client.post("/api/queue/tracks", json={"paths": paths})
    assert r.status_code == 400 and "detail" in r.json()


def test_track_summary_rejects_unknown_file_and_too_many(env):
    for paths in ([posix(env.lib / "ghost.mkv")], [posix(env.lib)] * 5001):
        r = env.client.post("/api/queue/tracks", json={"paths": paths})
        assert r.status_code == 400 and "detail" in r.json()


# ---- queue choices -------------------------------------------------------------

SPEEDY = [
    Encoder("cpu", "CPU (software)", ["h264", "hevc", "av1"], True, "",
            ["veryfast", "fast", "medium", "slow", "veryslow"]),
    Encoder("qsv", "Intel QuickSync", ["h264", "hevc"], True, "", ["medium", "slow"]),
    Encoder("nvenc", "NVIDIA NVENC", [], False, "No NVIDIA graphics card found."),
    Encoder("vaapi", "Graphics chip (VAAPI)", ["h264", "hevc"], True, "", []),
]


@pytest.fixture
def speedy(tmp_path, clips):
    e = Env(tmp_path, clips, detect=lambda: list(SPEEDY))
    e.video("a.mp4", e.h264)
    e.scan()
    return e


def _queue(env, **extra):
    return env.client.post("/api/queue", json={"paths": [posix(env.lib)], "codec": "hevc",
                                               "encoder": "cpu", **extra})


def _options(env, response):
    assert response.status_code == 200, response.json()
    return env.app.state.db.job(response.json()["job_ids"][0]).options


def test_queue_without_choices_uses_the_plain_defaults(speedy):
    speedy.client.put("/api/defaults", json={**DEFAULTS, "speed": "slow",
                                             "audio_langs": ["eng"]})
    assert _options(speedy, _queue(speedy)) == ConvertOptions()


def test_queue_stores_the_choices_with_the_job(speedy):
    got = _options(speedy, _queue(speedy, speed="veryslow", quality="smaller",
                                  audio_langs=["en", "und"], sub_langs=[],
                                  pack_subtitles=True, level_audio=True, boost="low"))
    assert got == ConvertOptions(speed="veryslow", quality="smaller",
                                 audio_langs=("eng", "und"), sub_langs=(), pack_subtitles=True,
                                 level_audio=True, boost="low")


@pytest.mark.parametrize("bad", [
    {"speed": "warp"}, {"quality": "perfect"}, {"boost": "max"}, {"audio_langs": ["klingon"]},
    {"sub_langs": "eng"}, {"pack_subtitles": "yes"},
])
def test_queue_refuses_invalid_choices(speedy, bad):
    r = _queue(speedy, **bad)
    assert r.status_code == 400 and "detail" in r.json()
    assert speedy.app.state.db.jobs() == []


def test_queue_speed_the_encoder_lacks(speedy):
    r = _queue(speedy, encoder="qsv", speed="veryfast")
    assert r.status_code == 400 and "speed" in r.json()["detail"].lower()
    assert speedy.app.state.db.jobs() == []
    assert _options(speedy, _queue(speedy, encoder="vaapi", speed="veryfast")).speed == "medium"


@pytest.mark.parametrize("encoder", ["qsv", "vaapi"])
def test_medium_is_always_allowed(speedy, encoder):
    assert _options(speedy, _queue(speedy, encoder=encoder, speed="medium")).speed == "medium"


def test_queue_offered_hardware_speed_is_kept(speedy):
    assert _options(speedy, _queue(speedy, encoder="qsv", speed="slow")).speed == "slow"


def test_cleaning_up_streams_ignores_speed_and_quality(speedy):
    got = _options(speedy, _queue(speedy, codec="copy", encoder="qsv", speed="veryfast",
                                  quality="best"))
    assert (got.speed, got.quality) == ("medium", "balanced")


def test_queue_refuses_delete_original(speedy):
    r = _queue(speedy, delete_original=True)
    assert r.status_code == 400 and "Waiting to Delete" in r.json()["detail"]
    assert speedy.app.state.db.jobs() == []
    r = _queue(speedy, delete_original=False)  # an older page may still send this
    assert r.status_code == 200
    assert speedy.app.state.db.job(r.json()["job_ids"][0]).delete_original is False
    assert "delete_original" not in speedy.client.get("/api/queue").json()["jobs"][0]


def test_move_subtitles_needs_a_working_waiting_folder(speedy):
    r = _queue(speedy, pack_subtitles=True, move_subtitles=True)
    assert r.status_code == 400 and "waiting folder" in r.json()["detail"]
    assert speedy.app.state.db.jobs() == []


def test_move_subtitles_accepted_with_a_waiting_folder(tmp_path, clips):
    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copy(clips[0], lib / "a.mp4")
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t",
                        library_roots=[lib], review_dir=(tmp_path / "waiting").resolve())
    app = create_app(settings, detect=lambda: list(SPEEDY))
    assert app.state.hardware.wait(10)
    app.state.db.upsert_file(probe(lib.resolve() / "a.mp4"))
    r = TestClient(app).post("/api/queue", json={
        "paths": [posix(lib)], "codec": "hevc", "encoder": "cpu",
        "pack_subtitles": True, "move_subtitles": True})
    assert r.status_code == 200, r.json()
    assert app.state.db.job(r.json()["job_ids"][0]).options.move_subtitles is True


def test_hardware_lists_speeds(speedy):
    got = {e["id"]: e["speeds"] for e in speedy.client.get("/api/hardware").json()["encoders"]}
    assert got["qsv"] == ["medium", "slow"] and got["vaapi"] == [] and len(got["cpu"]) == 5


def test_folder_estimates_follow_quality(env):
    def saved(quality):
        params = {"path": posix(env.lib / "Movies" / "Action")}
        if quality:
            params["quality"] = quality
        body = env.client.get("/api/folders", params=params).json()
        return {f["name"]: f["savings"] for f in body["files"]}

    est = {q: saved(q)["a.mp4"]["estimated_bytes"]
           for q in ("smallest", "smaller", "balanced", "better", "best")}
    assert list(est.values()) == sorted(est.values())
    assert est["smallest"] < est["balanced"] < est["best"]
    assert saved(None) == saved("balanced")
    for q in est:  # a file already in the format is not converted, so nothing changes
        assert saved(q)["b.mkv"]["saved_bytes"] == 0
    r = env.client.get("/api/folders", params={"quality": "perfect"})
    assert r.status_code == 400 and "detail" in r.json()


def test_file_not_expected_to_shrink_gets_warning(env):
    base = posix(env.lib / "Movies" / "Action")
    env.scan()
    # b.mkv is already H.265; turning it into H.264 would not make it smaller.
    body = env.client.get("/api/folders", params={"path": base, "target": "h264"}).json()
    files = {x["name"]: x for x in body["files"]}
    assert any("not expected to make it smaller" in w for w in files["b.mkv"]["warnings"])
    # The normal case (H.264 -> H.265) has no such warning.
    body = env.client.get("/api/folders", params={"path": base}).json()
    files = {x["name"]: x for x in body["files"]}
    assert files["a.mp4"]["warnings"] == []


def test_app_serves_its_icon(env):
    r = env.client.get("/static/icon.png")
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert "/static/icon.png" in env.client.get("/").text
