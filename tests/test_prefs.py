import sqlite3

from zilcho_forge import prefs
from zilcho_forge.db import Database


def test_switches_default_on_and_are_saved(tmp_path):
    db = Database(tmp_path / "f.db")
    assert prefs.load(db) == prefs.Prefs()
    assert prefs.Prefs().release_group == "ZilchoForge"
    prefs.save(db, prefs.Prefs(gpu_decode=False, quality_score=True))
    assert prefs.load(db) == prefs.Prefs(False, True)
    db.set_meta("preferences", "not json")
    assert prefs.load(db) == prefs.Prefs()


def test_a_0_4_database_gains_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, "
                "codec TEXT NOT NULL, encoder_id TEXT NOT NULL, delete_original INTEGER NOT NULL, "
                "device TEXT, priority INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, "
                "progress REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '', "
                "detail TEXT NOT NULL DEFAULT '', warnings TEXT NOT NULL DEFAULT '[]', "
                "bytes_saved INTEGER NOT NULL DEFAULT 0, original_size INTEGER NOT NULL DEFAULT 0, "
                "new_size INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, started_at REAL, "
                "finished_at REAL, options TEXT NOT NULL DEFAULT '{}', "
                "archived INTEGER NOT NULL DEFAULT 0)")
    old.execute("INSERT INTO jobs (path, codec, encoder_id, delete_original, status, created_at) "
                "VALUES ('/m/a.mkv','hevc','cpu',0,'done',1)")
    old.commit()
    old.close()
    db = Database(path)
    job = db.jobs()[0]
    assert (job.stage, job.quality, job.quality_note) == ("", None, "")
    db.update_job(job.id, stage="checking", quality=95.5, quality_note="Excellent")
    assert db.job(job.id).quality == 95.5


def test_closing_a_waiting_item_records_when(tmp_path):
    db = Database(tmp_path / "f.db")
    item = db.add_review_item("/m/a", "/m/a.mkv", "/r/a", 10, 5)
    assert db.review_item(item).closed_at is None
    db.update_review_item(item, status="deleted")
    assert db.review_item(item).closed_at > 0
    db.update_review_item(item, status="waiting")
    assert db.review_item(item).closed_at is None
