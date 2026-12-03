"""Conversion choices through the whole flow: convert, jobs, and the waiting folder."""
import os
import shutil
import sqlite3
import struct
from pathlib import Path

import pytest

from tests.media import make_multitrack, make_video
from zilcho_forge import convert as cv
from zilcho_forge.config import Settings
from zilcho_forge.convert import convert_file, run_ffmpeg
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions, JobQueue
from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import probe
from zilcho_forge.review import ReviewService, configure_review_dir, review_status

SRT = b"1\n00:00:00,200 --> 00:00:00,800\nhello\n"
PACK = ConvertOptions(pack_subtitles=True)
MOVE = ConvertOptions(pack_subtitles=True, move_subtitles=True)


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("sample") / "h.mkv", "h264", seconds=1)


class Env:
    def __init__(self, tmp_path, sample):
        self.lib = tmp_path / "Library"
        self.lib.mkdir()
        self.temp = tmp_path / "temp"
        self.waiting = tmp_path / "waiting"
        self.sample = sample
        self.settings = Settings(config_dir=tmp_path, temp_dir=self.temp,
                                 library_roots=[self.lib], max_jobs=1, threads=1,
                                 review_dir=self.waiting)
        configure_review_dir(self.settings)
        self.db_path = tmp_path / "forge.db"
        self.db = Database(self.db_path)

    def video(self, name="a.mkv"):
        p = self.lib / name
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.sample, p)
        return p

    def sub(self, name="a.en.srt", data=SRT):
        p = self.lib / name
        p.write_bytes(data)
        return p

    def run(self, src, options=MOVE, from_0_1_delete=False):
        self.db.upsert_file(probe(src))
        q = JobQueue(self.db, self.settings)
        (job_id,) = q.enqueue([src], JobOptions("hevc", "cpu", convert=options))
        if from_0_1_delete:
            self.db.update_job(job_id, delete_original=1)
        assert q.run_once()
        return self.db.job(job_id)

    @property
    def service(self):
        return ReviewService(self.db, self.settings)

    def item(self):
        (item,) = self.db.review_items()
        return item

    def held(self, name):
        return self.waiting / "Library" / name

    def stray(self):
        return [p for f in (self.lib, self.waiting, self.temp) for p in f.rglob("*")
                if ".forge-tmp" in p.name or ".forge-hold" in p.name]


@pytest.fixture
def env(tmp_path, sample):
    return Env(tmp_path, sample)


def _subs(path):
    return [t.language for t in probe(path).tracks if t.kind == "subtitle"]


def _convert(env, src, options, delete=False, **kw):
    return convert_file(src, "hevc", "cpu", env.temp, delete, 2, options=options, **kw)


# ---- convert_file -----------------------------------------------------------

@pytest.mark.parametrize("options", [None, ConvertOptions(),
                                     ConvertOptions(speed="veryfast", quality="smaller",
                                                    move_subtitles=True)])
def test_default_tracks_behave_as_before(env, options, monkeypatch):
    src = make_multitrack(env.lib / "a.mkv")
    car = env.sub()

    def no_plan(*a, **k):
        raise AssertionError("a default job must not build a track plan")

    monkeypatch.setattr(cv, "plan_tracks", no_plan)
    res = _convert(env, src, options)
    assert res.ok, (res.reason, res.detail)
    info = probe(src)
    assert (info.audio_tracks, info.subtitle_tracks) == (2, 1)
    assert car.read_bytes() == SRT


def test_speed_and_quality_reach_the_command(env):
    src = env.video()
    seen = []

    def spy(cmd, *a):
        seen.extend(cmd)
        return run_ffmpeg(cmd, *a)

    res = _convert(env, src, ConvertOptions(speed="veryfast", quality="smallest"),
                   run_encode=spy)
    assert res.ok, (res.reason, res.detail)
    assert seen[seen.index("-crf") + 1] == "26" and seen[seen.index("-preset") + 1] == "veryfast"


