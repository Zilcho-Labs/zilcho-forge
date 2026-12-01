"""Try First: short samples made beside the queue."""
import os
import shutil
import subprocess
import threading
import time
from collections import namedtuple
from dataclasses import replace

import pytest

from zilcho_forge import convert, samples
from zilcho_forge.db import Database
from zilcho_forge.ffmpeg_cmd import build_command
from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import probe
from zilcho_forge.runner import EncodeOutcome
from zilcho_forge.samples import SampleError, Sampler, expected_size, sample_spans

from tests.media import make_video

OPTIONS = ConvertOptions()


@pytest.fixture(autouse=True)
def _tool():
    os.environ.setdefault("VMAF_FFMPEG", shutil.which("ffmpeg"))


@pytest.fixture
def clip(tmp_path):
    return make_video(tmp_path / "lib" / "Film.mp4", seconds=4)


def sampler(tmp_path, **kwargs):
    return Sampler(tmp_path / "temp", Database(tmp_path / "forge.db"), **kwargs)


def run(s, clip, options=OPTIONS, codec="hevc"):
    number = s.start(clip, codec, "cpu", None, options, 2)
    s.wait(120)
    return number


def blocking(cmd, duration_s, on_progress=None, should_cancel=None, **_):
    started.set()
    while not should_cancel():
        threading.Event().wait(0.02)
    return EncodeOutcome(1, "", True)


started = threading.Event()


def test_spans_long_and_short():
    assert sample_spans(1000.0) == [(100.0, 10.0), (500.0, 10.0), (850.0, 10.0)]
    assert sample_spans(42.0) == [(0.0, 42.0)]


def test_expected_size():
    assert expected_size(3_000_000, 30.0, 600.0, 500) == 60_000_500


def test_command_with_and_without_a_span(tmp_path):
    args = (tmp_path / "a.mp4", tmp_path / "b.mkv", "hevc", "cpu", 2)
    plain = build_command(*args)
    assert "-ss" not in plain and "-t" not in plain
    cut = build_command(*args, start=5.0, seconds=10.0)
    assert cut.index("-ss") < cut.index("-i") < cut.index("-t")
    again = cut.index("-ss", cut.index("-i"))  # the output starts exactly at the stretch
    assert cut[again + 1] == "0"
    del cut[again:again + 2]
    assert cut[cut.index("-ss") + 1] == "5.000" and cut[cut.index("-t") + 1] == "10.000"
    assert cut[-1] == plain[-1]
    without = list(cut)
    fonts = without.index("-0:t?") - 1  # samples leave the attachments out
    del without[fonts:fonts + 2]
    for flag in ("-ss", "-t"):
        i = without.index(flag)
        del without[i:i + 2]
    assert without == plain


def test_sample_ready_and_original_untouched(tmp_path, clip):
    before = (clip.read_bytes(), clip.stat().st_mtime_ns)
    s = sampler(tmp_path)
    run(s, clip)
    state = s.state()
    assert state["status"] == "ready", state["reason"]
    assert state["expected_size"] > 0 and state["current_size"] == len(before[0])
    assert state["moments"] and state["hdr"] is False
    assert (clip.read_bytes(), clip.stat().st_mtime_ns) == before
    assert sorted(p.name for p in clip.parent.iterdir()) == ["Film.mp4"]


def test_pictures_and_clips_come_from_the_sample(tmp_path, clip):
    s = sampler(tmp_path)
    number = run(s, clip)
    for side in ("original", "new"):
        assert s.compare_path(number, 0, side, "png").read_bytes()[:4] == b"\x89PNG"
    s.clip(number, 0)
    assert s.compare_path(number, 0, "new", "mp4").stat().st_size > 0
    with pytest.raises(SampleError):
        s.compare_path(number, 9, "new", "png")
    with pytest.raises(SampleError):
        s.compare_path(number + 1, 0, "new", "png")
    s.close(number)
    assert s.state() is None and not (tmp_path / "temp" / "samples" / str(number)).exists()


def test_expected_size_counts_packed_subtitle_files(tmp_path, clip):
    s = sampler(tmp_path)
    run(s, clip)
    plain = s.state()["expected_size"]
    car = clip.with_name("Film.en.srt")
    car.write_text("1\n00:00:00,000 --> 00:00:01,000\n" + "words " * 5000 + "\n",
                   encoding="utf-8")
    run(s, clip, replace(OPTIONS, pack_subtitles=True))
    assert s.state()["status"] == "ready", s.state()["reason"]
    assert s.state()["expected_size"] >= plain + car.stat().st_size * 0.9


