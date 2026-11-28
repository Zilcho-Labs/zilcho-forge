"""ReviewService: delete / restore of originals waiting in the waiting folder."""
import os
import shutil
from pathlib import Path

import pytest

from tests.media import make_video
from zilcho_forge import review as review_mod
from zilcho_forge.config import Settings, load_settings
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobQueue
from zilcho_forge.probe import probe
from zilcho_forge.review import NEW_NOT_THERE, ReviewService, configure_review_dir


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    d = tmp_path_factory.mktemp("samples")
    return make_video(d / "old.mp4", "h264", seconds=1), make_video(d / "new.mkv", "hevc", seconds=1)


class Env:
    def __init__(self, tmp_path, samples):
        self.old, self.new = samples
        self.lib = (tmp_path / "Library").resolve()
        self.lib.mkdir()
        self.review = (tmp_path / "waiting").resolve()
        self.settings = Settings(config_dir=tmp_path, temp_dir=tmp_path / "temp",
                                 library_roots=[self.lib], review_dir=self.review)
        configure_review_dir(self.settings)
        assert self.settings.review_ready
        self.db = Database(tmp_path / "forge.db")
        review_mod.review_status(self.settings, self.db)  # as create_app does: makes the marker
        self.svc = ReviewService(self.db, self.settings)

    def item(self, rel="Movies/a.mkv", final_rel=None):
        """An original waiting in the folder and its converted file in the library."""
        src = self.lib / rel
        final = self.lib / (final_rel or rel)
        held = self.review / "Library" / rel
        held.parent.mkdir(parents=True, exist_ok=True)
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.old, held)
        shutil.copy(self.new, final)
        self.db.upsert_file(probe(final))
        return self.db.add_review_item(src, final, held, held.stat().st_size,
                                       final.stat().st_size)


@pytest.fixture
def env(tmp_path, samples):
    return Env(tmp_path, samples)


def _stray(*folders):
    return [p for f in folders for p in Path(f).rglob("*")
            if any(m in p.name for m in (".forge-tmp", ".forge-old", ".forge-new", ".original"))]


# ---- delete ------------------------------------------------------------------------

def test_delete_removes_only_the_held_file_and_prunes_empty_folders(env):
    i = env.item("Movies/Action/a.mkv")
    j = env.item("Movies/Action/b.mkv")
    held_a = Path(env.db.review_item(i).held_path)
    held_b = Path(env.db.review_item(j).held_path)
    res = env.svc.delete(i)
    assert res.ok and not held_a.exists()
    assert held_b.exists()                       # same folder, still used
    assert held_a.parent.exists()
    assert (env.lib / "Movies" / "Action" / "a.mkv").exists()   # the new video is untouched
    assert env.db.review_item(i).status == "deleted"
    assert env.svc.delete(j).ok
    assert not (env.review / "Library").exists()   # emptied subfolders removed ...
    assert env.review.is_dir()                     # ... but never the waiting folder itself
    assert env.lib.is_dir()


def test_delete_never_prunes_non_empty_sibling_folders(env):
    i = env.item("Movies/Action/a.mkv")
    other = env.item("Movies/Comedy/c.mkv")
    assert env.svc.delete(i).ok
    assert not (env.review / "Library" / "Movies" / "Action").exists()
    assert (env.review / "Library" / "Movies" / "Comedy" / "c.mkv").exists()
    assert env.db.review_item(other).status == "waiting"


def test_delete_blocked_when_new_video_missing_then_force_works(env):
    i = env.item()
    (env.lib / "Movies" / "a.mkv").unlink()
    res = env.svc.delete(i)
    assert not res.ok and res.reason == NEW_NOT_THERE
    assert Path(env.db.review_item(i).held_path).exists()
    assert env.db.review_item(i).status == "waiting"
    assert env.svc.delete(i, force=True).ok
    assert not Path(env.db.review_item(i).held_path).exists()


def test_delete_blocked_when_new_video_changed_or_broken(env):
    i = env.item()
    (env.lib / "Movies" / "a.mkv").write_bytes(b"not a video")
    res = env.svc.delete(i)
    assert not res.ok and res.reason == NEW_NOT_THERE
    shutil.copy(env.old, env.lib / "Movies" / "a.mkv")     # a real video, but another size
    assert not env.svc.delete(i).ok
    assert Path(env.db.review_item(i).held_path).exists()


def test_delete_refuses_symlinked_held_file(env, tmp_path):
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    victim = tmp_path / "precious.mkv"
    victim.write_bytes(b"precious")
    held.unlink()
    try:
        os.symlink(victim, held)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    res = env.svc.delete(i, force=True)
    assert not res.ok
    assert victim.read_bytes() == b"precious" and os.path.islink(held)