def test_explicit_bit_depth_is_verified_in_real_encodes(env):
    src = env.video()
    assert probe(src).bit_depth == 8
    ten = _convert(env, src, ConvertOptions(output_bit_depth=10), delete=True)
    assert ten.ok and probe(src).bit_depth == 10, (ten.reason, ten.detail)
    eight = _convert(env, src, ConvertOptions(output_bit_depth=8), delete=True)
    assert eight.ok and probe(src).bit_depth == 8, (eight.reason, eight.detail)


def test_explicit_eight_bit_refuses_hdr_without_touching_it(env):
    src = make_video(env.lib / "hdr.mkv", hdr=True)
    original = src.read_bytes()
    result = _convert(env, src, ConvertOptions(output_bit_depth=8), delete=True)
    assert not result.ok and "HDR precision" in result.reason
    assert src.read_bytes() == original


def test_dropping_tracks_and_warnings(env):
    src = make_multitrack(env.lib / "a.mkv")
    res = _convert(env, src, ConvertOptions(audio_langs=("eng",), sub_langs=()), delete=True)
    assert res.ok, (res.reason, res.detail)
    info = probe(src)
    assert (info.audio_tracks, info.subtitle_tracks) == (1, 0)


def test_plan_warning_reaches_the_result_even_on_failure(env):
    src = env.video()
    res = _convert(env, src, ConvertOptions(audio_langs=("ger",)))
    assert res.ok and any("audio" in w for w in res.warnings)

    def broken(*a):
        return cv.EncodeOutcome(1, "boom", False)

    res = _convert(env, env.video("b.mkv"), ConvertOptions(audio_langs=("ger",)),
                   run_encode=broken)
    assert not res.ok and any("audio" in w for w in res.warnings)


@pytest.mark.parametrize("data", [
    bytes(range(256)) * 4,                                        # binary rubbish
    b"1\n00:00:00,200 --> 00:00:00,800\ncaf\xe9\n",               # not UTF-8
    b"\x00\x00\x00\x00",
    b"just some words, no timed lines\n",
    b"",
])
@pytest.mark.parametrize("delete", [False, True])
def test_unreadable_subtitle_fails_and_touches_nothing(env, data, delete):
    src = env.video()
    before = src.read_bytes()
    car = env.sub(data=data)
    res = _convert(env, src, MOVE, delete=delete,
                   review_dir=env.waiting, library_roots=[env.lib])
    assert not res.ok and "a.en.srt" in res.reason
    assert src.read_bytes() == before and car.read_bytes() == data
    assert sorted(p.name for p in env.lib.iterdir()) == ["a.en.srt", "a.mkv"]
    assert not env.stray()


def test_utf16_subtitle_with_a_byte_order_mark_is_fine(env):
    src = env.video()
    env.sub(data=SRT.decode().encode("utf-16"))
    res = _convert(env, src, PACK)
    assert res.ok, (res.reason, res.detail)
    assert _subs(src) == ["eng"]


@pytest.mark.parametrize("change", ["edit", "remove"])
def test_subtitle_changed_while_converting_fails(env, change):
    src = env.video()
    before = src.read_bytes()
    car = env.sub()

    def meddle(cmd, *a):
        outcome = run_ffmpeg(cmd, *a)
        if change == "edit":
            car.write_bytes(SRT + b"\n2\n00:00:00,900 --> 00:00:01,000\nmore\n")
        else:
            car.unlink()
        return outcome

    res = _convert(env, src, PACK, delete=True, run_encode=meddle)
    assert not res.ok and "subtitle" in res.reason.lower()
    assert src.read_bytes() == before and not env.stray()


def test_unknown_length_refuses_to_pack(env, monkeypatch):
    src = env.video()
    env.sub()
    real = cv.probe
    from dataclasses import replace
    monkeypatch.setattr(cv, "probe", lambda p: replace(real(p), duration_s=0.0))
    before = src.read_bytes()
    res = _convert(env, src, PACK, delete=True)
    assert not res.ok and "length" in res.reason
    assert src.read_bytes() == before


# ---- waiting folder -----------------------------------------------------------

