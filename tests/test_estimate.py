"""The size estimate: how bulky a video is, and what earlier results say."""
from dataclasses import replace

from zilcho_forge import estimate
from zilcho_forge.db import Database, FileRow
from zilcho_forge.estimate import Estimator, density, record
from zilcho_forge.options import ConvertOptions
from zilcho_forge.savings import savings_for_folder

GB = 1_000_000_000


def row(mbps=8.0, codec="h264", path="a.mkv", seconds=3600.0, state="pending"):
    return FileRow(
        path=path, size_bytes=int(mbps * 1e6 / 8 * seconds), mtime=0.0, video_codec=codec,
        duration_s=seconds, width=1920, height=1080, bit_depth=8, hdr=False,
        dolby_vision=False, audio_tracks=1, subtitle_tracks=0, nlink=1, state=state,
        fail_reason="")


def results(db, n, ratio, source=None, quality="balanced", speed="medium", encoder="cpu",
            kind="job"):
    source = source or row()
    for i in range(n):
        record(db, source, ConvertOptions(quality=quality, speed=speed), "hevc", encoder,
               int(source.size_bytes * ratio), kind, i if kind == "job" else None)


def guess(db, r=None, **kw):
    args = {"speed": "medium", "quality": "balanced", "chip": False} | kw
    return Estimator(db.size_results() if db else []).file(r or row(), "hevc", **args)


def test_density_is_bits_per_pixel_second():
    assert round(density(row(8.0)), 2) == 3.86
    assert density(replace(row(), width=0)) is None


def test_leaner_file_saves_less():
    lean, bulky = row(3.0), row(20.0)
    assert guess(None, lean)[0] / lean.size_bytes > guess(None, bulky)[0] / bulky.size_bytes


def test_typical_file_matches_the_old_table_and_has_a_wide_range(tmp_path):
    typical = row(3.9 * 1920 * 1080 / 1e6)
    size, spread, used = guess(None, typical)
    assert abs(size / typical.size_bytes - 0.55) < 0.01
    assert round(spread, 2) == 0.38 and used == 0


def test_results_pull_the_estimate_and_narrow_the_range(tmp_path):
    db = Database(tmp_path / "f.db")
    before = guess(db)
    results(db, 10, 0.30)
    after = guess(db)
    assert after[0] / row().size_bytes < 0.40 < before[0] / row().size_bytes
    assert after[1] < before[1] and after[2] == 10


def test_two_results_change_nothing(tmp_path):
    db = Database(tmp_path / "f.db")
    before = guess(db)
    results(db, 2, 0.20)
    assert guess(db) == before


def test_broader_groups_are_used_and_quality_is_allowed_for(tmp_path):
    db = Database(tmp_path / "f.db")
    results(db, 5, 0.30, speed="slow", encoder="qsv")
    assert guess(db)[2] == 5                       # same quality, other speed and chip
    smaller = guess(db, quality="smallest")
    assert smaller[2] == 5 and smaller[0] < guess(db)[0]
    assert guess(db, row(codec="mpeg2video"))[2] == 0   # another source format


def test_lean_results_carry_over_by_bulk(tmp_path):
    db = Database(tmp_path / "f.db")
    results(db, 10, 0.80, source=row(2.0))
    bulky = row(20.0)
    assert guess(db, bulky)[0] / bulky.size_bytes < guess(db, row(2.0))[0] / row(2.0).size_bytes


def test_same_format_or_keep_has_no_range(tmp_path):
    r = row(codec="hevc")
    assert guess(None, r) == (r.size_bytes, 0.0, 0)
    assert Estimator([]).file(row(), "copy", "medium", "balanced", False)[1] == 0.0


def test_unknown_density_uses_the_table(tmp_path):
    r = replace(row(), width=0)
    assert guess(None, r)[0] == round(r.size_bytes * 0.55)


def test_record_skips_what_teaches_nothing_and_never_raises(tmp_path):
    db = Database(tmp_path / "f.db")
    record(db, None, ConvertOptions(), "hevc", "cpu", 100, "job", 1)
    record(db, row(), ConvertOptions(), "copy", "cpu", 100, "job", 2)
    record(db, replace(row(), width=0), ConvertOptions(), "hevc", "cpu", 100, "job", 3)
    record(db, row(), ConvertOptions(), "hevc", "cpu", 0, "job", 4)
    record(None, row(), ConvertOptions(), "hevc", "cpu", 100, "job", 5)
    assert db.size_results() == []


def test_repeating_a_sample_counts_once(tmp_path):
    db = Database(tmp_path / "f.db")
    results(db, 3, 0.4, kind="sample")
    assert len(db.size_results()) == 1


def test_folder_range_and_basis(tmp_path):
    db = Database(tmp_path / "f.db")
    results(db, 8, 0.30)
    rows = [row(path="a"), row(path="b"), row(codec="hevc", path="c"),
            row(path="d", state="failed")]
    s = savings_for_folder(rows, "hevc", "smallest", estimator=Estimator(db.size_results()))
    assert 0 < s.low_saved < s.saved_bytes < s.high_saved <= s.current_bytes
    assert s.based_on == 8 and s.sampled is False


def test_without_an_estimator_nothing_changes():
    s = savings_for_folder([row()], "hevc", "smallest")
    assert s.low_saved == s.saved_bytes == s.high_saved and s.based_on == 0


def test_sample_figure_wins(tmp_path):
    r = row()
    s = savings_for_folder([r], "hevc", "smallest", estimator=Estimator([]),
                           sample_lookup=lambda _: 1234)
    assert s.estimated_bytes == 1234 and s.low_saved == s.high_saved == r.size_bytes - 1234
    assert s.sampled is True
    bigger = savings_for_folder([r], "hevc", "smallest", estimator=Estimator([]),
                                sample_lookup=lambda _: r.size_bytes * 2)
    assert bigger.saved_bytes == 0 and bigger.estimated_bytes == r.size_bytes * 2


def test_old_database_gains_the_table(tmp_path):
    Database(tmp_path / "f.db")
    assert Database(tmp_path / "f.db").size_results() == []
    assert estimate.density(row()) > 0


from tests.test_jobqueue import OPTS, env, samples  # noqa: E402,F401 (fixtures)


def test_finished_job_records_what_the_original_was(env):  # noqa: F811
    p = env.add("a.mp4")
    before = env.db.get(p)
    q = env.queue(env.ok_convert)
    q.enqueue([p], OPTS)
    assert q.run_once()
    [made] = env.db.size_results()
    assert made["source_family"] == "h264" and made["target"] == "hevc" and made["chip"] == 0
    assert made["density"] == density(before) and made["kind"] == "job"
    new = p.with_suffix(".mkv").stat().st_size
    assert abs(made["ratio"] - new / before.size_bytes) < 1e-6


def test_a_recording_fault_leaves_the_job_done(env, monkeypatch):  # noqa: F811
    def broken(**_):
        raise RuntimeError("disk")

    p = env.add("a.mp4")
    monkeypatch.setattr(env.db, "add_size_result", broken)
    q = env.queue(env.ok_convert)
    q.enqueue([p], OPTS)
    assert q.run_once()
    assert env.db.jobs()[0].status == "done"


def test_absurd_results_teach_nothing(tmp_path):
    db = Database(tmp_path / "f.db")
    for share in (10.0, 0.001):
        record(db, row(), ConvertOptions(), "hevc", "cpu", int(row().size_bytes * share),
               "job", 1)
    assert db.size_results() == []
    record(db, row(), ConvertOptions(), "hevc", "cpu", row().size_bytes * 2, "job", 2)
    assert len(db.size_results()) == 1
