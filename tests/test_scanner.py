import os
import sqlite3

import pytest

from tests.media import make_multitrack, make_video
from zilcho_forge.db import Database
from zilcho_forge.probe import ProbeError, Track
from zilcho_forge.scanner import scan


def _rows(db, root):
    return db.files_under(root)


def test_scan_stores_video_files_only(tmp_path):
    make_video(tmp_path / "a.mkv")
    (tmp_path / "a.nfo").write_text("x")
    (tmp_path / "a.srt").write_text("x")
    (tmp_path / "poster.jpg").write_bytes(b"x")
    db = Database(":memory:")
    result = scan(tmp_path, db)
    rows = _rows(db, tmp_path)
    assert len(rows) == 1
    assert rows[0].path.endswith("/a.mkv")
    assert (result.files, result.errors) == (1, 0)


def test_scan_records_unprobeable_file_as_failed(tmp_path):
    (tmp_path / "bad.mkv").write_bytes(b"not a video")
    make_video(tmp_path / "good.mkv")
    db = Database(":memory:")
    result = scan(tmp_path, db)
    assert result.errors == 1
    bad = db.get(tmp_path / "bad.mkv")
    assert bad.state == "failed"
    assert bad.video_codec == "unknown"
    assert bad.fail_reason
    assert db.get(tmp_path / "good.mkv").state == "pending"


def test_rescan_updates_changed_file(tmp_path):
    p = make_video(tmp_path / "a.mkv", codec="h264")
    db = Database(":memory:")
    scan(tmp_path, db)
    assert db.get(p).video_codec == "h264"
    p.unlink()
    make_video(p, codec="hevc", seconds=3)
    scan(tmp_path, db)
    rows = _rows(db, tmp_path)
    assert len(rows) == 1
    assert rows[0].video_codec == "hevc"


def test_files_under_respects_folder_boundary():
    from zilcho_forge.probe import MediaInfo
    from pathlib import Path

    def info(p):
        return MediaInfo(Path(p), 1, 1.0, "h264", 1, 1, 8, False, False, 0, 0, 1)

    db = Database(":memory:")
    db.upsert_file(info("/lib/Show/a.mkv"), mtime=1.0)
    db.upsert_file(info("/lib/Show 2/b.mkv"), mtime=1.0)
    paths = [r.path for r in db.files_under("/lib/Show")]
    assert paths == ["/lib/Show/a.mkv"]
    assert [r.path for r in db.files_under("/lib/Show/")] == ["/lib/Show/a.mkv"]