def test_result_for_matches_the_choices(tmp_path, clip):
    s = sampler(tmp_path)
    run(s, clip)
    size = s.state()["expected_size"]
    assert s.result_for(clip, "hevc", "cpu", OPTIONS) == size
    # naming and monitoring change nothing about the size
    assert s.result_for(clip, "hevc", "cpu", replace(OPTIONS, rename=True)) == size
    assert s.result_for(clip, "hevc", "cpu", replace(OPTIONS, quality="best")) is None
    assert s.result_for(clip, "h264", "cpu", OPTIONS) is None


def test_unknown_length_refused(tmp_path, clip, monkeypatch):
    monkeypatch.setattr(samples, "probe", lambda p: replace(probe(p), duration_s=0.0))
    with pytest.raises(SampleError, match="The length of this video could not be read."):
        sampler(tmp_path).start(clip, "hevc", "cpu", None, OPTIONS, 2)


def test_keeping_the_picture_is_refused(tmp_path, clip):
    with pytest.raises(SampleError, match="nothing to compare"):
        sampler(tmp_path).start(clip, "copy", "cpu", None, OPTIONS, 2)


def test_dolby_vision_refusal_matches_conversion(tmp_path, clip, monkeypatch):
    monkeypatch.setattr(samples, "probe",
                        lambda p: replace(probe(p), dolby_vision=True, dv_profile=5))
    with pytest.raises(SampleError) as caught:
        sampler(tmp_path).start(clip, "hevc", "cpu", None, OPTIONS, 2)
    assert str(caught.value) == convert._DV_REFUSE


def test_no_space_refused(tmp_path, clip, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(samples.shutil, "disk_usage", lambda p: usage(1, 1, 10))
    with pytest.raises(SampleError, match="Not enough free disk space to make a sample."):
        sampler(tmp_path).start(clip, "hevc", "cpu", None, OPTIONS, 2)


def test_changed_original_voids_sample(tmp_path, clip):
    s = sampler(tmp_path)
    number = run(s, clip)
    make_video(clip, seconds=2)
    state = s.state()
    assert state["status"] == "void"
    assert state["reason"] == "This video changed. Try it again."
    assert s.result_for(clip, "hevc", "cpu", OPTIONS) is None
    with pytest.raises(SampleError):
        s.compare_path(number, 0, "new", "png")


def test_cancel_removes_files(tmp_path, clip):
    started.clear()
    s = sampler(tmp_path, run_encode=blocking)
    number = s.start(clip, "hevc", "cpu", None, OPTIONS, 2)
    assert started.wait(20) and s.state()["status"] == "running"
    s.cancel(number)
    assert s.state()["status"] == "cancelled"
    assert not (tmp_path / "temp" / "samples" / str(number)).exists()


def test_second_start_stops_the_first(tmp_path, clip):
    started.clear()
    calls = []

    def first_blocks(cmd, *args, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            return blocking(cmd, *args, **kwargs)
        from zilcho_forge.runner import run_ffmpeg
        return run_ffmpeg(cmd, *args, **kwargs)

    s = sampler(tmp_path, run_encode=first_blocks)
    first = s.start(clip, "hevc", "cpu", None, OPTIONS, 2)
    assert started.wait(20)
    second = run(s, clip)
    assert second != first and s.state()["id"] == second
    assert s.state()["status"] == "ready", s.state()["reason"]
    assert not (tmp_path / "temp" / "samples" / str(first)).exists()
    s.cancel(first)  # a late click on the old one changes nothing
    assert s.state()["status"] == "ready"


def test_failure_is_plain_words_and_names_a_busy_chip(tmp_path, clip):
    def broken(cmd, *args, **kwargs):
        return EncodeOutcome(1, "device busy", False)

    s = sampler(tmp_path, run_encode=broken)
    s.start(clip, "hevc", "qsv", None, OPTIONS, 2)
    s.wait(30)
    assert s.state()["status"] == "failed"
    assert s.state()["reason"] == "The graphics chip is busy or could not start. Try again."
    run(s, clip)
    assert s.state()["reason"] == "The sample could not be made."


def test_wipe_clears_everything(tmp_path, clip):
    s = sampler(tmp_path)
    run(s, clip)
    s.wipe()
    assert s.state() is None and not (tmp_path / "temp" / "samples").exists()


def test_a_ready_sample_teaches_the_estimate(tmp_path, clip):
    s = sampler(tmp_path)
    db = s._db
    db.upsert_file(probe(clip))
    run(s, clip)
    [made] = db.size_results()
    assert made["kind"] == "sample" and made["target"] == "hevc"
    assert s.sampled(clip, "hevc", False, "medium", "balanced") == s.state()["expected_size"]
    assert s.sampled(clip, "hevc", True, "medium", "balanced") is None
    assert s.sampled(clip, "hevc", False, None, "balanced") == s.state()["expected_size"]


def test_samples_from_the_middle_of_a_film_start_at_the_beginning(tmp_path):
    # real films have key frames seconds apart: the copied sound must not push the picture late
    film = tmp_path / "lib" / "Long.mkv"
    film.parent.mkdir()
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=10:duration=70", "-f", "lavfi", "-i",
                    "anullsrc=r=8000:cl=mono", "-t", "70", "-c:v", "libx264", "-g", "100",
                    "-keyint_min", "100", "-sc_threshold", "0", "-c:a", "aac", str(film)],
                   check=True, capture_output=True)
    s = sampler(tmp_path)
    number = run(s, film)
    state = s.state()
    assert state["status"] == "ready", state["reason"]
    folder = tmp_path / "temp" / "samples" / str(number)
    for n in range(3):
        for kind in ("sample", "source"):
            made = folder / f"{n}-{kind}.mkv"
            first = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                 "packet=pts_time", "-of", "csv=p=0", str(made)],
                check=True, capture_output=True, text=True).stdout.split()[0]
            assert float(first.strip(",")) < 0.2, (made.name, first)
            assert abs(probe(made).duration_s - 10) < 0.5, made.name
        assert s.compare_path(number, n, "new", "png").is_file()
    if samples.quality._tool_works():  # some ffmpeg builds cannot score pictures
        assert state["quality"] is not None, state["rating"]
    else:
        assert state["quality"] is None


