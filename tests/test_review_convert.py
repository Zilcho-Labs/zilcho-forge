"""Hold mode: the old video goes to the waiting folder, the new one takes its place."""
import os
import shutil
from pathlib import Path

import pytest

from tests.media import make_video
from zilcho_forge import convert as cv
from zilcho_forge import safemove
from zilcho_forge.convert import cleanup_stale_temp, convert_file
from zilcho_forge.probe import probe

HELD_WARNING = "The old video is in your waiting folder; space is freed when you delete it."


class Crash(BaseException):
    """Stands in for the process dying (not an Exception, so nothing catches it)."""


@pytest.fixture
def dirs(tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    return lib, tmp_path / "temp", tmp_path / "waiting"


def _hold(src, temp, review, lib, delete=False, **kw):
    return convert_file(src, "hevc", "cpu", temp, delete, 2, review_dir=review,
                        library_roots=[lib], **kw)


def _stray(*folders):
    return [p for f in folders for p in Path(f).rglob("*")
            if any(m in p.name for m in (".forge-tmp", ".forge-hold", ".forge-old", ".original"))]


def test_hold_moves_original_to_mirrored_waiting_path(dirs):
    lib, temp, review = dirs
    src = make_video(lib / "Movies" / "a.mkv", "h264")
    before = src.read_bytes()
    res = _hold(src, temp, review, lib)
    assert res.ok, (res.reason, res.detail)
    held = review / "Library" / "Movies" / "a.mkv"
    assert res.held_path == held
    assert held.read_bytes() == before
    assert res.original_path == src and res.original_size == len(before)
    assert res.new_path == src and probe(src).video_codec == "hevc"
    assert res.bytes_saved == 0
    assert HELD_WARNING in res.warnings
    assert "Both copies are kept, so no space is freed yet." not in res.warnings
    assert not _stray(lib, temp, review)


def test_hold_mp4_to_mkv(dirs):
    lib, temp, review = dirs
    src = make_video(lib / "a.mp4", "h264")
    before = src.read_bytes()
    res = _hold(src, temp, review, lib)
    assert res.ok, (res.reason, res.detail)
    assert res.new_path == lib / "a.mkv" and not src.exists()
    assert res.held_path == review / "Library" / "a.mp4"
    assert res.held_path.read_bytes() == before
    assert res.original_path == src
    assert not _stray(lib, temp, review)


def test_hold_adds_numeric_suffix_never_overwrites(dirs):
    lib, temp, review = dirs
    src = make_video(lib / "a.mkv", "h264")
    before = src.read_bytes()
    taken = review / "Library" / "a.mkv"
    taken.parent.mkdir(parents=True)
    taken.write_bytes(b"someone else's file")
    res = _hold(src, temp, review, lib)
    assert res.ok, (res.reason, res.detail)
    assert res.held_path == review / "Library" / "a (2).mkv"
    assert res.held_path.read_bytes() == before
    assert taken.read_bytes() == b"someone else's file"


def test_move_failure_falls_back_to_original_beside_file(dirs, monkeypatch):
    lib, temp, review = dirs
    src = make_video(lib / "a.mkv", "h264")
    before = src.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(cv, "move_to_review", boom)
    res = _hold(src, temp, review, lib)
    assert res.ok, (res.reason, res.detail)
    assert res.held_path is None
    assert (lib / "a.mkv.original").read_bytes() == before
    assert probe(lib / "a.mkv").video_codec == "hevc"
    assert ("The old video could not be moved to the waiting folder, so it was left next to "
            "the new one as a.mkv.original.") in res.warnings
    assert res.bytes_saved == 0
    assert not [p for p in lib.rglob("*") if ".forge-" in p.name]


def test_fallback_name_taken_leaves_aside_and_says_where(dirs, monkeypatch):
    lib, temp, review = dirs
    src = make_video(lib / "a.mkv", "h264")
    before = src.read_bytes()
    monkeypatch.setattr(cv, "move_to_review",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("nope")))
    # the .original name appears between the early check and the fallback
    real = cv.os.replace

    def spy(a, b):
        real(a, b)
        if str(b).endswith(".forge-hold"):
            (lib / "a.mkv.original").write_bytes(b"x")

    monkeypatch.setattr(cv.os, "replace", spy)
    res = _hold(src, temp, review, lib)
    assert res.ok
    assert (lib / "a.mkv.original").read_bytes() == b"x"
    olds = list(lib.glob("*.forge-hold"))
    assert len(olds) == 1 and olds[0].read_bytes() == before
    assert any(olds[0].name in w for w in res.warnings)


