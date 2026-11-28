from tests.test_convert import make_video
from zilcho_forge import convert as cv
from zilcho_forge import quality
from zilcho_forge.convert import convert_file


def test_stages_report_in_order_with_their_own_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(cv, "score_new_video", lambda *a: quality.Score(96.0, "Excellent"))
    src = make_video(tmp_path / "a.mp4", "h264", seconds=2)
    seen: list[list] = []
    res = convert_file(src, "hevc", "cpu", tmp_path / "temp", False, 2, full_check=True,
                       on_stage=lambda name: seen.append([name, []]),
                       on_progress=lambda f: seen[-1][1].append(f), score_quality=True)
    assert res.ok, res.detail
    assert [s[0] for s in seen] == ["converting", "checking", "scoring", "saving"]
    steps = dict(seen)
    for name in ("converting", "checking", "saving"):
        assert steps[name] and max(steps[name]) > 0.5, name
    assert res.quality == quality.Score(96.0, "Excellent")


def test_no_scoring_stage_unless_asked(tmp_path):
    src = make_video(tmp_path / "a.mp4", "h264", seconds=1)
    seen = []
    res = convert_file(src, "hevc", "cpu", tmp_path / "temp", False, 2, on_stage=seen.append)
    assert res.ok and "scoring" not in seen and res.quality is None


def test_cancel_during_the_check_keeps_the_original(tmp_path):
    src = make_video(tmp_path / "a.mp4", "h264", seconds=2)
    stage = []
    res = convert_file(src, "hevc", "cpu", tmp_path / "temp", False, 2, full_check=True,
                       on_stage=stage.append,
                       should_cancel=lambda: bool(stage) and stage[-1] == "checking")
    assert not res.ok and res.reason == "Cancelled." and src.exists()
    assert not list((tmp_path / "temp").iterdir())