def test_delete_refuses_held_path_outside_waiting_folder(env, tmp_path):
    i = env.item()
    outside = tmp_path / "outside.mkv"
    outside.write_bytes(b"keep me")
    env.db.update_review_item(i, held_path=str(outside))
    assert not env.svc.delete(i, force=True).ok
    assert outside.read_bytes() == b"keep me"
    # a path that climbs out with ".." is just as refused
    sneaky = env.review / ".." / "outside.mkv"
    env.db.update_review_item(i, held_path=str(sneaky))
    assert not env.svc.delete(i, force=True).ok
    assert outside.read_bytes() == b"keep me"
    # and so is the library file itself
    env.db.update_review_item(i, held_path=str(env.lib / "Movies" / "a.mkv"))
    assert not env.svc.delete(i, force=True).ok
    assert (env.lib / "Movies" / "a.mkv").exists()


def test_delete_refuses_the_waiting_folder_itself_and_folders(env):
    i = env.item()
    env.db.update_review_item(i, held_path=str(env.review))
    assert not env.svc.delete(i, force=True).ok
    assert env.review.is_dir()
    env.db.update_review_item(i, held_path=str(env.review / "Library"))
    assert not env.svc.delete(i, force=True).ok
    assert (env.review / "Library").is_dir()


def test_delete_status_and_unknown_id(env):
    i = env.item()
    assert env.svc.delete(i).ok
    again = env.svc.delete(i)
    assert not again.ok and again.code == "status"
    assert env.svc.delete(9999).code == "not_found"
    assert env.svc.restore(i).code == "status"


def test_delete_missing_held_marks_item_missing(env):
    i = env.item()
    Path(env.db.review_item(i).held_path).unlink()
    res = env.svc.delete(i)
    assert not res.ok
    assert env.db.review_item(i).status == "missing"


def test_delete_many_results_are_independent(env):
    a, b, c = env.item("a.mkv"), env.item("b.mkv"), env.item("c.mkv")
    (env.lib / "b.mkv").unlink()            # b's new video is gone: blocked
    results = env.svc.delete_many([a, b, 9999, c])
    assert [r.ok for r in results] == [True, False, False, True]
    assert env.db.review_item(a).status == "deleted"
    assert env.db.review_item(b).status == "waiting"
    assert env.db.review_item(c).status == "deleted"
    assert [r.ok for r in env.svc.delete_many([b], force=True)] == [True]


def test_list_items_flags_totals_and_prunes_missing(env):
    a, b = env.item("a.mkv"), env.item("b.mkv")
    (env.lib / "b.mkv").unlink()
    data = env.svc.list_items()
    by_id = {i["id"]: i for i in data["items"]}
    assert by_id[a]["held_present"] and by_id[a]["new_present"]
    assert by_id[a]["name"] == "a.mkv"
    assert by_id[b]["held_present"] and not by_id[b]["new_present"]
    assert data["count"] == 2
    assert data["bytes_waiting"] == env.db.review_item(a).original_size * 2
    Path(env.db.review_item(a).held_path).unlink()
    data = env.svc.list_items()
    assert {i["id"]: i["status"] for i in data["items"]} == {a: "missing", b: "waiting"}
    assert data["count"] == 1 and env.db.review_item(a).status == "missing"


# ---- restore -----------------------------------------------------------------------

def test_restore_same_name_puts_original_back_identical(env):
    i = env.item("Movies/a.mkv")
    old_bytes = env.old.read_bytes()
    held = Path(env.db.review_item(i).held_path)
    res = env.svc.restore(i)
    assert res.ok, res.reason
    target = env.lib / "Movies" / "a.mkv"
    assert target.read_bytes() == old_bytes
    assert not held.exists() and not (env.review / "Library").exists()
    assert not _stray(env.lib, env.review)
    assert env.db.review_item(i).status == "restored"
    row = env.db.get(target)
    assert row.video_codec == "h264" and row.state == "pending"


def test_restore_different_name_removes_converted_afterwards(env):
    i = env.item("Movies/a.mp4", final_rel="Movies/a.mkv")
    res = env.svc.restore(i)
    assert res.ok, res.reason
    assert (env.lib / "Movies" / "a.mp4").read_bytes() == env.old.read_bytes()
    assert not (env.lib / "Movies" / "a.mkv").exists()
    assert env.db.get(env.lib / "Movies" / "a.mkv") is None
    assert env.db.get(env.lib / "Movies" / "a.mp4").video_codec == "h264"
    assert not _stray(env.lib, env.review)
    assert env.db.review_item(i).status == "restored"


def test_restore_refuses_when_original_name_is_taken(env):
    i = env.item("a.mp4", final_rel="a.mkv")
    (env.lib / "a.mp4").write_bytes(b"another file")
    res = env.svc.restore(i)
    assert not res.ok
    assert (env.lib / "a.mp4").read_bytes() == b"another file"
    assert (env.lib / "a.mkv").exists() and Path(env.db.review_item(i).held_path).exists()
    assert env.db.review_item(i).status == "waiting"


