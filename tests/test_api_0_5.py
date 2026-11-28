import time

from fastapi.testclient import TestClient

from tests.test_convert import make_video
from zilcho_forge.config import Settings
from zilcho_forge.main import create_app


def _client(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    make_video(lib / "Film.2000.mkv", "h264", seconds=1)
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t",
                        library_roots=[lib])
    app = create_app(settings, detect=lambda: [], system=lambda: {})
    return TestClient(app), lib


def _until(client, url):
    for _ in range(300):
        data = client.get(url).json()
        if not data["running"]:
            return data
        time.sleep(0.05)
    raise AssertionError("still running")


def test_preferences_health_damage_and_savings(tmp_path):
    client, lib = _client(tmp_path)
    first = {"gpu_decode": True, "quality_score": True, "release_group": "ZilchoForge",
             "id_in_name": "off", "convert_while_watching": False, "auto_scan": True}
    assert client.get("/api/preferences").json() == first
    saved = {"gpu_decode": False, "quality_score": True}
    assert client.put("/api/preferences", json=saved).json() == {**first, **saved}
    assert client.put("/api/preferences", json={"gpu_decode": "yes"}).status_code == 400
    assert client.post("/api/scan/pause").status_code == 409
    assert client.post("/api/scan/explode").status_code == 404
    client.post("/api/scan")
    _until(client, "/api/scan")
    assert client.get("/api/health-report").json()["total"] == 1
    assert client.post("/api/damage-check", json={"path": str(tmp_path)}).status_code == 400
    assert client.post("/api/damage-check", json={}).status_code == 202
    done = _until(client, "/api/damage-check")
    assert done["checked"] == 1 and done["problem_count"] == 0
    assert client.post("/api/damage-check/cancel").status_code == 409
    assert client.get("/api/savings").json()["freed"] == 0
