"""Renaming after a conversion, restoring afterwards, and the preview."""
import shutil

import pytest
from fastapi.testclient import TestClient

from media import make_video
from zilcho_forge import rename
from zilcho_forge.config import Settings
from zilcho_forge.hardware import Encoder
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.main import create_app
from zilcho_forge.options import SPEEDS, ConvertOptions
from zilcho_forge.probe import probe

CPU = [Encoder("cpu", "CPU (software)", ["h264", "hevc"], True, "", list(SPEEDS))]
OLD = "Heat.1995.BluRay.x264-GRP"
NEW = "Heat.1995.480p.BluRay.H265-ZilchoForge"


def touch(folder, *names):
    for n in names:
        (folder / n).write_text(n)


def names(folder):
    return sorted(p.name for p in folder.iterdir())


def test_video_and_matching_files_are_renamed(tmp_path):
    touch(tmp_path, "a.mkv", "a.en.srt", "a.nfo", "a-thumb.jpg", "a.mp4.original", "movie.nfo",
          "ab.srt")
    got = rename.apply(tmp_path / "a.mkv", "new")
    assert got.path == tmp_path / "new.mkv" and got.warnings == []
    assert names(tmp_path) == ["a.mp4.original", "ab.srt", "movie.nfo", "new-thumb.jpg",
                               "new.en.srt", "new.mkv", "new.nfo"]


def test_files_of_another_video_stay(tmp_path):
    touch(tmp_path, "a.mkv", "a.Extended.mkv", "a.Extended.srt", "a.srt")
    rename.apply(tmp_path / "a.mkv", "new")
    assert names(tmp_path) == ["a.Extended.mkv", "a.Extended.srt", "new.mkv", "new.srt"]


def test_shared_name_leaves_the_matching_files(tmp_path):
    touch(tmp_path, "a.mkv", "a.mp4", "a.srt")
    rename.apply(tmp_path / "a.mkv", "new")
    assert names(tmp_path) == ["a.mp4", "a.srt", "new.mkv"]


def test_never_overwrites(tmp_path):
    touch(tmp_path, "a.mkv", "new.mkv", "a.srt")
    got = rename.apply(tmp_path / "a.mkv", "new")
    assert got.path == tmp_path / "a.mkv" and "already exists" in got.warnings[0]
    assert (tmp_path / "new.mkv").read_text() == "new.mkv"
    assert names(tmp_path) == ["a.mkv", "a.srt", "new.mkv"]


def test_a_matching_file_whose_new_name_is_taken_stays(tmp_path):
    touch(tmp_path, "a.mkv", "a.srt", "new.srt")
    got = rename.apply(tmp_path / "a.mkv", "new")
    assert got.path.name == "new.mkv" and "kept its old name" in got.warnings[0]
    assert (tmp_path / "new.srt").read_text() == "new.srt"


def test_works_without_hard_links(tmp_path, monkeypatch):
    def no_links(*a, **k):
        raise OSError("not supported")

    monkeypatch.setattr(rename.os, "link", no_links)
    touch(tmp_path, "a.mkv", "b.mkv")
    assert rename.apply(tmp_path / "a.mkv", "new").path.name == "new.mkv"
    assert "already exists" in rename.apply(tmp_path / "b.mkv", "new").warnings[0]


def test_undo_puts_matching_names_back(tmp_path):
    touch(tmp_path, "a.mkv", "a.srt")
    got = rename.apply(tmp_path / "a.mkv", "new")
    assert rename.undo_companions(got.records, lambda p: True) == []
    assert names(tmp_path) == ["a.srt", "new.mkv"]


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("clip") / "a.mp4", "h264", seconds=1)


