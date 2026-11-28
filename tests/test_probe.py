import os
import subprocess
from pathlib import Path

import pytest

from tests.media import make_multitrack, make_video
from zilcho_forge.probe import ProbeError, Track, _parse, probe


def test_probe_reads_codec_duration_tracks(tmp_path):
    p = make_video(tmp_path / "a.mkv")
    info = probe(p)
    assert info.video_codec == "h264"
    assert (info.width, info.height) == (160, 90)
    assert info.duration_s == pytest.approx(2, abs=0.3)
    assert info.audio_tracks == 1
    assert info.subtitle_tracks == 0
    assert info.bit_depth == 8
    assert info.hdr is False and info.dolby_vision is False
    assert info.size_bytes == p.stat().st_size


def test_probe_counts_subtitles_and_no_audio(tmp_path):
    info = probe(make_video(tmp_path / "s.mkv", audio=False, subs=True))
    assert info.audio_tracks == 0
    assert info.subtitle_tracks == 1


def test_probe_hevc(tmp_path):
    assert probe(make_video(tmp_path / "h.mkv", codec="hevc")).video_codec == "hevc"


def test_probe_flags_hardlink(tmp_path):
    p = make_video(tmp_path / "a.mkv")
    assert probe(p).nlink == 1
    os.link(p, tmp_path / "b.mkv")
    assert probe(p).nlink == 2


def test_probe_accented_name_with_spaces(tmp_path):
    p = make_video(tmp_path / "Café Show S01E01.mkv")
    assert probe(p).video_codec == "h264"


def test_probe_corrupt_file_raises(tmp_path):
    p = tmp_path / "bad.mkv"
    p.write_bytes(os.urandom(2048))
    with pytest.raises(ProbeError):
        probe(p)


def test_probe_missing_file_raises(tmp_path):
    with pytest.raises(ProbeError):
        probe(tmp_path / "nope.mkv")


def test_probe_hdr_clip(tmp_path):
    info = probe(make_video(tmp_path / "hdr.mkv", hdr=True))
    assert info.hdr is True
    assert info.bit_depth == 10


def test_probe_normal_clip_not_hdr(tmp_path):
    assert probe(make_video(tmp_path / "n.mkv")).hdr is False


def _canned(**video):
    v = {"codec_type": "video", "codec_name": "hevc", "width": 160, "height": 90}
    v.update(video)
    return {"streams": [v], "format": {"duration": "2.0"}}


def _p(data):
    return _parse(data, Path("x.mkv"), 10, 1)


def test_parse_dolby_vision():
    d = _canned(side_data_list=[{"side_data_type": "DOVI configuration record"}])
    assert _p(d).dolby_vision is True
    assert _p(_canned(side_data_list=[{"side_data_type": "Mastering display metadata"}])).dolby_vision is False
    assert _p(_canned()).dolby_vision is False


def test_parse_hlg_is_hdr():
    assert _p(_canned(color_transfer="arib-std-b67")).hdr is True
    assert _p(_canned(color_transfer="bt709")).hdr is False


@pytest.mark.parametrize("bad", [[], "x", None, {"streams": "oops"}, {"streams": []},
                                 _canned(width="wide")])
def test_parse_malformed_raises_probe_error(bad):
    with pytest.raises(ProbeError):
        _p(bad)


def test_probe_timeout_raises(tmp_path, monkeypatch):
    p = make_video(tmp_path / "a.mkv")

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("ffprobe", 60)

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(ProbeError):
        probe(p)


def _dovi(profile, compat):
    return _canned(side_data_list=[{"side_data_type": "DOVI configuration record",
                                    "dv_profile": profile,
                                    "dv_bl_signal_compatibility_id": compat}])


def test_parse_dolby_vision_profiles():
    p5 = _p(_dovi(5, 0))
    assert (p5.dv_profile, p5.dv_bl_compat_id) == (5, 0)
    p81 = _p(_dovi(8, 1))
    assert (p81.dv_profile, p81.dv_bl_compat_id) == (8, 1)
    p7 = _p(_dovi(7, 6))
    assert (p7.dv_profile, p7.dv_bl_compat_id) == (7, 6)
    plain = _p(_canned())
    assert plain.dv_profile is None and plain.dv_bl_compat_id is None


def test_probe_lists_audio_and_subtitle_tracks(tmp_path):
    info = probe(make_multitrack(tmp_path / "m.mkv"))
    assert [(t.index, t.kind, t.language) for t in info.tracks] == [
        (1, "audio", "eng"), (2, "audio", "jpn"), (3, "subtitle", "eng")]
    eng, jpn, sub = info.tracks
    assert (eng.codec, eng.channels, eng.default, eng.forced) == ("aac", 1, True, False)
    assert (jpn.title, jpn.default) == ("Original", False)
    assert (sub.codec, sub.channels, sub.forced) == ("subrip", 0, True)
    assert (info.audio_tracks, info.subtitle_tracks) == (2, 1)


def test_parse_track_defaults_and_tag_case():
    d = _canned()
    d["streams"] += [{"index": 1, "codec_type": "audio"},
                     {"index": 2, "codec_type": "subtitle", "codec_name": "ass",
                      "tags": {"LANGUAGE": "fr", "TITLE": "Signs"}},
                     {"index": 3, "codec_type": "attachment"}]
    assert _p(d).tracks == (Track(1, "audio", "und", "", 0, False, False, ""),
                            Track(2, "subtitle", "fre", "ass", 0, False, False, "Signs"))
    assert _p(_canned()).tracks == ()
