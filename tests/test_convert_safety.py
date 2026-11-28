"""Failure-injection tests for the replace step of convert_file."""
import dataclasses
import os
from pathlib import Path

import pytest

from tests.media import make_video
from zilcho_forge import convert as cv
from zilcho_forge.convert import EncodeOutcome, cleanup_stale_temp, convert_file, run_ffmpeg
from zilcho_forge.convert import path_key as cv_key
from zilcho_forge.probe import ProbeError, probe

REAL_REPLACE = os.replace
REAL_LINK = os.link


def _no_links(a, b):
    raise OSError(1, "hard links not supported")
REAL_PROBE = probe


def _leftovers(*folders):
    return [p for f in folders for p in Path(f).rglob("*")
            if ".forge-tmp" in p.name or ".forge-old" in p.name or p.name.endswith(".original")]


@pytest.fixture
def dirs(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    return lib, tmp_path / "temp"


def _convert(src, temp, delete, **kw):
    return convert_file(src, "hevc", "cpu", temp, delete, 2, **kw)


CASES = [(ext, delete) for ext in ("mkv", "mp4") for delete in (False, True)]


def test_staged_copy_failure_removes_partial_and_keeps_original(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()

    def disk_full(r, w, n=0):
        w.write(r.read(100))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cv.shutil, "copyfileobj", disk_full)
    res = _convert(src, temp, True)
    assert not res.ok
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)


@pytest.mark.parametrize("ext,delete", CASES)
def test_put_in_place_failure_restores_original(dirs, monkeypatch, ext, delete):
    lib, temp = dirs
    src = make_video(lib / f"movie.{ext}", "h264")
    before = src.read_bytes()

    def flaky(a, b):
        if ".forge-tmp" in str(a):
            raise OSError("boom")
        return REAL_REPLACE(a, b)

    monkeypatch.setattr(cv.os, "link", _no_links)
    monkeypatch.setattr(cv.os, "replace", flaky)
    res = _convert(src, temp, delete)
    assert not res.ok
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)
    assert not (lib / "movie.mkv").exists() or ext == "mkv"


@pytest.mark.parametrize("ext,delete", CASES)
def test_post_replace_probe_failure_restores_original(dirs, monkeypatch, ext, delete):
    lib, temp = dirs
    src = make_video(lib / f"movie.{ext}", "h264")
    before = src.read_bytes()
    state = {"replaced": False}

    def spy(a, b):
        REAL_REPLACE(a, b)
        if ".forge-tmp" in str(a):
            state["replaced"] = True

    def bad_probe(p):
        if state["replaced"]:
            raise ProbeError("unreadable")
        return REAL_PROBE(p)

    def link_spy(a, b):
        REAL_LINK(a, b)
        state["replaced"] = True

    monkeypatch.setattr(cv.os, "replace", spy)
    monkeypatch.setattr(cv.os, "link", link_spy)
    monkeypatch.setattr(cv, "probe", bad_probe)
    res = _convert(src, temp, delete)
    assert not res.ok
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)
    if ext == "mp4":
        assert not (lib / "movie.mkv").exists()


