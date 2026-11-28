"""Comparing a waiting original with its new video."""
import os
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from zilcho_forge.config import Settings
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.main import create_app
from zilcho_forge.probe import probe


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    os.environ.setdefault("VMAF_FFMPEG", shutil.which("ffmpeg"))
    root = tmp_path_factory.mktemp("cmp").resolve()
    lib = root / "lib"
    lib.mkdir()
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=24:duration=14", "-f", "lavfi", "-i",
                    "anullsrc=r=48000:cl=stereo", "-t", "14", "-c:v", "libx264", "-c:a", "aac",
                    str(lib / "Film.2000.mp4")], check=True, capture_output=True)
    settings = Settings(config_dir=root / "cfg", temp_dir=root / "t", library_roots=[lib],
                        review_dir=root / "wait")
    app = create_app(settings, detect=lambda: [], system=lambda: {})
    app.state.db.upsert_file(probe(lib / "Film.2000.mp4"))
    app.state.queue.enqueue([lib / "Film.2000.mp4"], JobOptions("hevc", "cpu"))
    assert app.state.queue.run_once()
    item = app.state.db.review_items("waiting")[0]
    return TestClient(app), app, item.id, root


def test_matched_pictures_and_clips(made):
    client, app, item, root = made
    r = client.post(f"/api/review/{item}/compare")
    assert r.status_code == 200, r.text
    assert len(r.json()["moments"]) == 5 and r.json()["hdr"] is False
    for side in ("original", "new"):
        got = client.get(f"/api/review/{item}/compare/2/{side}.png")
        assert got.status_code == 200 and got.content[:4] == b"\x89PNG"
        assert got.headers["cache-control"] == "no-store"
        assert client.get(f"/api/review/{item}/compare/2/{side}.mp4").status_code == 409
    assert client.post(f"/api/review/{item}/clip", json={"index": 1}).status_code == 200
    for side in ("original", "new"):
        got = client.get(f"/api/review/{item}/compare/1/{side}.mp4")
        assert got.status_code == 200 and b"ftyp" in got.content[:32]
    copies = root / "t" / "compare" / str(item)
    assert copies.is_dir() and not list(copies.glob("part-*"))
    assert client.delete(f"/api/review/{item}/compare").status_code == 200
    assert not copies.exists()


def test_only_the_two_videos_of_a_waiting_item_are_served(made):
    client, app, item, root = made
    assert client.post("/api/review/999/compare").status_code == 409
    client.post(f"/api/review/{item}/compare")
    for bad in ("held.png", "original.srt", "..%2F..%2Fforge.db", "new.png.exe"):
        assert client.get(f"/api/review/{item}/compare/0/{bad}").status_code in (404, 409), bad
    for index in (-1, 5):
        assert client.get(f"/api/review/{item}/compare/{index}/new.png").status_code == 409
        assert client.post(f"/api/review/{item}/clip",
                           json={"index": index}).status_code == 409


def test_start_up_and_delete_remove_the_copies(made):
    client, app, item, root = made
    client.post(f"/api/review/{item}/compare")
    client.get(f"/api/review/{item}/compare/0/new.png")
    app.state.compare.wipe()
    assert not (root / "t" / "compare").exists()
    client.post(f"/api/review/{item}/compare")
    client.get(f"/api/review/{item}/compare/0/new.png")
    assert client.post(f"/api/review/{item}/delete").status_code == 200
    assert not (root / "t" / "compare" / str(item)).exists()
    assert client.post(f"/api/review/{item}/compare").status_code == 409
