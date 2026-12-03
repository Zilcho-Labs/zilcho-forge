import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from tests.media import make_video
from zilcho_forge.config import Settings
from zilcho_forge.convert import ConvertResult
from zilcho_forge.db import Database
from zilcho_forge.jobqueue import JobOptions, JobQueue
from zilcho_forge.probe import ProbeError, probe
from zilcho_forge.status import folder_status

OPTS = JobOptions(codec="hevc", encoder_id="cpu")


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    d = tmp_path_factory.mktemp("samples")
    return make_video(d / "h.mp4", "h264", seconds=1), make_video(d / "x.mkv", "hevc", seconds=1)


class Env:
    def __init__(self, tmp_path, samples, max_jobs=1):
        self.lib = tmp_path / "lib"
        self.lib.mkdir()
        self.temp = tmp_path / "temp"
        self.temp.mkdir()
        self.h264, self.hevc = samples
        self.settings = Settings(config_dir=tmp_path, temp_dir=self.temp,
                                 library_roots=[self.lib], max_jobs=max_jobs, threads=1)
        self.db = Database(tmp_path / "forge.db")
        self.calls = []

    def add(self, name):
        p = self.lib / name
        shutil.copy(self.h264, p)
        self.db.upsert_file(probe(p))
        return p

    def queue(self, convert):
        return JobQueue(self.db, self.settings, convert=convert)

    def ok_convert(self, src, codec, encoder_id, temp_dir, delete_original, threads,
                   device=None, on_progress=None, should_cancel=None, full_check=False, **_):
        self.calls.append(Path(src).name)
        final = Path(src).with_suffix(".mkv")
        shutil.copy(self.hevc, final)
        if Path(src) != final:
            Path(src).unlink()
        return ConvertResult(True, "Converted.", final, bytes_saved=1000, warnings=["w"])


@pytest.fixture
def env(tmp_path, samples):
    return Env(tmp_path, samples)


def test_runs_in_priority_order(env):
    a, b, c = env.add("a.mp4"), env.add("b.mp4"), env.add("c.mp4")
    q = env.queue(env.ok_convert)
    q.enqueue([a], OPTS)
    q.enqueue([b], OPTS, priority=5)
    q.enqueue([c], OPTS)
    assert [q.run_once() for _ in range(4)] == [True, True, True, False]
    assert env.calls == ["b.mp4", "a.mp4", "c.mp4"]


def test_pause_stops_new_jobs(env):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    q.enqueue([a], OPTS)
    q.pause()
    assert q.paused
    assert q.run_once() is False
    assert env.calls == []
    q = env.queue(env.ok_convert)
    assert q.paused and not q.run_once()
    q.resume()
    q = env.queue(env.ok_convert)
    assert not q.paused
    assert q.run_once() is True


def test_failed_job_marked_and_retry_requeues(env):
    a = env.add("a.mp4")
    q = env.queue(lambda *args, **kw: ConvertResult(False, "Not enough space."))
    (jid,) = q.enqueue([a], OPTS)
    assert env.db.get(a).state == "queued"
    q.run_once()
    assert env.db.job(jid).status == "failed"
    assert env.db.job(jid).reason == "Not enough space."
    row = env.db.get(a)
    assert (row.state, row.fail_reason) == ("failed", "Not enough space.")
    assert q.retry_failed() == 1
    assert env.db.job(jid).status == "queued"
    assert env.db.get(a).state == "queued"
    assert q.retry_failed() == 0


def test_startup_cleanup_removes_stale_temp(env):
    a = env.add("a.mp4")
    (env.temp / "x.abcd1234.forge-tmp.mkv").write_bytes(b"junk")
    (env.lib / "y.mkv.abcd1234.forge-tmp").write_bytes(b"junk")
    q = env.queue(env.ok_convert)
    (jid,) = q.enqueue([a], OPTS)
    env.db.update_job(jid, status="running")
    assert q.cleanup_temp() == 2
    assert not list(env.temp.iterdir())
    assert [p.name for p in env.lib.iterdir()] == ["a.mp4"]
    assert env.db.job(jid).status == "queued"
    assert env.db.get(a).state == "queued"


