import os

import pytest
from pathlib import Path

from fastapi.testclient import TestClient

from zilcho_forge import __version__
from zilcho_forge.config import Settings, load_settings, split_roots
from zilcho_forge.main import create_app


def test_load_settings_defaults():
    s = load_settings({})
    assert s.config_dir == Path("/config")
    assert s.temp_dir == Path("/temp")
    assert s.library_roots == []
    assert s.max_jobs == 1
    assert s.threads >= 1  # automatic: every core available


def test_load_settings_from_env():
    s = load_settings({
        "CONFIG_DIR": "/c", "TEMP_DIR": "/t",
        "LIBRARY_ROOTS": os.pathsep.join(["/a", "/b"]), "MAX_JOBS": "3", "THREADS": "4",
    })
    assert s.library_roots == [Path("/a"), Path("/b")]
    assert (s.max_jobs, s.threads) == (3, 4)


def test_health_returns_name_and_version(tmp_path):
    app = create_app(Settings(config_dir=tmp_path, temp_dir=tmp_path, library_roots=[]))
    r = TestClient(app).get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"name": "Zilcho Forge Media", "version": __version__}


@pytest.mark.parametrize("name", ["MAX_JOBS", "THREADS"])
@pytest.mark.parametrize("bad", ["0", "-1", "abc", "1.5", ""])
def test_load_settings_rejects_bad_numbers(name, bad):
    if name == "THREADS" and bad in ("0", ""):
        pytest.skip("means automatic, see test_cores.py")
    with pytest.raises(ValueError, match=name):
        load_settings({name: bad})


def test_split_roots_windows_style():
    assert split_roots("C:\a;D:\b", sep=";") == [Path("C:\a"), Path("D:\b")]


def test_split_roots_posix_style_and_empty_entries_dropped():
    assert split_roots("/a:/b", sep=":") == [Path("/a"), Path("/b")]
    assert split_roots(":/a::/b:", sep=":") == [Path("/a"), Path("/b")]
    assert split_roots("", sep=":") == []


def test_load_settings_uses_os_pathsep(monkeypatch):
    from zilcho_forge import config
    monkeypatch.setattr(config.os, "pathsep", ";")
    s = load_settings({"LIBRARY_ROOTS": "C:\a;D:\b"})
    assert len(s.library_roots) == 2