def test_move_then_restore(env):
    src = env.video()
    video_before = src.read_bytes()
    car = env.sub()
    job = env.run(src)
    assert job.status == "done", (job.reason, job.detail)
    assert not car.exists() and env.held("a.en.srt").read_bytes() == SRT
    assert _subs(src) == ["eng"]
    item = env.item()
    assert item.sidecars == [{"source": str(car), "held": str(env.held("a.en.srt")),
                              "size": len(SRT)}]
    listing = env.service.list_items()
    assert listing["untracked_files"] == 0

    res = env.service.restore(item.id)
    assert res.ok, res.reason
    assert car.read_bytes() == SRT and src.read_bytes() == video_before
    assert not env.held("a.en.srt").exists()
    assert env.item().status == "restored" and env.item().sidecars == []
    assert not env.stray()


def test_move_then_delete(env):
    src = env.video("Show/a.mkv")
    car = env.sub("Show/a.en.srt")
    assert env.run(src).status == "done"
    res = env.service.delete(env.item().id)
    assert res.ok, res.reason
    assert not env.held("Show/a.en.srt").exists() and not env.held("Show/a.mkv").exists()
    assert not (env.waiting / "Library").exists()  # emptied folders are removed
    assert not car.exists() and src.exists()


def test_move_never_overwrites_in_the_waiting_folder(env):
    src = env.video()
    env.sub()
    assert review_status(env.settings, env.db)[0] == "ready"  # set up while still empty
    taken = env.held("a.en.srt")
    taken.parent.mkdir(parents=True)
    taken.write_bytes(b"someone else's file")
    assert env.run(src).status == "done"
    assert taken.read_bytes() == b"someone else's file"
    assert env.item().sidecars[0]["held"] == str(env.held("a.en (2).srt"))
    assert env.service.delete(env.item().id).ok
    assert taken.read_bytes() == b"someone else's file"


def test_pack_without_move_leaves_the_file(env):
    car = env.sub()
    assert env.run(env.video(), PACK).status == "done"
    assert car.read_bytes() == SRT and env.item().sidecars == []


def test_unticked_language_is_neither_packed_nor_moved(env):
    src = env.video()
    car, other = env.sub(), env.sub("a.fr.srt")
    neighbour = env.sub("a 2.srt")
    options = ConvertOptions(pack_subtitles=True, move_subtitles=True, sub_langs=("eng",))
    assert env.run(src, options).status == "done"
    assert not car.exists() and other.exists() and neighbour.exists()
    assert _subs(src) == ["eng"]


def test_a_delete_job_from_0_1_holds_the_video_and_subtitles(env):
    car = env.sub()
    src = env.video()
    job = env.run(src, from_0_1_delete=True)
    assert job.status == "done", (job.reason, job.detail)
    assert not car.exists() and env.held("a.en.srt").read_bytes() == SRT
    assert env.held("a.mkv").exists()


def test_delete_original_never_moves_or_deletes_subtitles(env):
    car = env.sub()
    src = env.video()
    res = _convert(env, src, MOVE, delete=True)
    assert res.ok, (res.reason, res.detail)
    assert car.read_bytes() == SRT and _subs(src) == ["eng"]
    assert any("subtitle" in w.lower() for w in res.warnings)
    assert [p for p in env.waiting.rglob("*.srt")] == []


def test_keep_mode_without_a_waiting_folder_leaves_subtitles(env):
    env.settings.review_dir = None
    car = env.sub()
    job = env.run(env.video())
    assert job.status == "done", (job.reason, job.detail)
    assert car.read_bytes() == SRT
    assert any("subtitle" in w.lower() for w in job.warnings)


def test_nothing_moves_when_the_video_could_not_be_held(env, monkeypatch):
    car = env.sub()
    real = cv.move_to_review

    def boom(src, *a, **k):
        if str(src).endswith(".forge-hold"):
            raise OSError("disk full")
        return real(src, *a, **k)

    monkeypatch.setattr(cv, "move_to_review", boom)
    job = env.run(env.video())
    assert job.status == "done"
    assert car.read_bytes() == SRT


