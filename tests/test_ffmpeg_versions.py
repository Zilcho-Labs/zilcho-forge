"""Behaviour that differs between ffmpeg releases. The Docker image has its own ffmpeg, so
run these there as well as on a development PC."""
import random
import subprocess
from pathlib import Path

import pytest

from zilcho_forge import convert as cv
from zilcho_forge.convert import convert_file, run_ffmpeg
from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import probe

RATES = ["24000/1001", "24", "25"]
SECONDS = 5
FAILED_PLAYBACK = "The new file did not play all the way through."


def _clip(path, rate, subs=False):
    """A tiny clip with silent 48 kHz AAC, whose start-up delay shifts the picture by a
    fraction of a frame."""
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate={rate}:duration={SECONDS}",
           "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={SECONDS}"]
    if subs:
        srt = path.with_name("subs.tmp")
        srt.write_text("1\n00:00:00,200 --> 00:00:01,500\nhello\n", encoding="utf-8")
        cmd += ["-f", "srt", "-i", str(srt), "-map", "0:v", "-map", "1:a",
                "-map", "2:s", "-map", "2:s", "-c:s", "mov_text",
                "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=fre"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-t", str(SECONDS), str(path)]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


def _convert(tmp_path, src, options=None, **kw):
    return convert_file(src, "hevc", "cpu", tmp_path / "temp", False, 2,
                        options=options or ConvertOptions(speed="veryfast"), **kw)


@pytest.mark.parametrize("rate", RATES)
@pytest.mark.parametrize("extra", [{}, {"level_audio": True}, {"boost": "medium"}],
                         ids=["default", "level", "boost"])
@pytest.mark.parametrize("full", [True, False], ids=["full", "ends"])
def test_good_files_pass_the_play_through_check(tmp_path, rate, extra, full):
    src = _clip(tmp_path / "a.mp4", rate)
    res = _convert(tmp_path, src, ConvertOptions(speed="veryfast", **extra), full_check=full)
    assert res.ok, (res.reason, res.detail)


@pytest.fixture(scope="module", params=RATES)
def good_mkv(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp("good")
    src = _clip(folder / "a.mp4", request.param)
    out = folder / "a.mkv"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c:v", "libx265",
                    "-preset", "veryfast", "-x265-params", "log-level=error", "-c:a", "copy",
                    str(out)], check=True, capture_output=True)
    return out


def _damage(data: bytes) -> bytes:
    """Rubbish over a stretch in the middle of the file."""
    start, length = len(data) // 2, len(data) // 8
    return data[:start] + random.Random(1).randbytes(length) + data[start + length:]


def _truncate(data: bytes) -> bytes:
    return data[:len(data) * 6 // 10]


@pytest.mark.parametrize("full", [True, False], ids=["full", "ends"])
def test_the_untouched_file_passes(good_mkv, full):
    assert cv.playback_ok(good_mkv, SECONDS, full=full)


@pytest.mark.parametrize("spoil", [_damage, _truncate])
@pytest.mark.parametrize("full", [True, False], ids=["full", "ends"])
def test_damaged_and_truncated_files_still_fail(tmp_path, good_mkv, spoil, full):
    bad = tmp_path / "bad.mkv"
    bad.write_bytes(spoil(good_mkv.read_bytes()))
    assert not cv.playback_ok(bad, SECONDS, full=full)


@pytest.mark.parametrize("spoil", [_damage, _truncate])
def test_a_spoiled_new_file_never_replaces_the_original(tmp_path, spoil):
    src = _clip(tmp_path / "a.mp4", "24000/1001")
    original = src.read_bytes()

    def encode_then_spoil(cmd, *a):
        outcome = run_ffmpeg(cmd, *a)
        out = Path(cmd[-1])
        out.write_bytes(spoil(out.read_bytes()))
        return outcome

    res = _convert(tmp_path, src, run_encode=encode_then_spoil, full_check=True)
    assert not res.ok and res.reason == FAILED_PLAYBACK, (res.reason, res.detail)
    assert src.read_bytes() == original


@pytest.mark.parametrize("rate", RATES)
@pytest.mark.parametrize("options", [ConvertOptions(speed="veryfast"),
                                     ConvertOptions(speed="veryfast", level_audio=True)],
                         ids=["default", "planned"])
def test_mp4_subtitles_convert_at_the_first_attempt(tmp_path, rate, options):
    src = _clip(tmp_path / "a.mp4", rate, subs=True)
    attempts = []

    def counted(cmd, *a):
        attempts.append(cmd)
        return run_ffmpeg(cmd, *a)

    res = _convert(tmp_path, src, options, run_encode=counted)
    assert res.ok, (res.reason, res.detail)
    assert len(attempts) == 1
    subs = [t for t in probe(res.new_path).tracks if t.kind == "subtitle"]
    assert [(t.codec, t.language) for t in subs] == [("subrip", "eng"), ("subrip", "fre")]