def test_start_resets_running_jobs(env):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    (jid,) = q.enqueue([a], OPTS)
    env.db.update_job(jid, status="running")
    env.db.set_state(a, "pending")
    q.pause()
    q.start()
    q.stop(5)
    assert env.db.job(jid).status == "queued"
    assert env.db.get(a).state == "queued"


def test_success_reprobes_and_marks_done(env):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    (jid,) = q.enqueue([a], OPTS)
    q.run_once()
    final = env.lib / "a.mkv"
    row = env.db.get(final)
    assert row.state == "done" and row.video_codec == "hevc"
    assert env.db.get(a) is None  # old row removed, original gone
    j = env.db.job(jid)
    assert j.status == "done" and j.bytes_saved == 1000 and j.warnings == ["w"]
    assert j.new_size == final.stat().st_size and j.progress == 1.0


def test_success_same_name_marks_done(env):
    p = env.lib / "a.mkv"
    shutil.copy(env.hevc, p)
    env.db.upsert_file(probe(p))
    q = env.queue(env.ok_convert)
    q.enqueue([p], OPTS)
    q.run_once()
    assert env.db.get(p).state == "done"


def test_same_final_name_never_runs_concurrently(tmp_path, samples):
    env = Env(tmp_path, samples, max_jobs=2)
    a, b = env.add("Movie.mp4"), env.add("MOVIE.avi")
    started, release = threading.Event(), threading.Event()

    def slow(src, *args, **kw):
        started.set()
        release.wait(10)
        return ConvertResult(False, "stopped")

    q = env.queue(slow)
    q.enqueue([a, b], OPTS)
    t = threading.Thread(target=q.run_once)
    t.start()
    assert started.wait(10)
    assert q.run_once() is False  # second job waits: same final name
    release.set()
    t.join(10)
    assert q.run_once() is True


def test_max_jobs_respected(env):
    a, b = env.add("a.mp4"), env.add("b.mp4")
    started, release = threading.Event(), threading.Event()

    def slow(*args, **kw):
        started.set()
        release.wait(10)
        return ConvertResult(False, "stopped")

    q = env.queue(slow)
    q.enqueue([a, b], OPTS)
    t = threading.Thread(target=q.run_once)
    t.start()
    assert started.wait(10)
    assert q.run_once() is False
    release.set()
    t.join(10)


def test_cancel_queued(env):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    (jid,) = q.enqueue([a], OPTS)
    q.cancel(jid)
    assert env.db.job(jid).status == "cancelled"
    assert env.db.get(a).state == "pending"
    assert q.run_once() is False


def test_cancel_running(env):
    a = env.add("a.mp4")
    started = threading.Event()

    def convert(src, *args, should_cancel=None, **kw):
        started.set()
        while not should_cancel():
            threading.Event().wait(0.01)
        return ConvertResult(False, "Cancelled.")

    q = env.queue(convert)
    (jid,) = q.enqueue([a], OPTS)
    t = threading.Thread(target=q.run_once)
    t.start()
    assert started.wait(10)
    q.cancel(jid)
    t.join(10)
    assert env.db.job(jid).status == "cancelled"
    row = env.db.get(a)
    assert row.state == "pending" and row.fail_reason == ""
    assert a.exists()


def test_enqueue_rejects_unknown_and_outside_paths(env, tmp_path):
    q = env.queue(env.ok_convert)
    with pytest.raises(ValueError):
        q.enqueue([env.lib / "nope.mkv"], OPTS)
    outside = tmp_path / "other" / "o.mp4"
    outside.parent.mkdir()
    shutil.copy(env.h264, outside)
    env.db.upsert_file(probe(outside))
    with pytest.raises(ValueError):
        q.enqueue([outside], OPTS)
    assert env.db.jobs() == []


def test_enqueue_skips_already_queued(env):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    assert len(q.enqueue([a], OPTS)) == 1
    assert q.enqueue([a], OPTS) == []