def test_failed_subtitle_move_warns_and_keeps_the_job(env, monkeypatch):
    car, second = env.sub(), env.sub("a.fr.srt")
    real = cv.move_to_review

    def boom(src, *a, **k):
        if Path(src) == car:
            raise OSError("disk full")
        return real(src, *a, **k)

    monkeypatch.setattr(cv, "move_to_review", boom)
    job = env.run(env.video())
    assert job.status == "done", (job.reason, job.detail)
    assert car.read_bytes() == SRT and not second.exists()
    assert any("a.en.srt" in w for w in job.warnings)
    assert [s["source"] for s in env.item().sidecars] == [str(second)]


def test_subtitle_that_cannot_be_recorded_stays_put(env, monkeypatch):
    car = env.sub()
    real = env.db.update_review_item

    def fail(item_id, **fields):
        if "sidecars" in fields:
            raise sqlite3.OperationalError("database is locked")
        return real(item_id, **fields)

    monkeypatch.setattr(env.db, "update_review_item", fail)
    job = env.run(env.video())
    assert job.status == "done"
    assert car.read_bytes() == SRT and not env.held("a.en.srt").exists()
    assert any("a.en.srt" in w for w in job.warnings)


def test_subtitle_is_recorded_before_it_leaves_the_library(env, monkeypatch):
    car = env.sub()
    seen = []
    real = env.db.update_review_item

    def spy(item_id, **fields):
        if "sidecars" in fields:
            seen.append(car.exists())
        return real(item_id, **fields)

    monkeypatch.setattr(env.db, "update_review_item", spy)
    env.run(env.video())
    assert seen == [True]


def test_subtitle_shared_with_another_video_is_not_moved(env):
    car = env.sub()
    (env.lib / "a.avi").write_bytes(b"another cut of the same film")
    job = env.run(env.video())
    assert job.status == "done"
    assert car.read_bytes() == SRT and any("a.en.srt" in w for w in job.warnings)


def test_subtitle_with_lines_after_the_end_is_not_moved(env):
    data = SRT + b"\n2\n00:05:00,000 --> 00:05:01,000\nlate\n"
    car = env.sub(data=data)
    job = env.run(env.video())
    assert job.status == "done", (job.reason, job.detail)
    assert car.read_bytes() == data and any("a.en.srt" in w for w in job.warnings)


@pytest.mark.parametrize("tamper", ["outside", "changed", "folder"])
def test_delete_only_removes_safe_recorded_subtitles(env, tmp_path, tamper):
    env.sub()
    env.run(env.video())
    item = env.item()
    held = env.held("a.en.srt")
    victim = held
    if tamper == "outside":
        victim = tmp_path / "precious.srt"
        victim.write_bytes(SRT)
        env.db.update_review_item(item.id, sidecars=[
            {"source": item.sidecars[0]["source"], "held": str(victim), "size": len(SRT)}])
    elif tamper == "changed":
        held.write_bytes(b"something else entirely now")
    else:
        held.unlink()
        held.mkdir()
    res = env.service.delete(item.id)
    assert res.ok and ("a.en.srt" in res.reason or "precious.srt" in res.reason)
    assert victim.exists()
    after = env.item()
    assert after.status == "deleted" and after.note and len(after.sidecars) == 1


def test_delete_never_follows_a_link(env, tmp_path):
    env.sub()
    env.run(env.video())
    held = env.held("a.en.srt")
    target = tmp_path / "target.srt"
    target.write_bytes(SRT)
    held.unlink()
    try:
        os.symlink(target, held)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    env.service.delete(env.item().id)
    assert target.read_bytes() == SRT and os.path.islink(held)


def test_failed_video_delete_keeps_the_subtitles(env):
    env.sub()
    src = env.video()
    env.run(src)
    src.unlink()  # the new video is gone, so delete is refused
    assert not env.service.delete(env.item().id).ok
    assert env.held("a.en.srt").read_bytes() == SRT


