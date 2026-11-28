import os
import shutil
import subprocess

import pytest

from zilcho_forge import quality
from zilcho_forge.probe import probe

TOOL = shutil.which(os.environ.get("VMAF_FFMPEG") or "ffmpeg")


def _has_vmaf():
    if not TOOL:
        return False
    out = subprocess.run([TOOL, "-hide_banner", "-filters"], capture_output=True, text=True)
    return " libvmaf " in out.stdout


needs_vmaf = pytest.mark.skipif(not _has_vmaf(), reason="this ffmpeg cannot score")


@pytest.mark.parametrize("mean,lowest,word", [
    (93, 90, "Excellent"), (92.9, 90, "Good"), (85, 80, "Good"), (84.9, 80, "Fair"),
    (75, 70, "Fair"), (74.9, 74, "Take a look"), (95, 69.9, "Take a look")])
def test_ratings(mean, lowest, word):
    assert quality.rating(mean, lowest) == word


def test_tool_defaults_to_main_ffmpeg(monkeypatch):
    monkeypatch.delenv("VMAF_FFMPEG", raising=False)
    assert quality.tool() == "ffmpeg"
    monkeypatch.setenv("VMAF_FFMPEG", "/custom/ffmpeg")
    assert quality.tool() == "/custom/ffmpeg"


def test_three_samples_inside_the_video_or_the_whole_of_a_short_one():
    assert quality.samples(30) == [(0.0, 30)]
    assert quality.samples(1000) == [(190.0, 20.0), (490.0, 20.0), (790.0, 20.0)]


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True,
                   capture_output=True)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("q")
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24000/1001,noise=alls=8:allf=t",
            "-t", 6, "-c:v", "libx264", "-crf", 12, "-pix_fmt", "yuv420p", d / "src.mp4")
    _ffmpeg("-i", d / "src.mp4", "-c:v", "libx265", "-crf", 22, d / "good.mkv")
    _ffmpeg("-i", d / "src.mp4", "-c:v", "libx265", "-crf", 48, d / "bad.mkv")
    # one frame late: its first frame is the original's second
    _ffmpeg("-i", d / "src.mp4", "-vf", "trim=start_frame=1,setpts=PTS-STARTPTS", "-c:v",
            "libx265", "-crf", 22, d / "shifted.mkv")
    return d


@needs_vmaf
def test_a_good_copy_scores_well_and_a_poor_one_does_not(clips, monkeypatch):
    monkeypatch.setenv("VMAF_FFMPEG", TOOL)
    info = probe(clips / "src.mp4")
    good = quality.score_new_video(clips / "src.mp4", clips / "good.mkv", info, "hevc", 4)
    bad = quality.score_new_video(clips / "src.mp4", clips / "bad.mkv", info, "hevc", 4)
    assert good.value > 85 and good.note in ("Excellent", "Good")
    assert bad.value < good.value - 20 and bad.note == "Take a look"


@needs_vmaf
def test_a_one_frame_shift_is_lined_up(clips, monkeypatch):
    monkeypatch.setenv("VMAF_FFMPEG", TOOL)
    assert quality.best_offset(clips / "shifted.mkv", clips / "src.mp4", 0) == -1
    info = probe(clips / "src.mp4")
    shifted = quality.score_new_video(clips / "src.mp4", clips / "shifted.mkv", info, "hevc", 4)
    assert shifted.value > 85


def test_reasons_for_no_score(clips, monkeypatch):
    from dataclasses import replace
    info = probe(clips / "src.mp4")
    a, b = clips / "src.mp4", clips / "good.mkv"
    assert quality.score_new_video(a, b, info, "copy", 1).note == quality.UNCHANGED
    assert quality.score_new_video(a, b, replace(info, hdr=True), "hevc", 1).note == quality.HDR
    monkeypatch.setenv("VMAF_FFMPEG", str(clips / "nothing-here"))
    assert quality.score_new_video(a, b, info, "hevc", 1) == quality.Score(None,
                                                                           quality.UNAVAILABLE)