def make_env(tmp_path, clip, waiting=True):
    lib = (tmp_path / "lib").resolve()
    folder = lib / "Heat (1995)"
    folder.mkdir(parents=True)
    settings = Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "t", library_roots=[lib],
                        review_dir=(tmp_path / "wait") if waiting else None)
    app = create_app(settings, detect=lambda: list(CPU))
    video = folder / f"{OLD}.mp4"
    shutil.copy(clip, video)
    (folder / f"{OLD}.en.srt").write_text("1\n00:00:00,000 --> 00:00:00,500\nhi\n")
    app.state.db.upsert_file(probe(video))

    class E:
        pass

    e = E()
    e.app, e.db, e.queue, e.folder, e.video = app, app.state.db, app.state.queue, folder, video
    e.client = TestClient(app)
    return e


def convert(e, **options):
    ids = e.queue.enqueue([e.video], JobOptions("hevc", "cpu", convert=ConvertOptions(**options)))
    assert e.queue.run_once()
    return e.db.job(ids[0])


def test_job_renames_and_restore_brings_old_names_back(tmp_path, clip):
    e = make_env(tmp_path, clip)
    original = e.video.read_bytes()
    job = convert(e, rename=True)
    assert job.status == "done", job.reason
    assert names(e.folder) == [f"{NEW}.en.srt", f"{NEW}.mkv"]
    assert e.db.get(e.folder / f"{NEW}.mkv").state == "done"
    assert e.db.get(e.video) is None
    item = e.db.review_items("waiting")[0]
    assert item.final_path == str(e.folder / f"{NEW}.mkv")
    res = e.app.state.review.restore(item.id)
    assert res.ok, res.reason
    assert names(e.folder) == [f"{OLD}.en.srt", f"{OLD}.mp4"]
    assert e.video.read_bytes() == original


def test_delete_after_rename_works(tmp_path, clip):
    e = make_env(tmp_path, clip)
    convert(e, rename=True)
    assert e.app.state.review.delete(e.db.review_items("waiting")[0].id).ok


def test_without_the_option_the_name_stays(tmp_path, clip):
    e = make_env(tmp_path, clip)
    assert convert(e).status == "done"
    assert f"{OLD}.mkv" in names(e.folder)


def test_rename_works_without_a_waiting_folder(tmp_path, clip):
    e = make_env(tmp_path, clip, waiting=False)
    assert convert(e, rename=True).status == "done"
    assert f"{NEW}.mkv" in names(e.folder) and f"{OLD}.mp4.original" in names(e.folder)


def test_taken_name_keeps_the_old_one_and_says_so(tmp_path, clip):
    e = make_env(tmp_path, clip)
    (e.folder / f"{NEW}.mkv").write_text("mine")
    job = convert(e, rename=True)
    assert job.status == "done"
    assert any("already exists" in w for w in job.warnings)
    assert (e.folder / f"{NEW}.mkv").read_text() == "mine"


def test_a_crash_in_renaming_does_not_fail_the_job(tmp_path, clip, monkeypatch):
    def boom(*a):
        raise RuntimeError("boom")

    monkeypatch.setattr(rename, "apply", boom)
    e = make_env(tmp_path, clip)
    job = convert(e, rename=True)
    assert job.status == "done" and any("name" in w for w in job.warnings)


def test_preview_shows_old_and_new_names(tmp_path, clip):
    e = make_env(tmp_path, clip)
    other = e.folder / "home video.mp4"
    shutil.copy(clip, other)
    e.db.upsert_file(probe(other))
    got = e.client.post("/api/queue/preview",
                        json={"paths": [e.folder.as_posix()], "codec": "hevc"}).json()
    assert got["renamed"] == 1 and got["unchanged"] == 1
    assert got["examples"] == [{"name": f"{OLD}.mp4", "new_name": f"{NEW}.mkv"}]


def test_options_default_on_in_settings_and_off_for_old_jobs(tmp_path, clip):
    e = make_env(tmp_path, clip)
    d = e.client.get("/api/defaults").json()
    assert d["rename"] is True and d["unmonitor"] is True
    assert ConvertOptions.from_json('{"speed": "fast"}').rename is False
    r = e.client.post("/api/queue", json={"paths": [e.video.as_posix()], "codec": "hevc",
                                          "encoder": "cpu", "rename": True})
    assert r.status_code == 200
    assert e.db.jobs("queued")[0].options.rename is True
