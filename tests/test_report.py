from zilcho_forge import report
from zilcho_forge.db import Database


def test_groups_follow_show_and_movie_folders(tmp_path):
    roots = [tmp_path]
    assert report.group_name(str(tmp_path / "tv/Show/Season 01/e.mkv"), roots) == "Show"
    assert report.group_name(str(tmp_path / "movies/Heat (1995)/h.mkv"), roots) == "Heat (1995)"
    assert report.group_name(str(tmp_path / "Loose.mkv"), roots) == "Loose"


def test_freed_and_waiting_are_kept_apart(tmp_path):
    db = Database(tmp_path / "f.db")
    show = tmp_path / "Show" / "Season 1"
    items = [db.add_review_item(show / f"{n}.mkv", show / f"{n}.mkv", f"/r/{n}", 100, 40)
             for n in range(4)]
    db.update_review_item(items[0], status="deleted")
    db.update_review_item(items[1], status="restored")
    db.update_review_item(items[3], status="deleted", linked=1)
    out = report.savings(db, [tmp_path])
    assert (out["freed"], out["waiting"]) == (60, 100)
    assert out["groups"] == [{"name": "Show", "files": 2, "freed": 60, "waiting": 100}]
    assert out["months"] and out["months"][0]["freed"] == 60
