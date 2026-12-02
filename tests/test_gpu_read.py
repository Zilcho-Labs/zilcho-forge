from pathlib import Path

from tests.test_convert import make_video
from zilcho_forge import convert as cv
from zilcho_forge.convert import convert_file
from zilcho_forge.ffmpeg_cmd import build_command, can_read_on_chip
from zilcho_forge.runner import EncodeOutcome, run_ffmpeg


def _cmd(encoder, **kw):
    return build_command(Path("a.mkv"), Path("b.mkv"), "hevc", encoder, 4, "/dev/dri/renderD128",
                         **kw)


def test_quicksync_reads_on_the_chip():
    cmd = _cmd("qsv", hw_read=True)
    i = cmd.index("-i")
    assert cmd.index("-hwaccel") < i
    assert cmd[cmd.index("-hwaccel_device") + 1] == "va"
    assert cmd[cmd.index("-vf") + 1] == "hwmap=derive_device=qsv,format=qsv"


def test_vaapi_needs_no_filter_when_reading_on_the_chip():
    cmd = _cmd("vaapi", hw_read=True)
    assert "-hwaccel" in cmd and "-vf" not in cmd


def test_other_encoders_and_the_default_never_read_on_the_chip():
    for cmd in (_cmd("qsv"), _cmd("cpu", hw_read=True), _cmd("nvenc", hw_read=True),
                build_command(Path("a.mkv"), Path("b.mkv"), "copy", "qsv", 4, "d", hw_read=True)):
        assert "-hwaccel" not in cmd


def test_formats_that_fail_on_the_chip_are_not_tried():
    assert can_read_on_chip("qsv", "hevc", "h264", 8)
    assert can_read_on_chip("vaapi", "hevc", "av1", 10)
    assert not can_read_on_chip("qsv", "hevc", "mpeg4", 8)
    assert not can_read_on_chip("qsv", "hevc", "h264", 10)
    assert not can_read_on_chip("cpu", "hevc", "h264", 8)
    assert not can_read_on_chip("qsv", "copy", "h264", 8)


def _fake_chip(calls, fail_with_chip):
    """Stands in for the graphics chip: the command is rewritten to run on the processor."""
    def run(cmd, duration, on_progress, should_cancel):
        used_chip = "-hwaccel" in cmd
        calls.append(used_chip)
        if used_chip and fail_with_chip:
            Path(cmd[-1]).write_bytes(b"half a file")
            return EncodeOutcome(1, "Function not implemented", False)
        real = build_command(Path(cmd[cmd.index("-i") + 1]), Path(cmd[-1]), "hevc", "cpu", 2)
        return run_ffmpeg(real, duration, on_progress, should_cancel)
    return run


def _convert(tmp_path, calls, fail):
    src = make_video(tmp_path / "a.mp4", "h264")
    return convert_file(src, "hevc", "qsv", tmp_path / "temp", False, 2, "/dev/dri/renderD128",
                        run_encode=_fake_chip(calls, fail), hw_read=True)


def test_a_chip_failure_is_redone_with_the_processor(tmp_path):
    calls = []
    res = _convert(tmp_path, calls, fail=True)
    assert res.ok, (res.reason, res.detail)
    assert calls == [True, False]
    assert not list((tmp_path / "temp").iterdir())


def test_a_good_chip_read_runs_once(tmp_path):
    calls = []
    assert _convert(tmp_path, calls, fail=False).ok
    assert calls == [True]


def test_a_failed_play_through_after_a_chip_read_is_redone(tmp_path, monkeypatch):
    real, seen = cv._playback_problem, []

    def playback_problem(*args, **kwargs):
        seen.append(1)
        return "Decode error" if len(seen) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(cv, "_playback_problem", playback_problem)
    calls = []
    result = _convert(tmp_path, calls, fail=False)
    assert result.ok
    assert "reread the original with the processor" in result.repair_note
    assert calls == [True, False]


def test_a_real_failure_still_fails(tmp_path):
    calls = []
    src = make_video(tmp_path / "a.mp4", "h264")
    res = convert_file(src, "hevc", "qsv", tmp_path / "temp", False, 2, "d", hw_read=True,
                       run_encode=lambda cmd, *a: (calls.append(1),
                                                   EncodeOutcome(1, "broken", False))[1])
    assert not res.ok and len(calls) == 2 and src.exists()
    assert not list((tmp_path / "temp").iterdir())
