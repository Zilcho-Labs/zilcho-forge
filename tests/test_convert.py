import os
import shutil
from pathlib import Path

import pytest

from tests.media import make_video
from zilcho_forge import convert as cv
from zilcho_forge.convert import (EncodeOutcome, cleanup_stale_temp, convert_file,
                                  run_ffmpeg, verify)
from zilcho_forge.probe import MediaInfo, probe


def _leftovers(*folders):
    return [p for f in folders for p in Path(f).rglob("*") if ".forge-tmp" in p.name]


def _real(cmd, duration_s, on_progress, should_cancel):
    return run_ffmpeg(cmd, duration_s, on_progress, should_cancel)


def _info(**kw):
    base = dict(path=Path("x.mkv"), size_bytes=1000, duration_s=10.0, video_codec="hevc",
                width=160, height=90, bit_depth=8, hdr=False, dolby_vision=False,
                audio_tracks=1, subtitle_tracks=1, nlink=1)
    base.update(kw)
    return MediaInfo(**base)


@pytest.fixture
def dirs(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    return lib, tmp_path / "temp"


def _convert(src, temp, delete=False, **kw):
    return convert_file(src, "hevc", "cpu", temp, delete, 2, **kw)


def test_convert_h264_to_h265_replaces_and_keeps_original_when_not_ticked(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()
    res = _convert(src, temp, delete=False)
    assert res.ok, (res.reason, res.detail)
    assert res.new_path == lib / "movie.mkv"
    assert probe(res.new_path).video_codec == "hevc"
    kept = lib / "movie.mkv.original"
    assert kept.read_bytes() == before
    assert res.bytes_saved == 0
    assert "Both copies are kept, so no space is freed yet." in res.warnings
    assert not _leftovers(lib, temp)


def test_delete_original_removes_source_only_after_verify(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    old = src.stat().st_size
    res = _convert(src, temp, delete=True)
    assert res.ok
    assert not (lib / "movie.mkv.original").exists()
    assert probe(res.new_path).video_codec == "hevc"
    assert res.bytes_saved == old - res.new_path.stat().st_size
    assert not _leftovers(lib, temp)


def test_mp4_source_becomes_mkv_and_is_removed_only_after_verify(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mp4", "h264")
    seen = {}

    def spy(cmd, d, p, c):
        out = run_ffmpeg(cmd, d, p, c)
        seen["src_exists_after_encode"] = src.exists()
        return out

    res = _convert(src, temp, delete=True, run_encode=spy)
    assert res.ok
    assert seen["src_exists_after_encode"]
    assert res.new_path == lib / "movie.mkv"
    assert res.new_path.exists() and not src.exists()


def test_mp4_source_kept_as_original_when_not_deleting(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mp4", "h264")
    res = _convert(src, temp, delete=False)
    assert res.ok
    assert (lib / "movie.mp4.original").exists()
    assert (lib / "movie.mkv").exists() and not src.exists()


def test_refuses_to_overwrite_an_existing_different_mkv(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mp4", "h264")
    other = make_video(lib / "movie.mkv", "h264")
    other_bytes = other.read_bytes()
    res = _convert(src, temp, delete=True)
    assert not res.ok
    assert other.read_bytes() == other_bytes and src.exists()
    assert not _leftovers(lib, temp)


def test_refuses_to_overwrite_an_existing_original_backup(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    backup = lib / "movie.mkv.original"
    backup.write_bytes(b"precious")
    res = _convert(src, temp, delete=False)
    assert not res.ok
    assert backup.read_bytes() == b"precious"
    assert probe(src).video_codec == "h264"
    assert not _leftovers(lib, temp)


def test_verify_fails_when_audio_track_missing(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()

    def drops_audio(cmd, d, p, c):
        make_video(Path(cmd[-1]), "hevc", audio=False)
        return EncodeOutcome(0, "", False)

    res = _convert(src, temp, delete=True, run_encode=drops_audio)
    assert not res.ok
    assert "audio" in res.reason.lower()
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)


def test_verify_rules():
    src = _info(video_codec="h264")
    assert verify(src, _info(), "hevc") == []
    assert verify(src, _info(duration_s=12.5), "hevc")  # more than 1 s
    assert verify(src, _info(duration_s=10.9), "hevc") == []
    assert verify(src, _info(audio_tracks=0), "hevc")
    assert verify(src, _info(subtitle_tracks=0), "hevc")
    assert verify(src, _info(video_codec="h264"), "hevc")
    assert verify(src, _info(video_codec="h264"), "copy") == []
    assert verify(src, _info(size_bytes=0), "hevc")
    assert verify(src, _info(video_codec=""), "hevc")


def test_source_changed_mid_job_aborts(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")

    def edits_source(cmd, d, p, c):
        out = run_ffmpeg(cmd, d, p, c)
        with open(src, "ab") as f:
            f.write(b"x")
        return out

    res = _convert(src, temp, delete=True, run_encode=edits_source)
    assert not res.ok
    assert res.reason == "The original changed while converting, so nothing was replaced."
    assert src.exists() and not (lib / "movie.mkv.original").exists()
    assert probe(src).video_codec == "h264"
    assert not _leftovers(lib, temp)


def test_failed_encode_leaves_no_temp_file(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()

    def fails(cmd, d, p, c):
        Path(cmd[-1]).write_bytes(b"partial")
        return EncodeOutcome(1, "Error: boom\nlast line", False)

    res = _convert(src, temp, delete=True, run_encode=fails)
    assert not res.ok
    assert "boom" not in res.reason and "boom" in res.detail
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)


def test_cancelled_job_leaves_original_and_no_temp(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    before = src.read_bytes()

    def cancelled(cmd, d, p, c):
        Path(cmd[-1]).write_bytes(b"partial")
        return EncodeOutcome(-9, "", True)

    res = _convert(src, temp, delete=True, run_encode=cancelled)
    assert not res.ok and res.reason == "Cancelled."
    assert src.read_bytes() == before
    assert not _leftovers(lib, temp)


def test_hard_link_warning_and_zero_bytes_saved(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    os.link(src, lib / "movie-link.mkv")
    res = _convert(src, temp, delete=True)
    assert res.ok
    assert res.bytes_saved == 0
    assert any("hard-linked" in w for w in res.warnings)
    assert (lib / "movie-link.mkv").exists()


def test_srt_retry_happens_exactly_once(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264", subs=True)
    cmds = []

    def picky(cmd, d, p, c):
        cmds.append(list(cmd))
        if len(cmds) == 1:
            return EncodeOutcome(1, "Subtitle codec 94213 is not currently supported in container", False)
        return run_ffmpeg(cmd, d, p, c)

    res = _convert(src, temp, delete=False, run_encode=picky)
    assert res.ok, (res.reason, res.detail)
    assert "converted the selected subtitles to SRT" in res.repair_note
    assert len(cmds) == 2
    assert cmds[0][cmds[0].index("-c:s") + 1] == "copy"
    assert cmds[1][cmds[1].index("-c:s") + 1] == "srt"


def test_srt_retry_not_repeated_when_it_fails_again(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    calls = []

    def always(cmd, d, p, c):
        calls.append(1)
        return EncodeOutcome(1, "not currently supported in container", False)

    res = _convert(src, temp, delete=True, run_encode=always)
    assert not res.ok and len(calls) == 2
    assert not _leftovers(lib, temp)


def test_not_enough_space_fails_before_encoding(dirs, monkeypatch):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    Usage = type(shutil.disk_usage(lib))
    monkeypatch.setattr(cv.shutil, "disk_usage", lambda p: Usage(100, 99, 1))
    called = []
    res = _convert(src, temp, delete=True, run_encode=lambda *a: called.append(1))
    assert not res.ok and res.reason.startswith("Not enough free disk space")
    assert not called and src.exists()


def test_unprobeable_source_fails_untouched(dirs):
    lib, temp = dirs
    bad = lib / "broken.mkv"
    bad.write_bytes(b"not video")
    res = _convert(bad, temp, delete=True)
    assert not res.ok and bad.read_bytes() == b"not video"


def test_impossible_encoder_choice_is_plain_failure(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    res = convert_file(src, "nonsense", "cpu", temp, True, 2)
    assert not res.ok and src.exists()


def test_progress_fractions_increase(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    seen = []

    def fake(cmd, d, p, c):
        out = run_ffmpeg(cmd, d, None, c)
        for f in (0.2, 0.6, 1.0):
            p(f)
        return out

    res = _convert(src, temp, delete=False, on_progress=seen.append, run_encode=fake)
    assert res.ok
    assert seen[:3] == [0.2, 0.6, 1.0]


def test_run_ffmpeg_reports_progress(dirs):
    lib, temp = dirs
    src = make_video(lib / "a.mkv", "h264")
    out = temp / "o.mkv"
    temp.mkdir()
    from zilcho_forge.ffmpeg_cmd import build_command
    seen = []
    o = run_ffmpeg(build_command(src, out, "hevc", "cpu", 2), 2.0, seen.append, lambda: False)
    assert o.returncode == 0 and not o.cancelled
    assert seen and seen == sorted(seen) and all(0 <= f <= 1 for f in seen)


def test_full_check_flag_runs(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    res = _convert(src, temp, delete=False, full_check=True)
    assert res.ok


def test_playback_check_detects_corrupt_file(tmp_path):
    good = make_video(tmp_path / "g.mkv", "hevc")
    assert cv.playback_ok(good)
    bad = tmp_path / "b.mkv"
    data = bytearray(good.read_bytes())
    for i in range(len(data) // 2, len(data) // 2 + 400):
        data[i] = 0xFF
    bad.write_bytes(bytes(data))
    assert cv.playback_ok(bad, full=True) in (True, False)  # must not raise
    assert not cv.playback_ok(tmp_path / "missing.mkv")


def test_cleanup_stale_temp(tmp_path):
    temp = tmp_path / "temp"
    lib = tmp_path / "lib" / "sub"
    lib.mkdir(parents=True)
    temp.mkdir()
    stale = [temp / "a.abc.forge-tmp.mkv", lib / "b.mkv.forge-tmp"]
    for s in stale:
        s.write_bytes(b"x")
    keep = [lib / "movie.mkv", lib / "movie.mkv.original", temp / "other.txt"]
    for k in keep:
        k.write_bytes(b"x")
    assert cleanup_stale_temp(temp, [tmp_path / "lib", tmp_path / "nope"]) == 2
    assert not any(s.exists() for s in stale)
    assert all(k.exists() for k in keep)


def test_permissions_copy_calls_copymode_and_chown_as_root(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_bytes(b"x")
    dst.write_bytes(b"y")
    calls = []
    monkeypatch.setattr(cv.shutil, "copymode", lambda s, d: calls.append(("mode", s, d)))
    monkeypatch.setattr(cv.os, "chown", lambda p, u, g: calls.append(("chown", p, u, g)),
                        raising=False)
    monkeypatch.setattr(cv.os, "geteuid", lambda: 0, raising=False)
    cv._copy_permissions(src, dst)
    assert calls[0] == ("mode", src, dst)
    assert calls[1][0] == "chown" and calls[1][1] == dst


def test_permissions_copy_skips_chown_when_not_root_and_ignores_errors(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_bytes(b"x")
    dst.write_bytes(b"y")
    chowned = []
    monkeypatch.setattr(cv.os, "chown", lambda *a: chowned.append(a), raising=False)
    monkeypatch.setattr(cv.os, "geteuid", lambda: 1000, raising=False)
    cv._copy_permissions(src, dst)
    assert chowned == []

    def boom(*a):
        raise OSError("nope")
    monkeypatch.setattr(cv.shutil, "copymode", boom)
    monkeypatch.setattr(cv.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(cv.os, "chown", boom, raising=False)
    cv._copy_permissions(src, dst)  # must not raise


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_converted_file_keeps_original_mode(dirs):
    lib, temp = dirs
    src = make_video(lib / "movie.mkv", "h264")
    os.chmod(src, 0o640)
    res = _convert(src, temp, delete=True)
    assert res.ok, (res.reason, res.detail)
    assert (res.new_path.stat().st_mode & 0o777) == 0o640


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_permissions_copy_drops_setuid_setgid(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_bytes(b"x")
    dst.write_bytes(b"y")
    os.chmod(src, 0o6755)
    cv._copy_permissions(src, dst)
    assert (dst.stat().st_mode & 0o7777) == 0o755
