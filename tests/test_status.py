import time

from tests.media import make_video
from zilcho_forge.db import Database, FileRow
from zilcho_forge.scanner import scan
from zilcho_forge.status import folder_status, status_tree

ROOT = "/media/TV Shows"


def row(path, codec="hevc", state="pending"):
    return FileRow(path=path, size_bytes=1, mtime=1.0, video_codec=codec,
                   duration_s=1.0, width=1, height=1, bit_depth=8, hdr=False,
                   dolby_vision=False, audio_tracks=1, subtitle_tracks=0,
                   nlink=1, state=state, fail_reason="")


class StubDb:
    def __init__(self, rows):
        self.rows = rows

    def files_under(self, prefix):
        return list(self.rows)


def _insert(db, rows):
    db._conn.executemany(
        "INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
        [(r.path, r.size_bytes, r.mtime, r.video_codec, r.duration_s, r.width,
          r.height, r.bit_depth, int(r.hdr), int(r.dolby_vision), r.audio_tracks,
          r.subtitle_tracks, r.nlink, r.state, r.fail_reason) for r in rows])
    db._conn.commit()


def test_folder_status_priority():
    assert folder_status([], "hevc") == "grey"
    h, a = row("/a/1.mkv"), row("/a/2.mkv", codec="h264")
    assert folder_status([h, a], "hevc") == "blue"
    assert folder_status([h], "hevc") == "green"
    assert folder_status([a], "hevc") == "grey"
    assert folder_status([h, row("/a/3.mkv", state="queued")], "hevc") == "yellow"
    assert folder_status([h, row("/a/3.mkv", state="queued"),
                          row("/a/4.mkv", state="failed")], "hevc") == "red"
    # done rows are judged by codec like any other
    assert folder_status([row("/a/1.mkv", state="done")], "hevc") == "green"
    # a failed row never counts as in target
    assert folder_status([row("/a/1.mkv", state="failed")], "hevc") == "red"


def test_show_example_rolls_up():
    show = f"{ROOT}/Show"
    rows = [row(f"{show}/Season 1/e1.mkv"), row(f"{show}/Season 1/e2.mkv"),
            row(f"{show}/Season 2/e1.mkv"), row(f"{show}/Season 2/e2.mkv", codec="h264"),
            row(f"{show}/Season 3/e1.mkv", codec="h264")]
    tree = status_tree(StubDb(rows), ROOT, "hevc")
    assert tree[f"{show}/Season 1"] == "green"
    assert tree[f"{show}/Season 2"] == "blue"
    assert tree[f"{show}/Season 3"] == "grey"
    assert tree[show] == "blue"
    assert tree[ROOT] == "blue"


def test_empty_folder_is_grey():
    assert status_tree(StubDb([]), ROOT, "hevc") == {ROOT: "grey"}


def test_one_failure_makes_parents_red():
    show = f"{ROOT}/Show"
    rows = [row(f"{show}/Season 1/e1.mkv"),
            row(f"{show}/Season 2/e1.mkv", state="failed"),
            row(f"{ROOT}/Other/m.mkv")]
    tree = status_tree(StubDb(rows), ROOT, "hevc")
    assert tree[f"{show}/Season 2"] == "red"
    assert tree[show] == "red"
    assert tree[ROOT] == "red"
    assert tree[f"{show}/Season 1"] == "green"
    assert tree[f"{ROOT}/Other"] == "green"


def test_root_trailing_slash_and_windows_style_root():
    rows = [row(f"{ROOT}/S/e.mkv")]
    assert status_tree(StubDb(rows), ROOT + "/", "hevc")[ROOT] == "green"
    assert f"{ROOT}/S" in status_tree(StubDb(rows), ROOT + "/", "hevc")


def test_keys_are_posix_strings():
    tree = status_tree(StubDb([row("D:/Media/TV/S1/e.mkv")]), "D:/Media/TV", "hevc")
    assert set(tree) == {"D:/Media/TV", "D:/Media/TV/S1"}
    assert all("\\" not in k for k in tree)


def test_non_video_files_ignored(tmp_path):
    make_video(tmp_path / "Show" / "S1" / "e1.mkv", codec="h264")
    (tmp_path / "Show" / "S1" / "e1.nfo").write_text("x")
    (tmp_path / "Show" / "S1" / "e1.srt").write_text("x")
    (tmp_path / "Show" / "poster.jpg").write_bytes(b"x")
    db = Database(":memory:")
    scan(tmp_path, db)
    tree = status_tree(db, tmp_path, "h264")
    assert tree[(tmp_path / "Show" / "S1").as_posix()] == "green"
    assert tree[(tmp_path / "Show").as_posix()] == "green"
    assert tree[tmp_path.as_posix()] == "green"
    assert set(tree) == {tmp_path.as_posix(), (tmp_path / "Show").as_posix(),
                         (tmp_path / "Show" / "S1").as_posix()}


def test_real_db_roll_up_and_performance():
    rows = []
    for s in range(50):
        for e in range(100):
            rows.append(row(f"{ROOT}/Show {s}/Season {e % 5}/e{e}.mkv",
                            codec="hevc" if e % 2 else "h264"))
    db = Database(":memory:")
    _insert(db, rows)
    t = time.perf_counter()
    tree = status_tree(db, ROOT, "hevc")
    assert time.perf_counter() - t < 2.0
    assert tree[ROOT] == "blue"
    assert len(tree) == 1 + 50 + 250