def test_restore_same_name_failure_leaves_converted_intact(env, monkeypatch):
    i = env.item()
    converted = (env.lib / "Movies" / "a.mkv").read_bytes()
    monkeypatch.setattr(ReviewService, "_check_back", lambda self, source, size: False)
    res = env.svc.restore(i)
    assert not res.ok
    assert (env.lib / "Movies" / "a.mkv").read_bytes() == converted
    assert Path(env.db.review_item(i).held_path).read_bytes() == env.old.read_bytes()
    assert not _stray(env.lib, env.review)
    assert env.db.review_item(i).status == "waiting"


def test_restore_same_name_publish_failure_puts_converted_back(env, monkeypatch):
    i = env.item()
    converted = (env.lib / "Movies" / "a.mkv").read_bytes()

    def boom(staged, final):
        raise OSError("link failed")

    monkeypatch.setattr(review_mod, "publish_exclusive", boom)
    assert not env.svc.restore(i).ok
    assert (env.lib / "Movies" / "a.mkv").read_bytes() == converted
    assert not _stray(env.lib, env.review)
    assert Path(env.db.review_item(i).held_path).exists()


def test_restore_different_name_failure_keeps_converted(env, monkeypatch):
    i = env.item("a.mp4", final_rel="a.mkv")
    converted = (env.lib / "a.mkv").read_bytes()
    monkeypatch.setattr(ReviewService, "_check_back", lambda self, source, size: False)
    assert not env.svc.restore(i).ok
    assert (env.lib / "a.mkv").read_bytes() == converted
    assert not (env.lib / "a.mp4").exists()
    assert not _stray(env.lib, env.review)
    assert Path(env.db.review_item(i).held_path).exists()


def test_restore_copy_failure_changes_nothing(env, monkeypatch):
    i = env.item()
    converted = (env.lib / "Movies" / "a.mkv").read_bytes()

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(review_mod, "copy_verified", boom)
    assert not env.svc.restore(i).ok
    assert (env.lib / "Movies" / "a.mkv").read_bytes() == converted
    assert not _stray(env.lib, env.review)


def test_restore_refuses_targets_outside_library(env, tmp_path):
    i = env.item()
    env.db.update_review_item(i, final_path=str(tmp_path / "elsewhere" / "a.mkv"))
    row = env.db.review_item(i)
    assert not env.svc.restore(i).ok
    assert not (tmp_path / "elsewhere").exists()
    assert Path(row.held_path).exists()


def test_restore_when_converted_already_gone(env):
    i = env.item()
    (env.lib / "Movies" / "a.mkv").unlink()
    assert env.svc.restore(i).ok
    assert (env.lib / "Movies" / "a.mkv").read_bytes() == env.old.read_bytes()


# ---- config --------------------------------------------------------------------------

def test_load_settings_reads_review_dir():
    assert load_settings({"REVIEW_DIR": "/review"}).review_dir == Path("/review")
    assert load_settings({}).review_dir is None
    assert load_settings({"REVIEW_DIR": "  "}).review_dir is None


def test_review_dir_equal_to_or_containing_a_root_is_rejected(tmp_path):
    lib = tmp_path / "media" / "Movies"
    lib.mkdir(parents=True)
    for bad in (lib, tmp_path / "media", tmp_path):
        s = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t", library_roots=[lib],
                     review_dir=bad)
        with pytest.raises(ValueError, match="The waiting folder cannot be your media folder."):
            configure_review_dir(s)


def test_review_dir_inside_a_root_is_allowed(tmp_path):
    lib = tmp_path / "Movies"
    lib.mkdir()
    s = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t", library_roots=[lib],
                 review_dir=lib / "_waiting")
    configure_review_dir(s)
    assert s.review_ready and (lib / "_waiting").is_dir() and s.review_warning == ""
    assert not list((lib / "_waiting").iterdir())  # the write test cleaned up after itself


def test_unwritable_review_dir_falls_back_with_warning(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a folder")
    s = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t", library_roots=[tmp_path / "lib"],
                 review_dir=blocker / "review")
    configure_review_dir(s)                    # must not raise
    assert not s.review_ready and "cannot be written to" in s.review_warning
    assert s.review_dir is not None


def test_unset_review_dir_is_not_ready(tmp_path):
    s = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t")
    configure_review_dir(s)
    assert not s.review_ready and s.review_warning == ""


def test_queue_ignores_unready_review_dir(tmp_path):
    s = Settings(config_dir=tmp_path, temp_dir=tmp_path / "t", review_dir=tmp_path / "w")
    q = JobQueue(Database(tmp_path / "x.db"), s)
    assert q._review_dir() is None
    (tmp_path / "w").mkdir()
    s.review_ready = True
    assert q._review_dir() == tmp_path / "w"


def test_delete_refuses_link_even_if_os_cannot_make_symlinks(env, monkeypatch):
    i = env.item()
    held = Path(env.db.review_item(i).held_path)
    monkeypatch.setattr(review_mod.os.path, "islink", lambda p: Path(p) == held)
    assert not env.svc.delete(i, force=True).ok
    monkeypatch.undo()
    assert held.exists()