def test_unchanged_files_are_skipped(tmp_path):
    make_video(tmp_path / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    db.set_state(tmp_path / "a.mkv", "queued")
    seen = []
    result = scan(tmp_path, db, on_progress=seen.append)
    assert (result.files, result.skipped, result.errors) == (1, 1, 0)
    assert len(seen) == 1
    assert db.get(tmp_path / "a.mkv").state == "queued"


def test_changed_file_resets_state_unless_queued(tmp_path):
    p = make_video(tmp_path / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    db.set_state(p, "failed", "boom")
    st = p.stat()
    os.utime(p, (st.st_atime, st.st_mtime + 100))
    scan(tmp_path, db)
    row = db.get(p)
    assert row.state == "pending" and row.fail_reason == ""
    db.set_state(p, "queued")
    os.utime(p, (st.st_atime, st.st_mtime + 200))
    scan(tmp_path, db)
    assert db.get(p).state == "queued"


def test_remove_missing_deletes_rows_not_seen(tmp_path):
    a = make_video(tmp_path / "a.mkv")
    b = make_video(tmp_path / "b.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    b.unlink()
    scan(tmp_path, db)
    assert [r.path for r in _rows(db, tmp_path)] == [a.as_posix()]


def test_scan_ignores_original_and_temp_files(tmp_path):
    import shutil
    a = make_video(tmp_path / "a.mkv")
    shutil.copy(a, tmp_path / "a.mkv.original")
    shutil.copy(a, tmp_path / "a.forge-tmp.mkv")
    shutil.copy(a, tmp_path / "a.12345678.forge-old.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    assert len(_rows(db, tmp_path)) == 1


def test_mark_failed_keeps_queued_state(tmp_path):
    p = make_video(tmp_path / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    db.set_state(p, "queued")
    p.write_bytes(b"corrupt now")
    result = scan(tmp_path, db)
    assert result.errors == 1
    row = db.get(p)
    assert row.state == "queued" and row.video_codec == "h264"


def test_nonexistent_root_leaves_rows_intact(tmp_path):
    make_video(tmp_path / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    result = scan(tmp_path / "gone", db)
    assert result.errors == 1 and result.files == 0
    assert len(db.files_under(tmp_path)) == 1
    db.set_state(tmp_path / "a.mkv", "done")
    scan(tmp_path / "gone", db)
    assert db.get(tmp_path / "a.mkv").state == "done"


def test_walk_error_leaves_rows_intact(tmp_path, monkeypatch):
    make_video(tmp_path / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)

    def bad_walk(top, followlinks=False, onerror=None):
        onerror(PermissionError("denied"))
        return iter(())

    monkeypatch.setattr(os, "walk", bad_walk)
    result = scan(tmp_path, db)
    assert result.errors == 1
    assert len(db.files_under(tmp_path)) == 1


def test_relative_root_stored_absolute(tmp_path, monkeypatch):
    make_video(tmp_path / "lib" / "a.mkv")
    monkeypatch.chdir(tmp_path)
    db = Database(":memory:")
    scan("lib", db)
    rows = db.files_under(tmp_path / "lib")
    assert len(rows) == 1 and os.path.isabs(rows[0].path)


def test_dot_directories_pruned(tmp_path):
    make_video(tmp_path / ".git" / "x.mkv")
    make_video(tmp_path / "ok" / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    assert [r.path.rsplit("/", 1)[1] for r in db.files_under(tmp_path)] == ["a.mkv"]


def test_probe_oserror_does_not_abort_scan(tmp_path, monkeypatch):
    make_video(tmp_path / "a.mkv")
    make_video(tmp_path / "b.mkv")
    db = Database(":memory:")
    import zilcho_forge.scanner as sc
    real = sc.probe

    def flaky(path):
        if path.name == "a.mkv":
            raise OSError("io")
        return real(path)

    monkeypatch.setattr(sc, "probe", flaky)
    result = scan(tmp_path, db)
    assert result.errors == 1
    assert db.get(tmp_path / "a.mkv").state == "failed"
    assert db.get(tmp_path / "b.mkv").state == "pending"


def test_special_filenames_stored(tmp_path):
    p = make_video(tmp_path / "Café [1080p] Show S01E01.mkv")
    db = Database(":memory:")
    result = scan(tmp_path, db)
    assert result.errors == 0
    assert db.get(p).video_codec == "h264"


def test_files_under_folder_with_special_chars():
    from zilcho_forge.probe import MediaInfo
    from pathlib import Path

    def info(p):
        return MediaInfo(Path(p), 1, 1.0, "h264", 1, 1, 8, False, False, 0, 0, 1)

    db = Database(":memory:")
    for d in ("/lib/100%", "/lib/100x", "/lib/a_b", "/lib/axb", "/lib/[x]", "/lib/x"):
        db.upsert_file(info(d + "/f.mkv"), mtime=1.0)
    assert [r.path for r in db.files_under("/lib/100%")] == ["/lib/100%/f.mkv"]
    assert [r.path for r in db.files_under("/lib/a_b")] == ["/lib/a_b/f.mkv"]
    assert [r.path for r in db.files_under("/lib/[x]")] == ["/lib/[x]/f.mkv"]


def test_done_row_survives_unchanged_rescan(tmp_path):
    p = make_video(tmp_path / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    db.set_state(p, "done")
    scan(tmp_path, db)
    assert db.get(p).state == "done"


def test_unreadable_file_reason_is_plain_and_has_no_path(tmp_path):
    (tmp_path / "bad.mkv").write_bytes(b"not a video")
    db = Database(":memory:")
    scan(tmp_path, db)
    reason = db.get(tmp_path / "bad.mkv").fail_reason
    assert reason == "This file could not be read. It may be damaged."
    assert str(tmp_path) not in reason and "ffprobe" not in reason


def test_scan_skips_hidden_and_root_server_folders(tmp_path):
    for d in ("appdata", ".trash", "system", "Movies/.hidden"):
        make_video(tmp_path / d / "a.mkv")
    make_video(tmp_path / "Movies" / "appdata" / "keep.mkv")
    db = Database(":memory:")
    assert scan(tmp_path, db).files == 1
    assert db.get(tmp_path / "Movies" / "appdata" / "keep.mkv") is not None


_OLD_FILES_SCHEMA = """
CREATE TABLE files (
    path TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL, mtime REAL NOT NULL,
    video_codec TEXT NOT NULL, duration_s REAL NOT NULL, width INTEGER NOT NULL,
    height INTEGER NOT NULL, bit_depth INTEGER NOT NULL, hdr INTEGER NOT NULL,
    dolby_vision INTEGER NOT NULL, audio_tracks INTEGER NOT NULL,
    subtitle_tracks INTEGER NOT NULL, nlink INTEGER NOT NULL, state TEXT NOT NULL,
    fail_reason TEXT NOT NULL DEFAULT ''
)
"""


def _old_database(path, video):
    """A database as Forge 0.1 left it, holding one converted file."""
    st = video.stat()
    conn = sqlite3.connect(path)
    conn.execute(_OLD_FILES_SCHEMA)
    conn.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (video.as_posix(), st.st_size, st.st_mtime, "h264", 2.0, 160, 90, 8, 0, 0,
                  2, 1, 1, "done", ""))
    conn.commit()
    conn.close()


def test_old_database_upgrades_in_place(tmp_path):
    video = make_multitrack(tmp_path / "lib" / "a.mkv")
    _old_database(tmp_path / "old.db", video)
    for _ in range(2):  # opening again must not try to add the column twice
        row = Database(tmp_path / "old.db").get(video)
        assert row.tracks is None
        assert (row.state, row.audio_tracks) == ("done", 2)


def test_scan_fills_in_missing_tracks_and_keeps_state(tmp_path):
    video = make_multitrack(tmp_path / "lib" / "a.mkv")
    _old_database(tmp_path / "old.db", video)
    db = Database(tmp_path / "old.db")
    result = scan(tmp_path / "lib", db)
    assert (result.files, result.skipped, result.errors) == (1, 0, 0)
    row = db.get(video)
    assert row.state == "done"
    assert [(t.kind, t.language) for t in row.tracks] == [
        ("audio", "eng"), ("audio", "jpn"), ("subtitle", "eng")]
    assert all(isinstance(t, Track) for t in row.tracks)
    assert db.files_under(tmp_path / "lib")[0].tracks == row.tracks


def test_scan_does_not_reprobe_files_with_tracks(tmp_path, monkeypatch):
    import zilcho_forge.scanner as sc
    make_video(tmp_path / "a.mkv")
    make_video(tmp_path / "silent.mkv", audio=False)  # recorded as "no tracks", not unknown
    (tmp_path / "bad.mkv").write_bytes(b"not a video")
    db = Database(":memory:")
    scan(tmp_path, db)
    assert db.get(tmp_path / "silent.mkv").tracks == []

    def boom(path):
        raise AssertionError(f"probed again: {path}")

    monkeypatch.setattr(sc, "probe", boom)
    result = scan(tmp_path, db)
    assert (result.files, result.skipped, result.errors) == (3, 3, 0)


def test_failed_track_backfill_keeps_the_old_row(tmp_path, monkeypatch):
    import zilcho_forge.scanner as sc
    video = make_video(tmp_path / "lib" / "a.mkv")
    _old_database(tmp_path / "old.db", video)
    db = Database(tmp_path / "old.db")

    def boom(path):
        raise ProbeError("busy")

    monkeypatch.setattr(sc, "probe", boom)
    result = scan(tmp_path / "lib", db)
    assert result.errors == 1
    row = db.get(video)
    assert (row.state, row.video_codec, row.tracks) == ("done", "h264", None)


@pytest.mark.parametrize("stored", ["garbage", "{}", '[{"index": 1}]', "[1]"])
def test_unreadable_stored_tracks_count_as_not_recorded(tmp_path, stored):
    video = make_video(tmp_path / "lib" / "a.mkv")
    db = Database(tmp_path / "f.db")
    scan(tmp_path / "lib", db)
    conn = sqlite3.connect(tmp_path / "f.db")
    conn.execute("UPDATE files SET tracks=?", (stored,))
    conn.commit()
    conn.close()
    assert db.get(video).tracks is None
    scan(tmp_path / "lib", db)
    assert [t.kind for t in db.get(video).tracks] == ["audio"]


@pytest.mark.parametrize("probe_fails", [False, True])
def test_a_file_that_changes_during_the_probe_is_not_recorded(tmp_path, monkeypatch, probe_fails):
    from zilcho_forge import scanner

    p = make_video(tmp_path / "a.mkv")
    db = Database(":memory:")
    scan(tmp_path, db)
    before = db.get(p)
    os.utime(p, (1, 1))  # looks changed, so the next scan probes it again
    real = scanner.probe

    def converter_gets_there_first(path):
        info = real(path)
        with open(path, "ab") as f:
            f.write(b"x")
        db.set_state(path, "done")
        if probe_fails:
            raise ProbeError("half written")
        return info

    monkeypatch.setattr(scanner, "probe", converter_gets_there_first)
    result = scan(tmp_path, db)
    after = db.get(p)
    assert (after.size_bytes, after.mtime, after.state) == (before.size_bytes, before.mtime, "done")
    assert (result.skipped, result.errors) == (1, 0)


def test_files_under_fast_range_and_direct_paths():
    from pathlib import Path
    from zilcho_forge.probe import MediaInfo, Track

    def info(p):
        return MediaInfo(Path(p), 100, 1.0, "h264", 10.0, 1920, 1080, 8, False, False, 1, 0, 1,
                         [Track(1, "audio", "aac", "eng", 2, False, True, "")])

    db = Database(":memory:")
    for p in ("/media/top.mkv", "/media/movies/a.mkv", "/media/movies/sub/b.mkv",
              "/media0/other.mkv", "/media-old/other.mkv", "/media_x/other.mkv"):
        db.upsert_file(info(p), mtime=1.0)

    full = db.files_under("/media")
    fast = db.files_under("/media", with_tracks=False)
    assert [r.path for r in full] == ["/media/movies/a.mkv", "/media/movies/sub/b.mkv", "/media/top.mkv"]
    assert [r.path for r in fast] == [r.path for r in full]
    assert all(r.tracks is not None for r in full)
    assert all(r.tracks is None for r in fast)
    assert [(r.size_bytes, r.video_codec, r.width, r.height, r.hdr) for r in fast] == [
        (r.size_bytes, r.video_codec, r.width, r.height, r.hdr) for r in full]

    assert db.direct_file_paths("/media") == {"/media/top.mkv"}
    assert db.direct_file_paths("/media/movies") == {"/media/movies/a.mkv"}
    assert db.direct_file_paths("/media/movies/sub") == {"/media/movies/sub/b.mkv"}
    assert db.direct_file_paths("/media0") == {"/media0/other.mkv"}
