"""Review-fix tests for the API: root spellings, stale rows, caps, link escapes."""
import ctypes
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_api import ENCODERS, OUTSIDE, Env, clips, env, posix  # noqa: F401
from zilcho_forge.config import Settings
from zilcho_forge.main import create_app


def _link_dir(link, target):
    """Make `link` point at `target` (symlink, else Windows junction); skip if impossible."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           capture_output=True)
        if r.returncode == 0:
            return
    pytest.skip("neither symlinks nor junctions can be created here")


def _queue_via_root(tmp_path, clip, root):
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "temp",
                        library_roots=[root], max_jobs=1, threads=1)
    app = create_app(settings, detect=lambda: list(ENCODERS))
    assert app.state.hardware.wait(10)
    c = TestClient(app)
    c.post("/api/scan")
    deadline = time.time() + 30
    while c.get("/api/scan").json()["running"] and time.time() < deadline:
        time.sleep(0.05)
    shown = c.get("/api/settings").json()["library_roots"][0]
    return c.post("/api/queue", json={"paths": [shown], "codec": "hevc", "encoder": "cpu"})


def test_library_root_through_link_can_queue(tmp_path, clips):
    real = (tmp_path / "real").resolve()
    real.mkdir()
    shutil.copy(clips[0], real / "a.mp4")
    link = tmp_path / "link"
    _link_dir(link, real)
    r = _queue_via_root(tmp_path, clips[0], link)
    assert r.status_code == 200, r.text
    assert r.json()["queued"] == 1


def test_library_root_with_different_case_can_queue(tmp_path, clips):
    if os.name != "nt":
        pytest.skip("case-insensitive paths only exist on Windows")
    real = (tmp_path / "RealLib").resolve()
    real.mkdir()
    shutil.copy(clips[0], real / "a.mp4")
    r = _queue_via_root(tmp_path, clips[0], Path(str(real).swapcase()))
    assert r.status_code == 200, r.text
    assert r.json()["queued"] == 1


def test_library_root_with_short_8_3_name_can_queue(tmp_path, clips):
    if os.name != "nt":
        pytest.skip("8.3 short names only exist on Windows")
    long_dir = tmp_path.resolve() / "A Long Folder Name For Short Test"
    long_dir.mkdir()
    buf = ctypes.create_unicode_buffer(500)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(long_dir), buf, 500)
    if not n or buf.value.lower() == str(long_dir).lower():
        pytest.skip("8.3 short names are disabled on this volume")
    shutil.copy(clips[0], long_dir / "a.mp4")
    r = _queue_via_root(tmp_path, clips[0], Path(buf.value))
    assert r.status_code == 200, r.text
    assert r.json()["queued"] == 1


def test_jobqueue_under_compares_resolved_case_insensitively(tmp_path):
    from zilcho_forge.jobqueue import _under
    (tmp_path / "Lib").mkdir()
    f = tmp_path / "Lib" / "a.mkv"
    f.write_text("x")
    assert _under(f, tmp_path / "Lib")
    assert not _under(tmp_path / "Libx" / "a.mkv", tmp_path / "Lib")
    if os.name == "nt":
        assert _under(f, Path(str(tmp_path / "Lib").swapcase()))


def test_row_deleted_between_expansion_and_enqueue_gives_plain_409(env):
    q = env.app.state.queue
    real_enqueue = q.enqueue
    a = env.lib / "Movies" / "Action" / "a.mp4"

    def racing(paths, options, priority=0, **owner):
        env.app.state.db.delete_file(a)
        return real_enqueue(paths, options, priority, **owner)

    q.enqueue = racing
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib / "Movies" / "Action")],
                                            "codec": "hevc", "encoder": "cpu"})
    assert r.status_code == 409
    assert r.json() == {"detail": "Some of those files are no longer in your library. "
                                  "Run a scan and try again."}


def test_expansion_skips_rows_whose_real_path_leaves_library(env, monkeypatch):
    """Works without symlink privilege: fake resolve() for one file."""
    escape = env.tmp / "elsewhere" / "a.mp4"
    real_resolve = Path.resolve

    def fake(self, *a, **k):
        if self.name == "a.mp4" and self.parent.name == "Action":
            return escape
        return real_resolve(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", fake)
    body = env.client.post("/api/queue", json={"paths": [posix(env.lib / "Movies")],
                                               "codec": "h264", "encoder": "cpu"}).json()
    # target h264: b.mkv (hevc) queues; c.mp4 already h264; a.mp4 skipped as outside
    assert body["queued"] == 1 and body["skipped"] == 2
    monkeypatch.undo()
    assert env.app.state.db.get(env.lib / "Movies" / "Action" / "a.mp4").state == "pending"


def test_expansion_skips_symlinked_file_out_of_library(env):
    outside = env.tmp / "outside"
    outside.mkdir()
    target = outside / "x.mp4"
    shutil.copy(env.h264, target)
    link = env.lib / "Movies" / "Comedy" / "sneaky.mp4"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform (needs Windows developer mode)")
    from zilcho_forge.probe import probe
    db = env.app.state.db
    db.upsert_file(probe(target))
    db._conn.execute("UPDATE files SET path=? WHERE path=?", (posix(link), posix(target)))
    db._conn.commit()
    body = env.client.post("/api/queue", json={"paths": [posix(env.lib / "Movies" / "Comedy")],
                                               "codec": "hevc", "encoder": "cpu"}).json()
    assert body["queued"] == 1 and body["skipped"] == 1  # c.mp4 queued; link skipped


def test_queue_listing_is_limited_to_the_next_jobs_to_run(env):
    db = env.app.state.db
    for i in range(205):
        db.add_job(env.lib / f"f{i}.mkv", "hevc", "cpu", False, None, 0, 1)
    jobs = env.client.get("/api/queue").json()["jobs"]
    assert len(jobs) == 200
    assert [j["id"] for j in jobs] == list(range(1, 201))


def test_queue_paths_capped(env, monkeypatch):
    from zilcho_forge import api
    monkeypatch.setattr(api, "_MAX_PATHS", 1)
    r = env.client.post("/api/queue", json={"paths": [posix(env.lib), posix(env.lib / "Movies")],
                                            "codec": "hevc", "encoder": "cpu"})
    assert r.status_code == 400 and "at most 1" in r.json()["detail"]


def test_folder_files_truncated(env, monkeypatch):
    from zilcho_forge import api
    monkeypatch.setattr(api, "_MAX_FILES", 1)
    body = env.client.get("/api/folders",
                          params={"path": posix(env.lib / "Movies" / "Action")}).json()
    assert len(body["files"]) == 1 and body["total_files"] == 2 and body["truncated"] is True
    body = env.client.get("/api/folders",
                          params={"path": posix(env.lib / "Movies" / "Comedy")}).json()
    assert body["total_files"] == 1 and body["truncated"] is False


def test_relative_paths_rejected(env):
    for bad in ("Movies", "./Movies", "lib/Movies"):
        r = env.client.get("/api/folders", params={"path": bad})
        assert r.status_code == 400 and r.json() == {"detail": OUTSIDE}, bad