def test_fonts_inside_the_video_are_counted_once(tmp_path):
    font = tmp_path / "font.ttf"
    font.write_bytes(os.urandom(2_000_000))
    film = tmp_path / "lib" / "Fonts.mkv"
    film.parent.mkdir()
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=10:duration=70", "-c:v", "libx264", "-attach",
                    str(font), "-metadata:s:t:0", "mimetype=application/x-truetype-font",
                    str(film)], check=True, capture_output=True)
    s = sampler(tmp_path)
    run(s, film)
    state = s.state()
    assert state["status"] == "ready", state["reason"]
    assert 2_000_000 <= state["expected_size"] < 3_500_000


@pytest.mark.parametrize("leave", ["close", "cancel"])
def test_leaving_while_a_picture_is_made_does_not_hang(tmp_path, clip, monkeypatch, leave):
    s = sampler(tmp_path)
    number = run(s, clip)
    busy = threading.Event()

    def slow(cmd, duration_s, on_progress=None, should_cancel=None, **_):
        busy.set()
        for _step in range(1000):  # up to 20 seconds unless told to stop
            if should_cancel and should_cancel():
                break
            threading.Event().wait(0.02)
        return EncodeOutcome(1, "", True)

    monkeypatch.setattr(samples.compare, "run_ffmpeg", slow)
    monkeypatch.setattr(samples.quality, "run_ffmpeg", slow)

    def look():
        with pytest.raises(SampleError):
            s.clip(number, 0)

    looking = threading.Thread(target=look)
    looking.start()
    assert busy.wait(10)
    began = time.monotonic()
    getattr(s, leave)(number)
    s.state()
    assert time.monotonic() - began < 5
    looking.join(10)
    assert not looking.is_alive()
    assert not (tmp_path / "temp" / "samples" / str(number)).exists()


def test_a_changed_original_does_not_wait_for_a_picture(tmp_path, clip):
    s = sampler(tmp_path)
    run(s, clip)
    held, release = threading.Event(), threading.Event()

    def hold():
        with s._copying:
            held.set()
            release.wait(20)

    other = threading.Thread(target=hold)
    other.start()
    assert held.wait(5)
    make_video(clip, seconds=2)
    began = time.monotonic()
    assert s.state()["status"] == "void"
    assert time.monotonic() - began < 5
    release.set()
    other.join(5)