def test_crash_after_publish_is_recovered_into_waiting_folder(dirs, monkeypatch):
    lib, temp, review = dirs
    src = make_video(lib / "Movies" / "a.mkv", "h264")
    before = src.read_bytes()

    def crash(*a, **k):
        raise Crash()

    monkeypatch.setattr(cv, "move_to_review", crash)
    with pytest.raises(Crash):
        _hold(src, temp, review, lib)
    olds = list((lib / "Movies").glob("*.forge-hold"))
    assert len(olds) == 1 and olds[0].read_bytes() == before     # recoverable
    assert probe(src).video_codec == "hevc"
    monkeypatch.undo()

    held_calls = []
    report = []
    cleanup_stale_temp(temp, [lib], report, review_dir=review,
                       on_held=lambda *a: held_calls.append(a))
    held = review / "Library" / "Movies" / "a.mkv"
    assert held.read_bytes() == before
    assert not list(lib.rglob("*.forge-hold"))
    assert held_calls == [(src, held, src, len(before))]


def test_cleanup_without_review_dir_still_deletes_old(dirs):
    lib, temp, review = dirs
    make_video(lib / "a.mkv", "hevc")
    old = lib / "a.mkv.abcd1234.forge-old"
    old.write_bytes(b"old")
    cleanup_stale_temp(temp, [lib])
    assert not old.exists() and not review.exists()


def test_cleanup_move_failure_keeps_old_file(dirs, monkeypatch):
    lib, temp, review = dirs
    make_video(lib / "a.mkv", "hevc")
    old = lib / "a.mkv.abcd1234.forge-hold"
    old.write_bytes(b"old")
    monkeypatch.setattr(cv, "move_to_review",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("no space")))
    report = []
    cleanup_stale_temp(temp, [lib], report, review_dir=review,
                       on_held=lambda *a: pytest.fail("must not register"))
    assert not old.exists() and (lib / "a.mkv.original").read_bytes() == b"old"
    assert any("Kept the old video" in r for r in report)


def test_cleanup_removes_stale_temp_in_waiting_folder(dirs):
    lib, temp, review = dirs
    (review / "Library").mkdir(parents=True)
    stale = review / "Library" / "a.mkv.deadbeef.forge-tmp"
    stale.write_bytes(b"half")
    held = review / "Library" / "a.mkv"
    held.write_bytes(b"real held file")
    cleanup_stale_temp(temp, [lib], review_dir=review)
    assert not stale.exists() and held.read_bytes() == b"real held file"


def test_waiting_folder_inside_library_is_skipped_by_cleanup(tmp_path):
    lib = tmp_path / "Library"
    review = lib / "_waiting"
    (review / "Library").mkdir(parents=True)
    make_video(lib / "a.mkv", "hevc")
    inside_old = review / "Library" / "a.mkv.abcd1234.forge-hold"
    inside_old.write_bytes(b"do not touch")
    orig = review / "Library" / "b.mp4.original"
    orig.write_bytes(b"do not touch")
    cleanup_stale_temp(tmp_path / "temp", [lib], review_dir=review,
                       restore_for={cv.path_key(review / "Library" / "b.mp4")})
    assert inside_old.read_bytes() == b"do not touch"
    assert orig.read_bytes() == b"do not touch"


def test_delete_mode_ignores_review_dir(dirs):
    lib, temp, review = dirs
    src = make_video(lib / "a.mkv", "h264")
    res = _hold(src, temp, review, lib, delete=True, full_check=True)
    assert res.ok and res.held_path is None
    assert not review.exists() or not any(review.rglob("*"))
    assert not _stray(lib, temp)


def test_no_review_dir_keeps_old_behaviour(dirs):
    lib, temp, _ = dirs
    src = make_video(lib / "a.mkv", "h264")
    res = convert_file(src, "hevc", "cpu", temp, False, 2)
    assert res.ok and res.held_path is None
    assert (lib / "a.mkv.original").exists()
    assert "Both copies are kept, so no space is freed yet." in res.warnings


# ---- safemove ------------------------------------------------------------------

def test_move_to_review_copy_path_when_link_fails(tmp_path, monkeypatch):
    src = tmp_path / "s.bin"
    src.write_bytes(b"x" * 5000)
    monkeypatch.setattr(safemove.os, "link", lambda *a: (_ for _ in ()).throw(OSError("xdev")))
    placed, removed = safemove.move_to_review(src, tmp_path / "w" / "d" / "s.bin")
    assert removed and not src.exists()
    assert placed.read_bytes() == b"x" * 5000
    assert not [p for p in (tmp_path / "w").rglob("*") if ".forge-tmp" in p.name]


def test_move_to_review_failed_copy_leaves_source_and_no_partial(tmp_path, monkeypatch):
    src = tmp_path / "s.bin"
    src.write_bytes(b"x" * 5000)
    monkeypatch.setattr(safemove.os, "link", lambda *a: (_ for _ in ()).throw(OSError("xdev")))
    monkeypatch.setattr(safemove.shutil, "copyfileobj",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        safemove.move_to_review(src, tmp_path / "w" / "s.bin")
    assert src.read_bytes() == b"x" * 5000
    assert not list((tmp_path / "w").rglob("*.*"))


def test_mirror_path_uses_root_folder_name(tmp_path):
    root = tmp_path / "Movies"
    p = safemove.mirror_path(tmp_path / "w", [root], root / "A" / "b.mkv")
    assert p == tmp_path / "w" / "Movies" / "A" / "b.mkv"