def test_restore_failure_tells_user_where_original_is(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")

    def flaky(a, b):
        if ".forge-tmp" in str(a) or str(b) == str(src):
            raise OSError("boom")
        return REAL_REPLACE(a, b)

    monkeypatch.setattr(cv.os, "link", _no_links)
    monkeypatch.setattr(cv.os, "replace", flaky)
    res = _convert(src, temp, False)
    assert not res.ok
    assert str(lib / "movie.mkv.original") in res.reason
    assert (lib / "movie.mkv.original").exists()


def test_second_job_with_same_final_name_is_refused_while_first_runs(dirs):
    lib, temp = dirs
    a = make_video(lib / "Movie.mp4", "h264")
    b = make_video(lib / "Movie.avi", "h264")
    a_bytes, b_bytes = a.read_bytes(), b.read_bytes()
    inner = {}

    def start_b_mid_job(cmd, d, p, c):
        out = run_ffmpeg(cmd, d, p, c)
        if "res" not in inner:
            inner["res"] = _convert(b, temp, True)  # a is mid-job and holds Movie.mkv
        return out

    res = _convert(a, temp, True, run_encode=start_b_mid_job)
    assert not inner["res"].ok
    assert inner["res"].reason == "Another conversion is already making that file."
    assert b.read_bytes() == b_bytes
    assert res.ok and res.new_path == lib / "Movie.mkv"
    assert probe(lib / "Movie.mkv").video_codec == "hevc"
    assert not a.exists()
    assert not _leftovers(lib, temp)


def test_claim_released_after_success_failure_and_exception(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    assert _convert(src, temp, False).ok
    assert not cv._IN_PROGRESS
    bad = make_video(lib / "other.mkv", "h264")
    assert not _convert(bad, temp, True, run_encode=lambda *a: EncodeOutcome(1, "x", False)).ok
    assert not cv._IN_PROGRESS

    def explode(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(cv, "_convert", explode)
    with pytest.raises(RuntimeError):
        _convert(bad, temp, True)
    assert not cv._IN_PROGRESS


def test_publish_never_overwrites_existing_final(tmp_path):
    staged = tmp_path / "a.mkv.1.forge-tmp"
    final = tmp_path / "a.mkv"
    staged.write_bytes(b"new")
    final.write_bytes(b"theirs")
    with pytest.raises(FileExistsError):
        cv._publish(staged, final)
    assert final.read_bytes() == b"theirs"


@pytest.mark.parametrize("mode", ["unreadable", "wrong_size"])
def test_staged_file_failing_check_aborts_cleanly(dirs, monkeypatch, mode):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()

    def staged_probe(p):
        info = REAL_PROBE(p)
        if Path(p).name.endswith(".forge-tmp"):
            if mode == "unreadable":
                raise ProbeError("bad")
            return dataclasses.replace(info, size_bytes=info.size_bytes + 1)
        return info

    monkeypatch.setattr(cv, "probe", staged_probe)
    res = _convert(src, temp, True)
    assert not res.ok
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)


def test_delete_same_name_aside_removal_failure_names_forge_old(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    monkeypatch.setattr(cv.os, "remove", lambda p: (_ for _ in ()).throw(OSError("locked")))
    res = _convert(src, temp, True)
    assert res.ok and res.bytes_saved == 0
    assert any(".forge-old" in w for w in res.warnings)
    assert not any("still there" in w for w in res.warnings)
    assert len(list(lib.glob("*.forge-old"))) == 1


def test_exclusive_create_never_truncates_another_staged_file(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()

    class Fixed:
        hex = "deadbeef" * 4

    monkeypatch.setattr(cv.uuid, "uuid4", lambda: Fixed)
    other = lib / "movie.mkv.deadbeef.forge-tmp"
    other.write_bytes(b"someone else")
    res = _convert(src, temp, True)
    assert not res.ok
    assert other.read_bytes() == b"someone else"
    assert src.read_bytes() == before


def test_encoder_exception_is_plain_failure(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()

    def missing(*a):
        raise FileNotFoundError("ffmpeg")

    res = _convert(src, temp, True, run_encode=missing)
    assert not res.ok and "FileNotFoundError" in res.detail
    assert src.read_bytes() == before and not _leftovers(lib, temp)


def test_dolby_vision_warning_kept_on_failure(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    monkeypatch.setattr(cv, "probe", lambda p: dataclasses.replace(REAL_PROBE(p), dolby_vision=True))
    res = _convert(src, temp, True, run_encode=lambda *a: EncodeOutcome(1, "x", False))
    assert not res.ok and any("Dolby Vision" in w for w in res.warnings)


def test_original_removal_failure_reports_zero_saved(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mp4", "h264")
    monkeypatch.setattr(cv.os, "remove", lambda p: (_ for _ in ()).throw(OSError("locked")))
    res = _convert(src, temp, True)
    assert res.ok and res.bytes_saved == 0
    assert any("still there" in w for w in res.warnings)
    assert src.exists()


def test_playback_check_fails_when_no_frames_decoded(tmp_path):
    good = make_video(tmp_path / "g.mkv", "hevc")
    assert cv.playback_ok(good, duration_s=2.0)
    # claiming it is far longer sends the tail check past the end: zero frames decoded
    assert not cv.playback_ok(good, duration_s=100.0)
    cut = tmp_path / "cut.mkv"
    cut.write_bytes(good.read_bytes()[:200])
    assert not cv.playback_ok(cut, duration_s=2.0)


def test_cleanup_old_removed_only_when_final_ok(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    good = make_video(lib / "a.mkv", "hevc")
    (lib / "a.mp4.12345678.forge-old").write_bytes(b"orig")      # final exists, ok -> removed
    (lib / "b.mkv").write_bytes(b"not video")                    # final broken, orig missing
    (lib / "b.mp4.12345678.forge-old").write_bytes(b"orig-b")    # -> renamed back
    (lib / "c.mp4").write_bytes(b"c-new")
    (lib / "c.mp4.12345678.forge-old").write_bytes(b"c-old")     # name taken -> left alone
    report = []
    n = cleanup_stale_temp(tmp_path / "temp", [lib], report)
    assert n == 1 and good.exists()
    assert not (lib / "a.mp4.12345678.forge-old").exists()
    assert (lib / "b.mp4").read_bytes() == b"orig-b"
    assert (lib / "c.mp4.12345678.forge-old").read_bytes() == b"c-old"
    assert len(report) == 2


def _dv_probe(profile, compat):
    return lambda p: dataclasses.replace(REAL_PROBE(p), dolby_vision=True,
                                         dv_profile=profile, dv_bl_compat_id=compat)


def test_dolby_vision_profile5_is_refused_and_original_untouched(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "m.mkv", "h264")
    before = src.read_bytes()
    monkeypatch.setattr(cv, "probe", _dv_probe(5, 0))
    called = []
    res = _convert(src, temp, True, run_encode=lambda *a, **k: called.append(1))
    assert not res.ok and "no regular HDR layer" in res.reason
    assert not called and src.read_bytes() == before
    assert sorted(p.name for p in lib.iterdir()) == ["m.mkv"]


def test_dolby_vision_no_base_layer_compat0_is_refused(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "m.mkv", "h264")
    monkeypatch.setattr(cv, "probe", _dv_probe(8, 0))
    assert "no regular HDR layer" in _convert(src, temp, False).reason


def test_dolby_vision_profile8_and_7_still_convert_with_warning(dirs, monkeypatch):
    lib, temp = dirs
    for name, (prof, compat) in (("a", (8, 1)), ("b", (7, 6))):
        src = make_video(lib / f"{name}.mkv", "h264")
        real = REAL_PROBE
        monkeypatch.setattr(cv, "probe", lambda p, pr=prof, c=compat: dataclasses.replace(
            real(p), dolby_vision=(p.name == src.name), dv_profile=pr, dv_bl_compat_id=c))
        res = _convert(src, temp, False)
        assert res.ok, (res.reason, res.detail)
        assert any("extra layer is dropped" in w for w in res.warnings)


def test_cleanup_restores_kept_original_only_for_crashed_job(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "a.mp4.original").write_bytes(b"orig-a")      # crashed job, names free -> restore
    (lib / "c.mkv.original").write_bytes(b"orig-c")      # same-name keep mode crash -> restore
    (lib / "B.MP4.original").write_bytes(b"orig-b")      # video-looking, no running job -> leave
    (lib / "notes.txt.original").write_bytes(b"notes")   # not a video -> leave
    (lib / "d.mp4.original").write_bytes(b"orig-d")
    (lib / "d.mkv").write_bytes(b"new")                  # would-be .mkv exists -> leave
    (lib / "e.mp4.original").write_bytes(b"orig-e")
    (lib / "e.mp4").write_bytes(b"other")                # stripped name exists -> leave
    crashed = {cv_key(lib / n) for n in ("a.mp4", "c.mkv", "d.mp4", "e.mp4", "notes.txt")}
    report = []
    cleanup_stale_temp(tmp_path / "temp", [lib], report, restore_for=crashed)
    assert (lib / "a.mp4").read_bytes() == b"orig-a" and not (lib / "a.mp4.original").exists()
    assert (lib / "c.mkv").read_bytes() == b"orig-c"
    for name in ("B.MP4.original", "notes.txt.original", "d.mp4.original", "e.mp4.original"):
        assert (lib / name).exists()
    assert not (lib / "notes.txt").exists() and not (lib / "d.mp4").exists()
    assert any("B.MP4.original" in line for line in report)


def test_cleanup_default_restores_nothing(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "a.mp4.original").write_bytes(b"orig-a")
    cleanup_stale_temp(tmp_path / "temp", [lib])
    cleanup_stale_temp(tmp_path / "temp", [lib], restore_for=set())
    assert (lib / "a.mp4.original").exists() and not (lib / "a.mp4").exists()


def test_cleanup_skips_hidden_and_root_server_folders(tmp_path):
    lib = tmp_path / "lib"
    skipped = [lib / "appdata" / "x.mkv.forge-tmp", lib / ".hidden" / "x.mkv.forge-tmp",
               lib / "isos" / "x.mkv.forge-tmp", lib / "Movies" / ".cache" / "x.mkv.forge-tmp"]
    seen = [lib / "Movies" / "appdata" / "x.mkv.forge-tmp"]  # only skipped at the root level
    for p in skipped + seen:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    assert cleanup_stale_temp(tmp_path / "temp", [lib]) == 1
    assert all(p.exists() for p in skipped) and not seen[0].exists()


# ---- waiting for playback to stop before the swap --------------------------

def test_the_original_is_untouched_until_playback_stops(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()
    answers, stages, seen = ["watched", "watched", ""], [], []

    def wait():
        seen.append(src.read_bytes() == before)
        return answers.pop(0)

    res = _convert(src, temp, False, wait_to_replace=wait, wait_poll_s=0.01,
                   on_stage=stages.append)
    assert res.ok and seen == [True, True, True]
    assert stages[-3:] == ["saving", "waiting", "saving"]


def test_cancel_while_waiting_keeps_the_original(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()
    asked = []

    res = _convert(src, temp, False, wait_to_replace=lambda: asked.append(1) or "watched",
                   wait_poll_s=0.01, should_cancel=lambda: len(asked) > 2)
    assert not res.ok and res.reason == "Cancelled."
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)


def test_a_file_changed_during_the_wait_is_not_replaced(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    answers = ["watched", ""]

    def wait():
        if len(answers) == 1:
            src.write_bytes(b"someone else's new file")
        return answers.pop(0)

    res = _convert(src, temp, False, wait_to_replace=wait, wait_poll_s=0.01)
    assert not res.ok and "changed while converting" in res.reason
    assert src.read_bytes() == b"someone else's new file"
    assert not _leftovers(lib, temp)
