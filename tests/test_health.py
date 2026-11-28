import random
import shutil

from tests.test_convert import make_video
from zilcho_forge import health, naming, scanner
from zilcho_forge.config import Settings
from zilcho_forge.db import Database
from zilcho_forge.probe import MediaInfo, Track


def test_the_same_movie_or_episode_is_recognised():
    same = naming.identity
    assert same("Heat (1995) Bluray-1080p") == same("Heat.1995.720p.WEB-DL.x264")
    assert same("Show.S01E02.Pilot.1080p") == same("Show - S01E02 - Other title WEBDL-720p")
    assert same("Show.S01E02") != same("Show.S01E03")
    assert same("Film.2001.Directors.Cut") != same("Film.2001")
    assert same("Film.2001.cd1") != same("Film.2001.cd2")
    assert same("holiday video") is None


def _add(db, path, audio=(), subs=(), codec="h264", size=100):
    def track(i, kind, lang):
        return Track(i, kind, lang, "aac" if kind == "audio" else "subrip", 2, False, False, "")

    tracks = [track(i, "audio", lang) for i, lang in enumerate(audio, 1)]
    tracks += [track(i, "subtitle", lang) for i, lang in enumerate(subs, 20)]
    db.upsert_file(MediaInfo(path=path, size_bytes=size, duration_s=10, video_codec=codec,
                             width=1920, height=1080, bit_depth=8, hdr=False,
                             dolby_vision=False, audio_tracks=len(audio),
                             subtitle_tracks=len(subs), nlink=1, tracks=tracks), mtime=1.0)


def test_the_report_lists_each_kind_of_problem(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    db = Database(tmp_path / "f.db")
    _add(db, lib / "Good.2000.mkv", ["eng"], ["eng"])
    _add(db, lib / "Good.2000.1080p.mp4", ["eng"], ["eng"], codec="hevc", size=40)
    _add(db, lib / "French.2001.mkv", ["fre"], [])
    _add(db, lib / "Silent.2002.mkv", [], ["und"])
    _add(db, lib / "Beside.2003.mkv", ["und"], [])
    (lib / "Beside.2003.en.srt").write_text("x", encoding="utf-8")
    db.mark_failed(lib / "Broken.2004.mkv", 5, 1.0, "This file could not be read.")
    out = health.report(db, [lib], ["eng"], ["eng"])
    names = lambda section: [e["path"].rsplit("/", 1)[1] for e in out[section]["files"]]
    assert names("unreadable") == ["Broken.2004.mkv"]
    assert names("no_audio") == ["Silent.2002.mkv"]
    assert names("missing_audio") == ["French.2001.mkv"]
    assert names("missing_subtitles") == ["French.2001.mkv"]
    assert out["duplicates"]["count"] == 1
    assert {f["format"]: f["files"] for f in out["formats"]} == {"h264": 4, "hevc": 1}
    none = health.report(db, [lib], None, None)
    assert none["missing_audio"]["count"] == none["missing_subtitles"]["count"] == 0


def test_check_file_tells_whole_from_broken(tmp_path):
    good = make_video(tmp_path / "g.mkv", "h264", seconds=4)
    assert health.check_file(good, 4.0, 2) == ("ok", "")
    # sound running a little past the picture is normal
    brief = make_video(tmp_path / "brief.mkv", "h264", seconds=1)
    assert health.check_file(brief, 1.13, 2) == ("ok", "")
    data = good.read_bytes()
    cut = tmp_path / "cut.mkv"
    cut.write_bytes(data[:len(data) // 2])
    assert health.check_file(cut, 4.0, 2)[0] == "unplayable"
    spoiled = tmp_path / "bad.mkv"
    middle, length = len(data) // 2, len(data) // 10
    spoiled.write_bytes(data[:middle] + random.Random(1).randbytes(length)
                        + data[middle + length:])
    assert health.check_file(spoiled, 4.0, 2)[0] in ("errors", "unplayable")
    assert health.check_file(good, 4.0, 2, should_cancel=lambda: True) in (None, ("ok", ""))


def _checker(tmp_path, verdicts, busy=lambda: False):
    lib = tmp_path / "lib"
    lib.mkdir()
    first = make_video(lib / "a.mkv", "h264", seconds=1)
    shutil.copy(first, lib / "b.mkv")
    db = Database(tmp_path / "f.db")
    scanner.scan(lib, db)
    seen = []

    def check(path, *a):
        seen.append(path.name)
        return verdicts.get(path.name, ("ok", ""))

    settings = Settings(config_dir=tmp_path, temp_dir=tmp_path, library_roots=[lib])
    return health.DamageCheck(db, settings, busy=busy, check=check, wait_s=0.01), lib, db, seen


def _run(checker, lib, again=False):
    assert checker.start([lib], again)
    checker.join(10)


def test_results_are_kept_and_checked_files_are_skipped(tmp_path):
    checker, lib, db, seen = _checker(tmp_path, {"b.mkv": ("errors", "boom")})
    _run(checker, lib)
    assert seen == ["a.mkv", "b.mkv"]
    assert checker.results()["problem_count"] == 1 and checker.results()["checked"] == 2
    _run(checker, lib)
    assert seen == ["a.mkv", "b.mkv"] and checker.progress()["skipped"] == 2
    _run(checker, lib, again=True)
    assert len(seen) == 4


def test_it_waits_while_converting_and_can_be_cancelled(tmp_path):
    checker, lib, db, seen = _checker(tmp_path, {}, busy=lambda: True)
    checker.start([lib])
    for _ in range(200):
        if checker.progress()["waiting"]:
            break
        checker.join(0.01)
    assert checker.progress()["waiting"] and not seen
    assert checker.cancel()
    checker.join(5)
    assert checker.progress()["cancelled"] and not checker.progress()["running"]


def test_a_file_that_vanishes_is_not_called_damaged(tmp_path):
    checker, lib, db, seen = _checker(tmp_path, {})

    def vanishes(path, *a):
        path.unlink()
        return ("unplayable", "gone")

    checker._check = vanishes
    _run(checker, lib)
    assert checker.results() == {"checked": 0, "problem_count": 0, "problems": []}
    assert db.check_counts() == (0, 0)