def test_delete_spares_a_file_a_newer_item_records(env):
    env.sub()
    env.run(env.video())
    first = env.item()
    newer = env.db.add_review_item("x", "y", env.held("zzz.mkv"), 1, 1)
    env.db.update_review_item(newer, sidecars=first.sidecars)
    assert env.service.delete(first.id).ok
    assert env.held("a.en.srt").read_bytes() == SRT


def test_restore_never_overwrites_a_subtitle(env):
    car = env.sub()
    video = env.video()
    env.run(video)
    car.write_bytes(b"a newer subtitle")
    item = env.item()
    res = env.service.restore(item.id)
    assert res.ok and "a.en.srt" in res.reason
    assert car.read_bytes() == b"a newer subtitle"
    assert env.held("a.en.srt").read_bytes() == SRT
    after = env.item()
    assert after.status == "restored" and "a.en.srt" in after.note
    assert after.sidecars == item.sidecars


def test_refused_restore_leaves_subtitles_held(env):
    car = env.sub()
    video = env.video()
    env.run(video)
    video.write_bytes(b"upgraded by something else")
    assert not env.service.restore(env.item().id).ok
    assert not car.exists() and env.held("a.en.srt").read_bytes() == SRT


def test_restore_ignores_a_destination_outside_the_library(env, tmp_path):
    env.sub()
    env.run(env.video())
    item = env.item()
    outside = tmp_path / "elsewhere.srt"
    env.db.update_review_item(item.id, sidecars=[
        {**item.sidecars[0], "source": str(outside)}])
    res = env.service.restore(item.id)
    assert res.ok and "elsewhere.srt" in res.reason
    assert not outside.exists() and env.held("a.en.srt").exists()


# ---- jobs and database ----------------------------------------------------------

def test_job_options_are_saved_and_survive_retry(env):
    src = env.video()
    env.db.upsert_file(probe(src))
    got = []

    def convert(path, *a, options=None, **kw):
        got.append(options)
        return cv.ConvertResult(False, "no")

    q = JobQueue(env.db, env.settings, convert=convert)
    options = ConvertOptions(quality="best", audio_langs=("eng",), boost="low")
    (job_id,) = q.enqueue([src], JobOptions("hevc", "cpu", convert=options))
    assert env.db.job(job_id).options == options
    q.run_once()
    assert q.retry_failed() == 1
    q.run_once()
    assert got == [options, options]
    assert Database(env.db_path).job(job_id).options == options


