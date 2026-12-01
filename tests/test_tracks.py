"""Which tracks are kept, how subtitle files beside a video are found, and the ffmpeg mapping."""
import os
import struct
import subprocess
from pathlib import Path

import pytest

from tests.media import make_multitrack, make_video
from zilcho_forge.convert import verify
from zilcho_forge.ffmpeg_cmd import build_command
from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import Track, probe
from zilcho_forge.tracks import Sidecar, TrackPlan, find_sidecars, plan_tracks

SRT = "1\n00:00:00,000 --> 00:00:01,000\nhello\n"


def _touch(folder, *names):
    for n in names:
        (folder / n).write_text(SRT, encoding="utf-8")


def _found(video):
    return {s.path.name: (s.language, s.forced, s.sdh) for s in find_sidecars(video)}


# ---- finding subtitle files ---------------------------------------------

def test_sidecar_names_and_tokens(tmp_path):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    _touch(tmp_path, "Movie.srt", "Movie.en.srt", "Movie.fr.forced.ass", "Movie.eng.sdh.ssa",
           "Movie.en.cc.SRT", "Movie.hi.srt", "Movie.en.hi.srt", "Movie.hi.forced.srt",
           "Movie.ja.AI.srt")
    assert _found(video) == {
        "Movie.srt": ("und", False, False),
        "Movie.en.srt": ("eng", False, False),
        "Movie.fr.forced.ass": ("fre", True, False),
        "Movie.eng.sdh.ssa": ("eng", False, True),
        "Movie.en.cc.SRT": ("eng", False, True),
        "Movie.hi.srt": ("hin", False, False),       # "hi" alone is Hindi
        "Movie.en.hi.srt": ("eng", False, True),     # after a language it means hearing-impaired
        "Movie.hi.forced.srt": ("hin", True, False),
        "Movie.ja.AI.srt": ("jpn", False, False),
    }


def test_other_files_are_not_sidecars(tmp_path):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    _touch(tmp_path, "Movie 2.srt", "Movie2.srt", "Movie-en.srt", "Other.srt", "Movie.sub",
           "Movie.en.txt", "Movie.srt.bak")
    (tmp_path / "Movie.en.srt").mkdir()
    assert find_sidecars(video) == []


def test_a_neighbour_video_keeps_its_own_subtitles(tmp_path):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    (tmp_path / "Movie.2.mp4").write_bytes(b"")
    _touch(tmp_path, "Movie.en.srt", "Movie.2.srt", "Movie.2.en.srt")
    assert list(_found(video)) == ["Movie.en.srt"]
    assert sorted(_found(tmp_path / "Movie.2.mp4")) == ["Movie.2.en.srt", "Movie.2.srt"]