def test_crashing_convert_marks_failed_and_worker_survives(env):
    a, b = env.add("a.mp4"), env.add("b.mp4")

    def boom(*args, **kw):
        raise RuntimeError("kaboom")

    q = env.queue(boom)
    ids = q.enqueue([a, b], OPTS)
    assert q.run_once() is True and q.run_once() is True
    assert all(env.db.job(i).status == "failed" for i in ids)
    assert env.db.get(a).state == "failed"
    assert "kaboom" not in env.db.job(ids[0]).reason
    assert "kaboom" in env.db.job(ids[0]).detail


def test_stats(env):
    a, b, _c = env.add("a.mp4"), env.add("b.mp4"), env.add("c.mp4")
    q = env.queue(env.ok_convert)
    q.enqueue([a], OPTS)
    q.run_once()
    q.enqueue([b], OPTS)
    s = q.stats()
    assert s["files_total"] == 3 and s["files_done"] == 1 and s["files_failed"] == 0
    assert s["jobs_queued"] == 1 and s["jobs_running"] == 0
    assert s["bytes_saved_total"] == 1000
    h, x = env.h264.stat().st_size, env.hevc.stat().st_size
    assert s["avg_reduction_pct"] == pytest.approx(100 * (1 - x / h))
    assert s["current"] == []


def test_stats_current_progress(env):
    a = env.add("a.mp4")
    seen = {}

    def convert(src, *args, on_progress=None, **kw):
        on_progress(0.5)
        seen["stats"] = q.stats()
        return ConvertResult(False, "stopped")

    q = env.queue(convert)
    q.enqueue([a], OPTS)
    q.run_once()
    (cur,) = seen["stats"]["current"]
    assert cur["progress"] == 0.5 and cur["path"].endswith("a.mp4")


def test_progress_throttled(env):
    a = env.add("a.mp4")

    def convert(src, *args, on_progress=None, **kw):
        for i in range(50):
            on_progress(i / 100)
        return ConvertResult(False, "stopped")

    q = env.queue(convert)
    q.enqueue([a], OPTS)
    writes = []
    orig = env.db.update_job
    env.db.update_job = lambda i, **f: (writes.append(f), orig(i, **f))[1]
    q.run_once()
    assert sum(set(w) == {"progress"} for w in writes) <= 2


def test_start_runs_jobs_in_threads(env):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    (jid,) = q.enqueue([a], OPTS)
    q.start()
    try:
        for _ in range(500):
            if env.db.job(jid).status == "done":
                break
            threading.Event().wait(0.02)
    finally:
        q.stop(5)
    assert env.db.job(jid).status == "done"


def test_stats_avg_reduction_is_weighted_and_zero_when_none(env):
    q = env.queue(env.ok_convert)
    assert q.stats()["avg_reduction_pct"] == 0
    # two finished jobs of different sizes: weighted by bytes, not a mean of percentages
    a, b = env.add("a.mp4"), env.add("b.mp4")
    ids = q.enqueue([a, b], OPTS)
    q.run_once()
    q.run_once()
    env.db.update_job(ids[0], original_size=1000, new_size=500)
    env.db.update_job(ids[1], original_size=9000, new_size=9000)
    assert q.stats()["avg_reduction_pct"] == pytest.approx(5.0)


def _mode_convert(env, delete):
    def convert(src, *args, **kw):
        src = Path(src)
        final = src.with_suffix(".mkv")
        shutil.copy(env.hevc, final)
        if delete:
            src.unlink()
        else:
            src.rename(src.with_name(src.name + ".original"))
        return ConvertResult(True, "Converted.", final, bytes_saved=10)
    return convert


@pytest.mark.parametrize("delete", [True, False])
def test_failed_then_retry_then_success_leaves_no_failed_row(env, delete):
    a = env.add("a.mp4")
    results = [ConvertResult(False, "Broke.")]
    good = _mode_convert(env, delete)

    def convert(*args, **kw):
        return results.pop() if results else good(*args, **kw)

    q = env.queue(convert)
    q.enqueue([a], OPTS)
    q.run_once()
    assert folder_status(env.db.files_under(env.lib), "hevc") == "red"
    q.retry_failed()
    q.run_once()
    rows = env.db.files_under(env.lib)
    assert [r.state for r in rows] == ["done"] and rows[0].path.endswith("a.mkv")
    assert folder_status(rows, "hevc") == "green"