def test_old_database_upgrades_and_old_jobs_run_with_defaults(env):
    src = env.video()
    path = env.db_path.with_name("old.db")
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL,
          codec TEXT NOT NULL, encoder_id TEXT NOT NULL, delete_original INTEGER NOT NULL,
          device TEXT, priority INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
          progress REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
          detail TEXT NOT NULL DEFAULT '', warnings TEXT NOT NULL DEFAULT '[]',
          bytes_saved INTEGER NOT NULL DEFAULT 0, original_size INTEGER NOT NULL DEFAULT 0,
          new_size INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, started_at REAL,
          finished_at REAL);
        CREATE TABLE review_items (id INTEGER PRIMARY KEY AUTOINCREMENT,
          source_path TEXT NOT NULL, final_path TEXT NOT NULL, held_path TEXT NOT NULL,
          original_size INTEGER NOT NULL DEFAULT 0, new_size INTEGER NOT NULL DEFAULT 0,
          created_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
          note TEXT NOT NULL DEFAULT '', job_id INTEGER, linked INTEGER NOT NULL DEFAULT 0,
          marker_id TEXT NOT NULL DEFAULT '');
        INSERT INTO review_items (source_path, final_path, held_path, created_at, status)
          VALUES ('a', 'b', 'c', 0, 'deleted');
    """)
    conn.execute("INSERT INTO jobs (path, codec, encoder_id, delete_original, status, created_at)"
                 " VALUES (?, 'hevc', 'cpu', 0, 'queued', 0)", (src.as_posix(),))
    conn.commit()
    conn.close()
    env.db = Database(path)
    env.db.upsert_file(probe(src))
    assert env.db.jobs()[0].options == ConvertOptions()
    assert env.db.review_items()[0].sidecars == []
    car = env.sub()
    assert JobQueue(env.db, env.settings).run_once()
    assert env.db.jobs()[0].status == "done", env.db.jobs()[0].reason
    assert car.exists() and _subs(src) == []


# ---- Forge's own earlier work ------------------------------------------------

def test_a_second_run_adds_no_second_adjusted_track_or_subtitle(env):
    src = env.video()
    car = env.sub()
    options = ConvertOptions(pack_subtitles=True, move_subtitles=True, level_audio=True,
                             boost="low")
    first = _convert(env, src, options, delete=True)
    assert first.ok, (first.reason, first.detail)
    assert not any("already" in w for w in first.warnings)
    second = _convert(env, src, options, delete=True)
    assert second.ok, (second.reason, second.detail)
    info = probe(src)
    assert (info.audio_tracks, info.subtitle_tracks) == (2, 1)
    assert any("Replaced the previous Forge audio track" in w for w in second.warnings)
    assert any("a.en.srt" in w and "already" in w for w in second.warnings)
    assert car.read_bytes() == SRT


def test_a_requeued_job_leaves_an_already_packed_file_where_it_is(env):
    src = env.video()
    car = env.sub()
    assert env.run(src, PACK).status == "done"
    assert env.run(src, MOVE).status == "done"
    assert _subs(src) == ["eng"] and car.read_bytes() == SRT
    assert all(not i.sidecars for i in env.db.review_items())


def test_a_changed_subtitle_is_packed_again(env):
    src = env.video()
    car = env.sub()
    assert _convert(env, src, PACK, delete=True).ok
    car.write_bytes(SRT.replace(b"hello", b"corrected"))
    assert _convert(env, src, PACK, delete=True).ok
    assert _subs(src) == ["eng", "eng"]


def test_subtitle_with_a_line_that_did_not_arrive_is_not_moved(env):
    data = SRT + b"\n2\n00:00:00,900 --> nonsense\nlost\n"
    car = env.sub(data=data)
    job = env.run(env.video())
    assert job.status == "done", (job.reason, job.detail)
    assert car.read_bytes() == data and env.item().sidecars == []
    assert any("a.en.srt" in w and "lines" in w for w in job.warnings)


def test_a_complete_subtitle_with_several_lines_moves(env):
    data = (SRT + b"\n2\n00:00:00,850 --> 00:00:00,900\ntwo\n"
            b"\n3\n00:00:00,950 --> 00:01:00,000\nthree\n")
    car = env.sub(data=data)
    ass = env.sub("a.fr.ass", b"[Script Info]\nScriptType: v4.00+\n\n[Events]\nFormat: Layer, "
                  b"Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                  b"Dialogue: 0,0:00:00.20,0:00:00.90,Default,,0,0,0,,un\n"
                  b"Dialogue: 0,0:00:00.30,0:00:00.90,Default,,0,0,0,,deux\n")
    job = env.run(env.video())
    assert job.status == "done", (job.reason, job.detail)
    assert not car.exists() and not ass.exists()


def test_subtitle_stays_when_its_lines_cannot_be_counted(env, monkeypatch):
    car = env.sub()
    monkeypatch.setattr(cv, "_subtitle_packets", lambda path: [])
    job = env.run(env.video())
    assert job.status == "done"
    assert car.read_bytes() == SRT


def test_wrong_length_header_never_costs_any_of_the_original(env):
    src = make_video(env.lib / "a.mkv", seconds=10)
    data = bytearray(src.read_bytes())
    at = data.index(b"\x44\x89\x88")
    data[at + 3:at + 11] = struct.pack(">d", 5000.0)
    src.write_bytes(bytes(data))
    env.sub()
    res = _convert(env, src, PACK, delete=True)
    # the length check cannot trust such a file, so it is refused and left exactly as it was
    assert not res.ok and src.read_bytes() == bytes(data)