def test_symlinked_sidecars_are_skipped(tmp_path):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    _touch(tmp_path, "elsewhere.srt")
    try:
        os.symlink(tmp_path / "elsewhere.srt", tmp_path / "Movie.en.srt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    assert find_sidecars(video) == []


def test_missing_folder_has_no_sidecars(tmp_path):
    assert find_sidecars(tmp_path / "nowhere" / "Movie.mkv") == []


# ---- the plan -------------------------------------------------------------

def _t(index, kind, lang, default=False, channels=2, codec="aac"):
    return Track(index, kind, lang, codec, channels if kind == "audio" else 0, False, default, "")


TRACKS = (_t(1, "audio", "jpn"), _t(2, "audio", "eng", default=True), _t(3, "audio", "und"),
          _t(4, "subtitle", "eng", codec="subrip"), _t(5, "subtitle", "und", codec="subrip"))


def _idx(tracks):
    return [t.index for t in tracks]


def test_default_options_keep_everything():
    plan = plan_tracks(TRACKS, [Sidecar(Path("a.en.srt"), "eng", False, False)], ConvertOptions())
    assert _idx(plan.audio) == [1, 2, 3] and _idx(plan.subtitles) == [4, 5]
    assert plan.packed == [] and plan.effect is None and plan.warnings == []
    assert (plan.expected_audio, plan.expected_subtitles) == (3, 2)


def test_language_lists_keep_only_those_and_und_only_if_listed():
    plan = plan_tracks(TRACKS, [], ConvertOptions(audio_langs=("eng",), sub_langs=("und",)))
    assert _idx(plan.audio) == [2] and _idx(plan.subtitles) == [5]
    plan = plan_tracks(TRACKS, [], ConvertOptions(audio_langs=("en", "und"), sub_langs=()))
    assert _idx(plan.audio) == [2, 3] and plan.subtitles == []
    # a code that means nothing must not quietly stand for "unknown"
    plan = plan_tracks(TRACKS, [], ConvertOptions(sub_langs=("qqq", "eng")))
    assert _idx(plan.subtitles) == [4]


@pytest.mark.parametrize("langs", [(), ("ger",)])
def test_no_audio_left_keeps_all_and_says_so(langs):
    plan = plan_tracks(TRACKS, [], ConvertOptions(audio_langs=langs))
    assert _idx(plan.audio) == [1, 2, 3]
    assert len(plan.warnings) == 1 and "audio" in plan.warnings[0]


def test_a_file_without_audio_gets_no_warning_and_no_effect():
    plan = plan_tracks((), [], ConvertOptions(audio_langs=("eng",), level_audio=True))
    assert plan.audio == [] and plan.effect is None and plan.warnings == []


def test_sidecars_packed_only_when_asked_and_language_kept():
    cars = [Sidecar(Path("a.en.srt"), "eng", False, False),
            Sidecar(Path("a.fr.srt"), "fre", False, False)]
    assert plan_tracks(TRACKS, cars, ConvertOptions(sub_langs=("eng",))).packed == []
    plan = plan_tracks(TRACKS, cars, ConvertOptions(pack_subtitles=True, sub_langs=("eng",)))
    assert plan.packed == cars[:1] and plan.expected_subtitles == 2
    assert plan_tracks(TRACKS, cars, ConvertOptions(pack_subtitles=True)).packed == cars


@pytest.mark.parametrize("opts", [ConvertOptions(level_audio=True), ConvertOptions(boost="low")])
def test_effect_uses_default_else_first_kept_audio(opts):
    plan = plan_tracks(TRACKS, [], opts)
    assert plan.effect.index == 2 and plan.expected_audio == 4
    plan = plan_tracks(TRACKS[:1] + TRACKS[2:3], [], opts)
    assert plan.effect.index == 1 and plan.expected_audio == 3


# ---- the command ------------------------------------------------------------

def _pairs(cmd, flag):
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == flag]


def _cmd(plan, options=None, duration_s=10.0):
    return build_command(Path("/m/a.mkv"), Path("/t/a.mkv"), "hevc", "cpu", 2,
                         options=options, plan=plan, duration_s=duration_s)


def test_no_plan_keeps_todays_mapping():
    cmd = _cmd(None)
    assert _pairs(cmd, "-map") == ["0:V", "0:a?", "0:s?", "0:t?"] and "-t" not in cmd


def test_plan_maps_each_kept_track():
    plan = TrackPlan([TRACKS[1]], [_t(4, "subtitle", "eng", codec="mov_text"), TRACKS[4]],
                     [], None, [])
    cmd = _cmd(plan)
    assert _pairs(cmd, "-map") == ["0:V", "0:2", "0:4", "0:5", "0:t?"]
    assert _pairs(cmd, "-c:s") == ["copy"] and _pairs(cmd, "-c:s:0") == ["srt"]
    assert "-c:s:1" not in cmd and "-t" not in cmd


