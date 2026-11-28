"""Try First through the web interface."""
import os
import shutil

import pytest
from fastapi.testclient import TestClient

from zilcho_forge.config import Settings
from zilcho_forge.hardware import Encoder
from zilcho_forge.main import create_app
from zilcho_forge.probe import probe

from tests.media import make_video


CPU = Encoder("cpu", "CPU (software)", ["h264", "hevc", "av1"], True, "")


@pytest.fixture
def made(tmp_path):
    os.environ.setdefault("VMAF_FFMPEG", shutil.which("ffmpeg"))
    lib = tmp_path.resolve() / "lib"
    film = make_video(lib / "Film.mp4", seconds=4)
    other = make_video(lib / "Other.mp4", seconds=2)
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t",
                        library_roots=[lib], review_dir=tmp_path / "wait")
    app = create_app(settings, detect=lambda: [CPU], system=lambda: {})
    assert app.state.hardware.wait(10)
    for f in (film, other):
        app.state.db.upsert_file(probe(f))
    return TestClient(app), app, lib, film, other


def body(*paths, **extra):
    return {"paths": [p.as_posix() for p in paths], "codec": "hevc", "encoder": "cpu", **extra}


def test_two_files_and_folders_refused(made):
    client, app, lib, film, other = made
    for request in (body(film, other), body(lib)):
        r = client.post("/api/samples", json=request)
        assert r.status_code == 400 and r.json()["detail"] == "Choose one video to try."
    assert client.get("/api/samples").json() == {"sample": None}


def test_outside_the_library_refused(made, tmp_path):
    client = made[0]
    stray = make_video(tmp_path / "stray.mp4", seconds=2)
    assert client.post("/api/samples", json=body(stray)).status_code in (400, 409)


def test_start_look_and_close(made):
    client, app, lib, film, other = made
    r = client.post("/api/samples", json=body(film))
    assert r.status_code == 200, r.text
    number = r.json()["id"]
    assert r.json()["notes"] == []
    app.state.samples.wait(120)
    state = client.get("/api/samples").json()["sample"]
    assert state["status"] == "ready", state["reason"]
    got = client.get(f"/api/samples/{number}/compare/0/new.png")
    assert got.status_code == 200 and got.content[:4] == b"\x89PNG"
    assert got.headers["cache-control"] == "no-store"
    assert client.post(f"/api/samples/{number}/clip", json={"index": 0}).status_code == 200
    got = client.get(f"/api/samples/{number}/compare/0/original.mp4")
    assert got.status_code == 200 and b"ftyp" in got.content[:32]
    assert app.state.db.jobs() == []  # nothing was queued
    assert client.delete(f"/api/samples/{number}").status_code == 200
    assert client.get("/api/samples").json() == {"sample": None}


def test_notes_say_when_it_will_be_slower_or_disturb(made, monkeypatch):
    client, app, lib, film, other = made
    monkeypatch.setattr(app.state.queue, "stats", lambda: {"jobs_running": 1})
    monkeypatch.setattr(app.state.streams, "status",
                        lambda: ("Waiting: something is playing on Jellyfin.", []))
    r = client.post("/api/samples", json=body(film))
    assert r.json()["notes"] == [
        "A conversion is running, so both will be slower.",
        "Something is playing on Jellyfin. A sample may affect it."]
    assert client.post(f"/api/samples/{r.json()['id']}/cancel").status_code == 200
    assert client.get("/api/samples").json()["sample"]["status"] == "cancelled"


def test_unknown_sample_is_409_in_plain_words(made):
    client = made[0]
    r = client.get("/api/samples/99/compare/0/new.png")
    assert r.status_code == 409 and r.json()["detail"] == "Open the sample again."
    assert client.post("/api/samples/99/clip", json={"index": 0}).status_code == 409


def test_bad_choices_refused_like_a_conversion(made):
    client, app, lib, film, other = made
    assert client.post("/api/samples", json=body(film, quality="huge")).status_code == 400
    r = client.post("/api/samples", json=body(film) | {"codec": "copy"})
    assert r.status_code == 409 and "nothing to compare" in r.json()["detail"]


def test_folder_view_gives_a_range_and_shows_the_sample(made):
    client, app, lib, film, other = made
    view = {"path": lib.as_posix(), "target": "hevc", "mode": "smallest", "speed": "medium"}
    files = client.get("/api/folders", params=view).json()["files"]
    assert all(f["savings"]["sampled"] is False and f["savings"]["based_on"] == 0
               for f in files)
    client.post("/api/samples", json=body(film))
    app.state.samples.wait(120)
    found = {f["name"]: f["savings"]
             for f in client.get("/api/folders", params=view).json()["files"]}
    assert found["Film.mp4"]["sampled"] is True and found["Other.mp4"]["sampled"] is False
    assert found["Film.mp4"]["estimated_bytes"] == \
        client.get("/api/samples").json()["sample"]["expected_size"]