def test_original_still_on_disk_goes_pending_not_queued(env):
    a = env.add("a.mp4")

    def convert(src, *args, **kw):
        final = Path(src).with_suffix(".mkv")
        shutil.copy(env.hevc, final)  # original left in place
        return ConvertResult(True, "Converted.", final)

    q = env.queue(convert)
    q.enqueue([a], OPTS)
    q.run_once()
    assert env.db.get(a).state == "pending"
    assert env.db.get(env.lib / "a.mkv").state == "done"


def test_postprocessing_error_keeps_job_done_with_warning(env, monkeypatch):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)  # deletes the original
    (jid,) = q.enqueue([a], OPTS)

    def broken(path):
        raise ProbeError("cannot read")

    monkeypatch.setattr("zilcho_forge.jobqueue.probe", broken)
    q.run_once()
    j = env.db.job(jid)
    assert j.status == "done"
    assert "Converted, but the library record could not be updated. Run a scan to refresh it." in j.warnings
    assert env.db.get(a) is None  # stale original row dropped, not failed
    assert not any(r.state in ("failed", "queued") for r in env.db.files_under(env.lib))


def test_postprocessing_error_with_original_kept_goes_pending(env, monkeypatch):
    a = env.add("a.mp4")

    def convert(src, *args, **kw):
        final = Path(src).with_suffix(".mkv")
        shutil.copy(env.hevc, final)
        return ConvertResult(True, "Converted.", final)

    q = env.queue(convert)
    (jid,) = q.enqueue([a], OPTS)
    monkeypatch.setattr("zilcho_forge.jobqueue.probe",
                        lambda p: (_ for _ in ()).throw(RuntimeError("db down")))
    q.run_once()
    assert env.db.job(jid).status == "done"
    assert env.db.get(a).state == "pending"


def test_claim_pages_past_blocked_jobs(tmp_path, samples):
    from zilcho_forge import jobqueue as jq
    env = Env(tmp_path, samples, max_jobs=2)
    started, release = threading.Event(), threading.Event()

    def convert(src, *args, **kw):
        if Path(src).stem == "dup":
            started.set()
            release.wait(10)
        return ConvertResult(False, "stopped")

    q = env.queue(convert)
    q.enqueue([env.add("dup.mp4")], OPTS)
    t = threading.Thread(target=q.run_once)
    t.start()
    assert started.wait(10)
    # more same-final-name jobs than one page, then one free job behind them
    blocked = [env.add(f"dup.e{i}") for i in range(jq._CLAIM_PAGE + 2)]
    q.enqueue(blocked, OPTS)
    (free_id,) = q.enqueue([env.add("free.mp4")], OPTS)
    assert q.run_once() is True
    assert env.db.job(free_id).status == "failed"  # it was the one claimed
    assert env.db.count_jobs("queued") == len(blocked)
    release.set()
    t.join(10)


def test_stop_does_not_revive_or_exceed_max_jobs(env):
    a = env.add("a.mp4")
    started, release = threading.Event(), threading.Event()

    def slow(*args, **kw):
        started.set()
        release.wait(10)
        return ConvertResult(False, "stopped")

    q = env.queue(slow)
    q.enqueue([a], OPTS)
    q.start()
    assert started.wait(10)
    q.stop(0.05)  # worker still busy: must be kept, not forgotten
    assert len(q._threads) == 1
    q.start()
    assert len(q._threads) <= env.settings.max_jobs
    release.set()
    for t in list(q._threads):
        t.join(10)
    assert not any(t.is_alive() for t in q._threads)


def _queued_by_0_1(env, q, path):
    """A waiting job as 0.1 left it, with "delete the original" ticked."""
    (jid,) = q.enqueue([path], JobOptions("hevc", "cpu"))
    env.db.update_job(jid, delete_original=1)
    return jid