def test_packed_files_are_extra_inputs_cut_at_the_video_length():
    cars = [Sidecar(Path("/m/a.en.srt"), "eng", True, False),
            Sidecar(Path("/m/a.fr.ssa"), "fre", False, True)]
    plan = TrackPlan([TRACKS[1]], [TRACKS[3]], cars, None, [])
    cmd = _cmd(plan, duration_s=10.0)
    assert _pairs(cmd, "-i") == [str(Path(p)) for p in ("/m/a.mkv", "/m/a.en.srt", "/m/a.fr.ssa")]
    assert _pairs(cmd, "-f") == ["srt", "ass"]  # never let ffmpeg guess what a text file is
    # the limit belongs to each subtitle input only: an output limit would cut the video
    # short whenever the file states the wrong length
    assert _pairs(cmd, "-t") == ["10.050", "10.050"]
    first = cmd.index("-i")
    assert all(first < i < max(n for n, a in enumerate(cmd) if a == "-i")
               for i, a in enumerate(cmd) if a == "-t")
    assert all(cmd[i + 2] == "-i" for i, a in enumerate(cmd) if a == "-t")
    assert all("10.050/TB" in b for b in (_pairs(cmd, "-bsf:s:1") + _pairs(cmd, "-bsf:s:2")))
    assert _pairs(cmd, "-map") == ["0:V", "0:2", "0:4", "1:0", "2:0", "0:t?"]
    assert _pairs(cmd, "-metadata:s:s:1") == ["language=eng"]
    assert _pairs(cmd, "-metadata:s:s:2") == ["language=fre"]
    assert _pairs(cmd, "-disposition:s:1") == ["forced"]
    assert _pairs(cmd, "-disposition:s:2") == ["hearing_impaired"]


@pytest.mark.parametrize("duration", [None, 0.0])
def test_packing_needs_a_known_length(duration):
    plan = TrackPlan([], [], [Sidecar(Path("/m/a.srt"), "und", False, False)], None, [])
    with pytest.raises(ValueError):
        _cmd(plan, duration_s=duration)


@pytest.mark.parametrize("channels,rate", [(1, "192k"), (2, "192k"), (6, "384k")])
def test_effect_track_arguments(channels, rate):
    track = _t(2, "audio", "eng", channels=channels)
    opts = ConvertOptions(level_audio=True, boost="medium")
    cmd = _cmd(TrackPlan([TRACKS[0], track], [], [], track, []), opts)
    assert _pairs(cmd, "-map") == ["0:V", "0:1", "0:2", "0:2", "0:t?"]
    assert _pairs(cmd, "-c:a") == ["copy"] and _pairs(cmd, "-c:a:2") == ["aac"]
    assert _pairs(cmd, "-b:a:2") == [rate]
    assert _pairs(cmd, "-filter:a:2") == [
        "volume=6dB,alimiter=limit=0.95,dynaudnorm=f=250:g=15:p=0.9:m=6"]
    assert _pairs(cmd, "-disposition:a:0") == ["-default"]
    assert _pairs(cmd, "-disposition:a:1") == ["-default"]
    assert _pairs(cmd, "-disposition:a:2") == ["default"]
    assert "6 dB" in _pairs(cmd, "-metadata:s:a:2")[0]


def test_each_effect_alone():
    track = TRACKS[1]
    plan = TrackPlan([track], [], [], track, [])
    assert _pairs(_cmd(plan, ConvertOptions(level_audio=True)), "-filter:a:1") == [
        "dynaudnorm=f=150:g=15"]
    assert _pairs(_cmd(plan, ConvertOptions(boost="high")), "-filter:a:1") == [
        "volume=9dB,alimiter=limit=0.95"]


# ---- verification -------------------------------------------------------------

def test_verify_with_a_plan_needs_exact_counts(tmp_path):
    src = probe(make_multitrack(tmp_path / "a.mkv"))
    keep_all = plan_tracks(src.tracks, [], ConvertOptions())
    assert verify(src, src, "h264", keep_all) == []
    fewer = plan_tracks(src.tracks, [], ConvertOptions(audio_langs=("eng",), sub_langs=()))
    problems = " ".join(verify(src, src, "h264", fewer))  # extra tracks are wrong too
    assert "audio" in problems and "subtitle" in problems


# ---- real ffmpeg --------------------------------------------------------------

