"""Comparing a waiting original with its new video."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zilcho_forge.config import Settings
from zilcho_forge.hardware import Encoder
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
    app = create_app(settings, detect=lambda: [Encoder("cpu", "Processor", ["hevc", "h264"], True, "",
                                                       ten_bit_codecs=["h264", "hevc"])],
                     system=lambda: {})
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


def test_preview_and_redo_share_exact_quality_without_changing_files_during_preview(made):
    client, app, item, _ = made
    row = app.state.db.review_item(item)
    original, current = Path(row.held_path), Path(row.final_path)
    before = original.read_bytes(), current.read_bytes()
    url = f"/api/review/{item}"
    assert client.post(url + "/compare").status_code == 200
    body = {"codec": "h264", "encoder": "cpu", "quality": "balanced", "speed": "medium",
            "quality_value": 19, "output_bit_depth": 10}
    client.get("/api/hardware")
    app.state.hardware.wait()
    assert client.post(url + "/test-encode", json={**body, "index": 2, "quality_value": 2}).status_code == 400
    response = client.post(url + "/test-encode", json={**body, "index": 2})
    assert response.status_code == 200, response.text
    until = time.monotonic() + 20
    while time.monotonic() < until:
        result = client.get(url + "/test-encode").json()
        if result["status"] != "running":
            break
        time.sleep(.05)
    assert result["status"] == "ready" and result["bytes"] > 0, result
    assert result["id"] == response.json()["id"]
    assert client.get(url + "/compare/2/test.png").content[:4] == b"\x89PNG"
    assert b"ftyp" in client.get(url + "/compare/2/test.mp4").content[:32]
    assert client.get(url + "/compare/1/test.png").status_code == 409
    assert (original.read_bytes(), current.read_bytes()) == before
    queued = client.post(url + "/redo", json=body)
    assert queued.status_code == 200, queued.text
    job = app.state.db.job(queued.json()["job_id"])
    assert job.options.quality_value == 19
    assert app.state.queue.run_once()
    assert app.state.db.job(job.id).status == "done"
    output = probe(current)
    assert output.video_codec == "h264" and output.bit_depth == 10
    assert original.read_bytes() == before[0]
    assert client.get(url + "/compare/2/test.png").status_code == 409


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