def test_queue_never_deletes_and_always_checks_the_whole_file(env):
    seen = []

    def convert(src, codec, encoder_id, temp, delete_original, *args, full_check=None, **kw):
        seen.append((delete_original, full_check))
        return ConvertResult(False, "stopped")

    a, b = env.add("a.mp4"), env.add("b.mp4")
    q = env.queue(convert)
    old = _queued_by_0_1(env, q, a)
    q.enqueue([b], JobOptions("hevc", "cpu"))
    q.run_once()
    q.run_once()
    assert seen == [(False, True), (False, True)]
    assert env.db.job(old).delete_original is False


def test_a_job_queued_by_0_1_keeps_the_original(env):
    a = env.add("a.mkv")
    before = a.read_bytes()
    q = JobQueue(env.db, env.settings)
    jid = _queued_by_0_1(env, q, a)
    assert q.run_once()
    assert env.db.job(jid).status == "done", env.db.job(jid).reason
    assert (env.lib / "a.mkv.original").read_bytes() == before


def test_start_returns_quickly_even_if_cleanup_is_slow(env, monkeypatch):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    (jid,) = q.enqueue([a], OPTS)
    env.db.update_job(jid, status="running")
    release = threading.Event()
    import zilcho_forge.jobqueue as jqm

    def slow_cleanup(*args, **kw):
        release.wait(10)
        return 0

    monkeypatch.setattr(jqm, "cleanup_stale_temp", slow_cleanup)
    t0 = time.monotonic()
    q.start()
    assert time.monotonic() - t0 < 1.0
    threading.Event().wait(0.3)
    assert env.db.job(jid).status == "queued"  # reset done, but no claims until cleanup ends
    assert not q._threads
    release.set()
    for _ in range(500):
        if env.db.job(jid).status == "done":
            break
        threading.Event().wait(0.02)
    q.stop(5)
    assert env.db.job(jid).status == "done"


def test_startup_restores_kept_original_for_running_keep_mode_job(env):
    a = env.add("a.mp4")
    q = env.queue(env.ok_convert)
    (jid,) = q.enqueue([a], OPTS)
    env.db.update_job(jid, status="running")
    kept = env.lib / "a.mp4.original"
    a.rename(kept)  # crash window: only the .original is left
    q.pause()
    q.start()
    q.stop(5)
    assert a.exists() and not kept.exists()
    assert env.db.job(jid).status == "queued"


def test_startup_cleanup_exception_is_logged(env, monkeypatch, caplog):
    import zilcho_forge.jobqueue as jqm

    def boom(*a, **k):
        raise OSError("disk gone")

    monkeypatch.setattr(jqm, "cleanup_stale_temp", boom)
    q = env.queue(env.ok_convert)
    q.pause()
    with caplog.at_level("ERROR"):
        q.start()
        q.stop(5)
    assert "start-up cleanup failed" in caplog.text


@pytest.mark.parametrize("reverse", [False, True])
def test_delete_mode_crash_never_restores_stale_original(env, monkeypatch, reverse):
    import zilcho_forge.convert as cvm
    a = env.add("a.mkv")
    q = env.queue(env.ok_convert)
    jid = _queued_by_0_1(env, q, a)
    env.db.update_job(jid, status="running")
    a.rename(env.lib / "a.mkv.12345678.forge-old")      # the current file, moved aside
    stale = env.lib / "a.mkv.original"
    stale.write_bytes(b"stale old copy")                 # from an earlier keep-mode run
    real_walk = os.walk

    def walk(*args, **kw):
        for d, dirs, files in real_walk(*args, **kw):
            yield d, dirs, sorted(files, reverse=reverse)

    monkeypatch.setattr(cvm.os, "walk", walk)
    q.pause()
    q.start()
    q.stop(5)
    assert stale.read_bytes() == b"stale old copy"
    assert a.exists() and a.read_bytes() != b"stale old copy"  # current file put back intact
    assert not (env.lib / "a.mkv.12345678.forge-old").exists()
