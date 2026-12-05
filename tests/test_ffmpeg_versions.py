"""Behaviour that differs between ffmpeg releases. The Docker image has its own ffmpeg, so
run these there as well as on a development PC."""
import json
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
FAILED_PLAYBACK = "The new video failed the playback check. The original was left alone."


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


@pytest.mark.parametrize("truncate", [False, True])
def test_dropped_long_audio_does_not_hide_a_shortened_picture(tmp_path, truncate):
    src = tmp_path / "long-audio.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error",
         "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24000/1001:duration=5",
         "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=5",
         "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=8",
         "-map", "0:v", "-map", "1:a", "-map", "2:a",
         "-c:v", "libx264", "-c:a", "ac3", "-metadata:s:a:0", "language=eng",
         "-metadata:s:a:1", "language=tur", str(src)], check=True, capture_output=True)
    original = src.read_bytes()
    assert probe(src).duration_s == pytest.approx(8, abs=0.06)

    def encode(cmd, *args):
        if truncate:
            cmd = [*cmd[:-1], "-vf", "trim=duration=3", cmd[-1]]
        return run_ffmpeg(cmd, *args)

    result = _convert(tmp_path, src, ConvertOptions(speed="veryfast", audio_langs=("eng",)),
                      run_encode=encode)
    if truncate:
        assert not result.ok
        assert "could not verify that the full picture was preserved" in result.reason
        assert "Original file length:" in result.detail
        assert src.read_bytes() == original
    else:
        assert result.ok, (result.reason, result.detail)
        assert "3.0 seconds after the picture" in result.repair_note
        assert probe(result.new_path).duration_s == pytest.approx(5, abs=0.06)
        assert probe(result.new_path).audio_tracks == 1
        assert src.with_name(src.name + ".original").read_bytes() == original



@pytest.mark.parametrize("damage", ["none", "video", "audio"])
def test_dropped_long_subtitle_requires_complete_picture_and_audio(tmp_path, damage):
    src = tmp_path / "long-french-subtitle.mkv"
    english = tmp_path / "english.srt"
    french = tmp_path / "french.srt"
    english.write_text("1\n00:00:00,500 --> 00:00:01,000\nEnglish\n", encoding="utf-8")
    french.write_text("1\n00:00:07,000 --> 00:00:08,000\nFrench tail\n", encoding="utf-8")
    subprocess.run(
        ["ffmpeg", "-v", "error",
         "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24000/1001:duration=5",
         "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=5",
         "-i", str(english), "-i", str(french),
         "-map", "0:v", "-map", "1:a", "-map", "2:s", "-map", "3:s",
         "-c:v", "libx264", "-c:a", "ac3", "-c:s", "srt", "-metadata:s:a:0", "language=eng",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=fre", str(src)],
        check=True, capture_output=True)
    original = src.read_bytes()
    assert probe(src).duration_s == pytest.approx(8, abs=0.06)

    def encode(cmd, *args):
        if damage == "video":
            cmd = [*cmd[:-1], "-vf", "trim=duration=3", cmd[-1]]
        elif damage == "audio":
            cmd = [*cmd[:-1], "-c:a:0", "ac3", "-af", "atrim=duration=3", cmd[-1]]
        return run_ffmpeg(cmd, *args)

    result = _convert(tmp_path, src, ConvertOptions(speed="veryfast", audio_langs=("eng",), sub_langs=("eng",)),
                      run_encode=encode)
    if damage != "none":
        assert not result.ok
        assert "different length" in result.reason
        assert not result.repair_note
        assert src.read_bytes() == original
        return
    assert result.ok, (result.reason, result.detail)
    assert "A subtitle track excluded by your settings added 3.0 seconds" in result.repair_note
    assert "timing of all selected audio tracks" in result.repair_note
    output = probe(result.new_path)
    assert output.duration_s == pytest.approx(5, abs=0.06)
    assert [(track.kind, track.language) for track in output.tracks] == [("audio", "eng"), ("subtitle", "eng")]
    assert src.with_name(src.name + ".original").read_bytes() == original


def test_mkv_cover_art_is_not_sent_to_the_video_encoder(tmp_path):
    clip = _clip(tmp_path / "clip.mp4", "24")
    cover = tmp_path / "cover.jpg"
    src = tmp_path / "movie.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-frames:v", "1",
                    str(cover)], check=True, capture_output=True)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-c", "copy",
                    "-attach", str(cover), "-metadata:s:t:0", "mimetype=image/jpeg",
                    str(src)], check=True, capture_output=True)

    def video_streams(path):
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v",
             "-show_entries", "stream=codec_name:stream_disposition=attached_pic",
             "-of", "json", str(path)], check=True, capture_output=True)
        return [(stream["codec_name"], stream["disposition"]["attached_pic"])
                for stream in json.loads(result.stdout)["streams"]]

    assert video_streams(src) == [("h264", 0), ("mjpeg", 1)]
    result = _convert(tmp_path, src, ConvertOptions(speed="veryfast", boost="medium"))
    assert result.ok, (result.reason, result.detail)
    assert video_streams(result.new_path) == [("hevc", 0)]
    assert probe(result.new_path).audio_tracks == 2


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
    assert res.detail
    assert src.read_bytes() == original


@pytest.mark.parametrize("damaged_input", [False, True])
def test_playback_timestamp_error_only_suggests_clean_copy_for_damaged_input(
        tmp_path, monkeypatch, damaged_input):
    src = _clip(tmp_path / "a.mp4", "24000/1001")
    encoded_output = _clip(tmp_path / "output.mp4", "24000/1001").read_bytes()
    if damaged_input:
        positions = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
             "-show_entries", "packet=pos", "-of", "csv=p=0", str(src)],
            check=True, capture_output=True, text=True).stdout.splitlines()
        with src.open("r+b") as file:
            file.seek(int(positions[30]))
            file.write(bytes(4))
    source = src.read_bytes()

    def fake_encode(cmd, *_args):
        Path(cmd[-1]).write_bytes(encoded_output)
        return cv.EncodeOutcome(0, "", False)

    error = "Application provided invalid, non monotonically increasing dts"
    monkeypatch.setattr(cv, "_playback_problem", lambda *a, **k: error)
    result = convert_file(src, "copy", "cpu", tmp_path / "temp", False, 2,
                          run_encode=fake_encode, full_check=True)
    assert not result.ok
    assert error in result.detail
    expected = "clean copy" if damaged_input else "timestamp error"
    assert expected in result.reason
    assert ("Original file:" in result.detail) == damaged_input
    assert src.read_bytes() == source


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
