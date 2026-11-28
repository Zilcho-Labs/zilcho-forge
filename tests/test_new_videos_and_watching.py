"""New videos appear without Scan Library, and what is being watched is shown."""
import os
import shutil
import time

import pytest

from signin import make_app, set_up, signed_in
from test_jobqueue import OPTS, Env, samples  # noqa: F401  (fixture)
from test_watching import FILM, KEY, Watching, media, session  # noqa: F401  (fixture)

from zilcho_forge import prefs, scanner, streaming
from zilcho_forge.autocheck import AutoCheck
from zilcho_forge.jobqueue import JobQueue
from zilcho_forge.services import ScanManager


def put(env_or_lib, sample, rel, age=3600):
    lib = getattr(env_or_lib, "lib", env_or_lib)
    target = lib / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(sample, target)
    os.utime(target, (time.time() - age, time.time() - age))
    return target


def names(db, root):
    return sorted(r.path.rsplit("/", 1)[1] for r in db.files_under(root))


# ---- opening a folder ------------------------------------------------------

def test_opening_a_folder_reads_new_videos_and_drops_gone_ones(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    a = put(env, env.h264, "Film/a.mp4")
    put(env, env.h264, "Film/Extras/deeper.mp4")
    scanner.refresh_folder(env.lib / "Film", env.db)
    assert names(env.db, env.lib) == ["a.mp4"]  # only what is directly in the folder
    a.unlink()
    put(env, env.h264, "Film/b.mp4")
    scanner.refresh_folder(env.lib / "Film", env.db)
    assert names(env.db, env.lib) == ["b.mp4"]


def test_a_file_still_being_written_waits(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    put(env, env.h264, "Film/new.mp4", age=0)
    scanner.refresh_folder(env.lib / "Film", env.db)
    assert names(env.db, env.lib) == []


def test_a_folder_refresh_keeps_files_that_have_a_job(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    a = env.add("a.mp4")
    env.queue(env.ok_convert).enqueue([a], OPTS)
    a.unlink()
    scanner.refresh_folder(env.lib, env.db)
    assert env.db.get(a) is not None


def test_only_so_many_new_files_are_read_while_someone_waits(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    for n in range(4):
        put(env, env.h264, f"Season/{n}.mp4")
    scanner.refresh_folder(env.lib / "Season", env.db, limit=3)
    assert len(names(env.db, env.lib)) == 3
    scanner.refresh_folder(env.lib / "Season", env.db, limit=3)
    assert len(names(env.db, env.lib)) == 4


def test_the_folder_request_shows_a_new_movie(tmp_path, samples):  # noqa: F811
    app = make_app(tmp_path)
    admin = set_up(app)
    lib = app.state.settings.library_roots[0]
    put(lib, samples[0], "New Movie (2026)/New Movie (2026).mp4")
    r = admin.get("/api/folders", params={"path": (lib / "New Movie (2026)").as_posix()})
    assert [f["name"] for f in r.json()["files"]] == ["New Movie (2026).mp4"]


# ---- the automatic check ---------------------------------------------------

def test_the_automatic_check_finds_new_videos_without_showing_a_scan(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    put(env, env.h264, "Film/a.mp4")
    scans = ScanManager(env.db)
    check = AutoCheck(env.db, scans, lambda: [env.lib])
    assert check.run() is True
    assert names(env.db, env.lib) == ["a.mp4"]
    assert scans.progress()["running"] is False and scans.progress()["finished"] is None


def test_the_automatic_check_can_be_switched_off(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    put(env, env.h264, "a.mp4")
    assert prefs.load(env.db).auto_scan is True
    prefs.save(env.db, prefs.Prefs(auto_scan=False))
    assert AutoCheck(env.db, ScanManager(env.db), lambda: [env.lib]).run() is False
    assert names(env.db, env.lib) == []


def test_an_empty_looking_library_does_not_wipe_the_list(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    a = put(env, env.h264, "Film/a.mp4")
    check = AutoCheck(env.db, ScanManager(env.db), lambda: [env.lib])
    check.run()
    a.unlink()  # as when a drive did not come up
    check.run()
    assert names(env.db, env.lib) == ["a.mp4"]
    put(env, env.h264, "Film/b.mp4")
    check.run()
    assert names(env.db, env.lib) == ["b.mp4"]


# ---- Now Watching ----------------------------------------------------------

def test_titles_and_pauses_are_read(tmp_path, media):  # noqa: F811
    from zilcho_forge.db import Database
    watch = streaming.StreamWatch(Database(tmp_path / "w.db"))
    watch.save("jellyfin", media.url, KEY)
    film = session(FILM, Name="Heat", ProductionYear=1995)
    episode = session("/tv/Show/S01/e.mkv", Name="Pilot", SeriesName="Show",
                      ParentIndexNumber=1, IndexNumber=2)
    episode["PlayState"]["IsPaused"] = False
    media.sessions = [film, episode, session()]
    assert watch.look().items == [
        {"server": "Jellyfin", "title": "Heat (1995)", "paused": True},
        {"server": "Jellyfin", "title": "Show S01E02", "paused": False},
        {"server": "Jellyfin", "title": "x", "paused": True}]


@pytest.mark.real_sign_in
def test_admins_see_titles_and_everyone_sees_which_files(tmp_path, samples, media):  # noqa: F811
    app = make_app(tmp_path)
    admin = set_up(app)
    user = signed_in(app, "ann")
    lib = app.state.settings.library_roots[0]
    film = put(lib, samples[0], "Heat (1995)/Heat (1995).mp4")
    put(lib, samples[0], "Alien/Alien.mp4")
    scanner.scan(lib, app.state.db)
    app.state.streams.save("jellyfin", media.url, KEY)
    media.sessions = [session("/data/Heat (1995)/Heat (1995).mp4", Name="Heat",
                              ProductionYear=1995)]
    seen = admin.get("/api/now-watching").json()
    assert seen["files"] == [film.as_posix()]
    assert seen["items"][0]["title"] == "Heat (1995)"
    assert user.get("/api/now-watching").json() == {"items": [], "files": [film.as_posix()]}


def test_a_watched_file_can_be_queued_keeps_its_place_and_goes_when_free(tmp_path, samples):  # noqa: F811
    env = Env(tmp_path, samples)
    a, b, c = env.add("a.mp4"), env.add("b.mp4"), env.add("c.mp4")
    watching = Watching()
    watching.files = {str(a)}
    q = JobQueue(env.db, env.settings, convert=env.ok_convert, watching=watching)
    for video in (a, b, c):
        assert q.enqueue([video], OPTS)
    q.run_once()
    assert env.calls == ["b.mp4"]
    assert [j.path for j in env.db.jobs("queued")] == [a.as_posix(), c.as_posix()]
    watching.files = set()
    q.run_once()
    assert env.calls == ["b.mp4", "a.mp4"]  # still ahead of c


def test_the_queue_says_which_job_is_being_watched(tmp_path, samples, media):  # noqa: F811
    app = make_app(tmp_path)
    admin = set_up(app)
    lib = app.state.settings.library_roots[0]
    film = put(lib, samples[0], "Heat (1995)/Heat (1995).mp4")
    scanner.scan(lib, app.state.db)
    app.state.queue.enqueue([film], OPTS)
    app.state.streams.save("jellyfin", media.url, KEY)
    media.sessions = [session("/data/Heat (1995)/Heat (1995).mp4")]
    admin.get("/api/now-watching")
    assert admin.get("/api/queue").json()["jobs"][0]["watched"] is True