def _run(src, dst, options, codec="hevc"):
    info = probe(src)
    plan = plan_tracks(info.tracks, find_sidecars(src), options)
    cmd = build_command(src, dst, codec, "cpu", 2, options=options, plan=plan,
                        duration_s=info.duration_s)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    out = probe(dst)
    assert verify(info, out, codec, plan) == []
    return info, out, plan


def _of(info, kind):
    return [t for t in info.tracks if t.kind == kind]


def _packets(path, stream):
    """A checksum of one stream's packets, to show it was copied untouched."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", stream, "-c", "copy", "-f", "md5", "-"],
        capture_output=True, text=True, check=True).stdout


def _text(path, stream="0:s:0"):
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", stream, "-f", "srt", "-"],
        capture_output=True, text=True, encoding="utf-8", check=True).stdout


def test_dropping_japanese_leaves_only_english(tmp_path):
    src = make_multitrack(tmp_path / "a.mkv")
    _, out, _ = _run(src, tmp_path / "out.mkv", ConvertOptions(audio_langs=("eng",)))
    assert [t.language for t in _of(out, "audio")] == ["eng"]
    assert [t.language for t in _of(out, "subtitle")] == ["eng"]


def test_unticking_all_audio_keeps_all_and_warns(tmp_path):
    src = make_multitrack(tmp_path / "a.mkv")
    _, out, plan = _run(src, tmp_path / "out.mkv", ConvertOptions(audio_langs=()))
    assert [t.language for t in _of(out, "audio")] == ["eng", "jpn"]
    assert plan.warnings


def test_packed_sidecar_becomes_an_english_track(tmp_path):
    src = make_video(tmp_path / "x.mkv")
    (tmp_path / "x.en.srt").write_text(
        "﻿1\n00:00:01,200 --> 00:00:01,800\ncafé\n", encoding="utf-8")
    _, out, _ = _run(src, tmp_path / "y.mkv", ConvertOptions(pack_subtitles=True))
    assert [t.language for t in _of(out, "subtitle")] == ["eng"]
    text = _text(tmp_path / "y.mkv")
    assert "00:00:01,200 --> 00:00:01,800" in text and "café" in text  # timing is unchanged


@pytest.mark.parametrize("cues", [
    SRT + "\n2\n00:05:00,000 --> 00:05:01,000\nlate\n",           # starts after the end
    SRT + "\n2\n00:00:01,500 --> 00:01:40,000\nlingers\n",        # starts inside, ends far past
])
def test_cue_past_the_end_still_passes(tmp_path, cues):
    src = make_video(tmp_path / "x.mkv")
    (tmp_path / "x.srt").write_text(cues, encoding="utf-8")
    # Compare with the same conversion without packing: some ffmpeg versions report a slightly
    # longer length for any re-made file, which is not something the subtitles added.
    _, plain, _ = _run(src, tmp_path / "plain.mkv", ConvertOptions())
    _, out, _ = _run(src, tmp_path / "y.mkv", ConvertOptions(pack_subtitles=True))
    assert out.duration_s <= plain.duration_s + 0.1


def test_ass_and_ssa_sidecars_pack(tmp_path):
    src = make_video(tmp_path / "x.mkv")
    ass = ("[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
           "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
           "Dialogue: 0,0:00:00.20,0:00:09.00,Default,,0,0,0,,yo\n")
    (tmp_path / "x.de.forced.ass").write_text(ass, encoding="utf-8")
    _, out, _ = _run(src, tmp_path / "y.mkv", ConvertOptions(pack_subtitles=True))
    (track,) = _of(out, "subtitle")
    assert (track.language, track.codec, track.forced) == ("ger", "ass", True)


def test_mov_text_is_converted_per_stream(tmp_path):
    srt = tmp_path / "s.txt"
    srt.write_text(SRT, encoding="utf-8")
    src = tmp_path / "x.mp4"
    base = make_video(tmp_path / "base.mkv")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(base), "-f", "srt", "-i", str(srt),
                    "-map", "0", "-map", "1", "-c", "copy", "-c:s", "mov_text", str(src)],
                   check=True, capture_output=True)
    _, out, _ = _run(src, tmp_path / "y.mkv", ConvertOptions(sub_langs=("und",)))
    assert [t.codec for t in _of(out, "subtitle")] == ["subrip"]


@pytest.mark.parametrize("codec", ["hevc", "copy"])
def test_effect_adds_one_default_aac_track_and_leaves_originals(tmp_path, codec):
    src = make_multitrack(tmp_path / "a.mkv")
    options = ConvertOptions(level_audio=True, boost="low")
    info = probe(src)
    plan = plan_tracks(info.tracks, [], options)
    cmd = build_command(src, tmp_path / "out.mkv", codec, "cpu", 2, options=options, plan=plan,
                        duration_s=info.duration_s)
    subprocess.run(cmd, check=True, capture_output=True)
    out = probe(tmp_path / "out.mkv")
    assert verify(info, out, "h264" if codec == "copy" else codec, plan) == []
    audio = _of(out, "audio")
    assert [t.default for t in audio] == [False, False, True]
    assert (audio[2].codec, audio[2].language) == ("aac", "eng")
    assert "3 dB" in audio[2].title and audio[1].title == "Original"
    for n in (0, 1):
        assert _packets(src, f"0:a:{n}") == _packets(tmp_path / "out.mkv", f"0:a:{n}")


def test_effect_on_surround_sound(tmp_path):
    src = tmp_path / "s.mkv"
    subprocess.run(["ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=2",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=5.1(side):d=2", "-t", "2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "ac3", str(src)],
                   check=True, capture_output=True)
    _, out, _ = _run(src, tmp_path / "y.mkv", ConvertOptions(boost="medium"))
    assert [(t.codec, t.channels) for t in _of(out, "audio")] == [("ac3", 6), ("aac", 6)]


def _state_wrong_length(path, seconds):
    """Overwrite the length written in an MKV header."""
    data = bytearray(path.read_bytes())
    at = data.index(b"\x44\x89\x88")  # the Duration element, an 8-byte float in milliseconds
    data[at + 3:at + 11] = struct.pack(">d", seconds * 1000.0)
    path.write_bytes(bytes(data))


def _frames(path):
    return int(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
         "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True).stdout.strip().strip(","))


@pytest.mark.parametrize("codec", ["hevc", "copy"])
def test_a_wrong_length_header_loses_nothing(tmp_path, codec):
    src = make_video(tmp_path / "x.mkv", seconds=10)
    _state_wrong_length(src, 5)
    assert probe(src).duration_s == pytest.approx(5.0)
    (tmp_path / "x.en.srt").write_text(SRT, encoding="utf-8")
    info = probe(src)
    options = ConvertOptions(pack_subtitles=True)
    plan = plan_tracks(info.tracks, find_sidecars(src), options)
    cmd = build_command(src, tmp_path / "y.mkv", codec, "cpu", 2, options=options, plan=plan,
                        duration_s=info.duration_s)
    subprocess.run(cmd, check=True, capture_output=True)
    assert _frames(tmp_path / "y.mkv") == _frames(src) == 100


def test_the_adjusted_track_is_replaced_cleanly_from_original(tmp_path):
    src = make_multitrack(tmp_path / "a.mkv")
    options = ConvertOptions(boost="medium")
    _, first, _ = _run(src, tmp_path / "one.mkv", options)
    assert [bool(t.forge) for t in _of(first, "audio")] == [False, False, True]
    _, second, plan = _run(tmp_path / "one.mkv", tmp_path / "two.mkv", ConvertOptions(boost="high"))
    assert plan.effect is not None and not plan.effect.forge
    assert any("Replaced the previous Forge audio track" in w for w in plan.warnings)
    assert [bool(t.forge) for t in _of(second, "audio")] == [False, False, True]
    assert [t.default for t in _of(second, "audio")] == [False, False, True]
    assert "9 dB" in _of(second, "audio")[2].title
    # Original tracks remain bit-for-bit untouched
    for n in (0, 1):
        assert _packets(src, f"0:a:{n}") == _packets(tmp_path / "two.mkv", f"0:a:{n}")
