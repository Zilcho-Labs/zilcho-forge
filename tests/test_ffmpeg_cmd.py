from pathlib import Path

import pytest

from zilcho_forge.ffmpeg_cmd import build_command, quality_controls
from zilcho_forge.hardware import hw_filter, hw_init_args
from zilcho_forge.options import ConvertOptions

SRC = Path("/media/in.mkv")
DST = Path("/media/out.mkv")


def _after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


@pytest.mark.parametrize(("encoder", "flag", "metric"), [
    ("cpu", "-crf", "CRF"), ("qsv", "-global_quality", "Global Quality"),
    ("nvenc", "-cq", "CQ"), ("vaapi", "-qp", "QP"),
])
def test_exact_encoder_quality_reaches_ffmpeg(encoder, flag, metric):
    options = ConvertOptions(quality_value=19)
    assert ConvertOptions.from_json(options.to_json()) == options
    cmd = build_command(SRC, DST, "hevc", encoder, 2, options=options)
    assert _after(cmd, flag) == "19"
    control = quality_controls()[encoder]["hevc"]
    default = build_command(SRC, DST, "hevc", encoder, 2)
    assert control["metric"] == metric and control["presets"]["balanced"] == int(_after(default, flag))


def test_cpu_h265_args():
    cmd = build_command(SRC, DST, "hevc", "cpu", 4)
    assert cmd[0] == "ffmpeg"
    assert _after(cmd, "-c:v") == "libx265"
    assert _after(cmd, "-crf") == "22"
    assert _after(cmd, "-preset") == "medium"
    assert _after(cmd, "-threads") == "4"
    assert cmd[-1] == str(DST)
    assert "-vf" not in cmd


def test_paths_with_spaces_stay_single_args():
    src = Path("/media/My Show/ep 1.mkv")
    dst = Path("/media/My Show/ep 1 out.mkv")
    cmd = build_command(src, dst, "h264", "cpu", 2)
    assert str(src) in cmd
    assert cmd[-1] == str(dst)


def test_maps_playable_video_audio_subtitles_and_attachments():
    cmd = build_command(SRC, DST, "hevc", "cpu", 2)
    i = cmd.index("-map")
    assert cmd[i:i + 8] == ["-map", "0:V", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?"]
    assert _after(cmd, "-c:a") == "copy"
    assert _after(cmd, "-c:s") == "copy"
    assert _after(cmd, "-map_metadata") == "0"


def test_qsv_uses_hevc_qsv():
    cmd = build_command(SRC, DST, "hevc", "qsv", 2, device="/dev/dri/renderD128")
    assert _after(cmd, "-c:v") == "hevc_qsv"
    assert _after(cmd, "-global_quality") == "24"
    assert "-vf" in cmd


def test_qsv_includes_hw_init_args():
    init = hw_init_args("qsv", "/dev/dri/renderD128")
    cmd = build_command(SRC, DST, "hevc", "qsv", 2, device="/dev/dri/renderD128")
    i = cmd.index(init[0])
    assert cmd[i:i + len(init)] == init
    assert i < cmd.index("-i")


def test_av1_qsv():
    cmd = build_command(SRC, DST, "av1", "qsv", 2, device="/dev/dri/renderD128")
    assert _after(cmd, "-c:v") == "av1_qsv"
    assert _after(cmd, "-global_quality") == "28"


def test_copy_has_no_encoder_or_hw():
    cmd = build_command(SRC, DST, "copy", "qsv", 2, device="/dev/dri/renderD128")
    assert _after(cmd, "-c:v") == "copy"
    assert "-vf" not in cmd
    assert "-init_hw_device" not in cmd
    assert "-global_quality" not in cmd


def test_non_mkv_rejected():
    with pytest.raises(ValueError):
        build_command(SRC, Path("/media/out.mp4"), "hevc", "cpu", 2)


def test_unknown_codec_or_encoder_rejected():
    with pytest.raises(ValueError):
        build_command(SRC, DST, "vp9", "cpu", 2)
    with pytest.raises(ValueError):
        build_command(SRC, DST, "hevc", "magic", 2)


def test_ten_bit_cpu_hevc():
    cmd = build_command(SRC, DST, "hevc", "cpu", 2, bit_depth=10)
    assert _after(cmd, "-pix_fmt") == "yuv420p10le"


def test_every_element_is_str():
    cmd = build_command(SRC, DST, "hevc", "vaapi", 3, device="/dev/dri/renderD128")
    assert all(isinstance(a, str) for a in cmd)


DEV = "/dev/dri/renderD128"


def test_filter_string_matches_hw_filter():
    for enc in ("qsv", "vaapi"):
        for depth in (8, 10):
            cmd = build_command(SRC, DST, "hevc", enc, 2, device=DEV, bit_depth=depth)
            assert _after(cmd, "-vf") == hw_filter(enc, depth)


def test_qsv_vaapi_ten_bit_use_p010_not_nv12():
    for enc in ("qsv", "vaapi"):
        cmd = build_command(SRC, DST, "hevc", enc, 2, device=DEV, bit_depth=10)
        vf = _after(cmd, "-vf")
        assert "p010" in vf and "nv12" not in vf
        assert _after(cmd, "-profile:v") == "main10"
    assert _after(build_command(SRC, DST, "av1", "qsv", 2, device=DEV, bit_depth=10), "-vf").startswith("format=p010le")


def test_eight_bit_hardware_unchanged():
    cmd = build_command(SRC, DST, "hevc", "qsv", 2, device=DEV)
    assert _after(cmd, "-vf") == "format=nv12,hwupload=extra_hw_frames=64,format=qsv"
    assert "-profile:v" not in cmd and "-pix_fmt" not in cmd


def test_nvenc_ten_bit():
    cmd = build_command(SRC, DST, "hevc", "nvenc", 2, bit_depth=10)
    assert _after(cmd, "-pix_fmt") == "p010le"
    assert _after(cmd, "-profile:v") == "main10"
    assert "-vf" not in cmd


@pytest.mark.parametrize("enc", ["qsv", "vaapi", "nvenc"])
def test_hardware_h264_ten_bit_raises(enc):
    with pytest.raises(ValueError, match="10-bit H.264"):
        build_command(SRC, DST, "h264", enc, 2, device=DEV, bit_depth=10)


@pytest.mark.parametrize("codec", ["h264", "hevc", "av1"])
def test_cpu_ten_bit_pix_fmt(codec):
    cmd = build_command(SRC, DST, codec, "cpu", 2, bit_depth=10)
    assert _after(cmd, "-pix_fmt") == "yuv420p10le"
    assert ("-profile:v" in cmd) == (codec == "h264")
    if codec == "h264":
        assert _after(cmd, "-profile:v") == "high10"


@pytest.mark.parametrize("enc,codec,name,flag,val", [
    ("nvenc", "h264", "h264_nvenc", "-cq", "22"),
    ("nvenc", "av1", "av1_nvenc", "-cq", "28"),
    ("vaapi", "h264", "h264_vaapi", "-qp", "22"),
    ("vaapi", "av1", "av1_vaapi", "-qp", "28"),
    ("vaapi", "hevc", "hevc_vaapi", "-qp", "24"),
    ("nvenc", "hevc", "hevc_nvenc", "-cq", "24"),
])
def test_hardware_codec_flags(enc, codec, name, flag, val):
    cmd = build_command(SRC, DST, codec, enc, 2, device=DEV)
    assert _after(cmd, "-c:v") == name
    assert _after(cmd, flag) == val
    assert all(isinstance(a, str) for a in cmd)


def test_copy_keeps_metadata_map():
    cmd = build_command(SRC, DST, "copy", "cpu", 2)
    assert _after(cmd, "-map_metadata") == "0"


def test_colour_tags_all_encoders():
    colour = {"color_primaries": "bt2020", "color_trc": "smpte2084", "colorspace": "bt2020nc"}
    for enc, codec in (("cpu", "h264"), ("cpu", "av1"), ("qsv", "hevc"), ("nvenc", "av1"), ("vaapi", "hevc")):
        cmd = build_command(SRC, DST, codec, enc, 2, device=DEV, colour=colour)
        assert _after(cmd, "-color_primaries") == "bt2020"
        assert _after(cmd, "-colorspace") == "bt2020nc"


def test_subtitle_modes():
    assert _after(build_command(SRC, DST, "hevc", "cpu", 2), "-c:s") == "copy"
    assert _after(build_command(SRC, DST, "hevc", "cpu", 2, subtitle_mode="srt"), "-c:s") == "srt"
    assert _after(build_command(SRC, DST, "copy", "cpu", 2, subtitle_mode="srt"), "-c:s") == "srt"


def test_mov_text_subtitles_are_converted_up_front_without_a_plan():
    cmd = build_command(SRC, DST, "hevc", "cpu", 2,
                        subtitle_codecs=["subrip", "mov_text", "hdmv_pgs_subtitle"])
    assert _after(cmd, "-c:s") == "copy" and _after(cmd, "-c:s:1") == "srt"
    assert cmd.index("-c:s:1") > cmd.index("-c:s")  # the per-track choice must come last
    assert "-c:s:0" not in cmd and "-c:s:2" not in cmd


def test_svtav1_threads():
    assert _after(build_command(SRC, DST, "av1", "cpu", 6), "-svtav1-params") == "lp=6"


def test_cpu_hevc_caps_thread_pools():
    cmd = build_command(SRC, DST, "hevc", "cpu", 4)
    assert _after(cmd, "-x265-params") == "log-level=error:pools=4:frame-threads=2"
    cmd = build_command(SRC, DST, "hevc", "cpu", 1)
    assert _after(cmd, "-x265-params") == "log-level=error:pools=1:frame-threads=1"


def test_decoder_threads_before_input_and_after_hw_init():
    cmd = build_command(SRC, DST, "hevc", "cpu", 3)
    assert cmd.index("-threads") < cmd.index("-i") and cmd[cmd.index("-threads") + 1] == "3"
    cmd = build_command(SRC, DST, "hevc", "vaapi", 3, device="/dev/dri/renderD128")
    assert cmd.index("-init_hw_device") < cmd.index("-threads") < cmd.index("-i")
    h264 = build_command(SRC, DST, "h264", "cpu", 3)
    assert "pools" not in " ".join(h264) and h264[-3:-1] == ["-threads", "3"]


# ---- speed and quality options ------------------------------------------

@pytest.mark.parametrize("enc", ["cpu", "qsv", "nvenc", "vaapi"])
@pytest.mark.parametrize("codec", ["h264", "hevc", "av1", "copy"])
def test_default_options_give_todays_command(enc, codec):
    assert build_command(SRC, DST, codec, enc, 2, device=DEV, options=ConvertOptions()) \
        == build_command(SRC, DST, codec, enc, 2, device=DEV)


def test_default_hevc_commands():
    o = ConvertOptions()
    assert build_command(SRC, DST, "hevc", "cpu", 4, options=o) == [
        "ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1",
        "-threads", "4", "-i", str(SRC), "-map", "0:V", "-map", "0:a?", "-map", "0:s?",
        "-map", "0:t?", "-map_metadata", "0",
        "-c:v", "libx265", "-crf", "22", "-preset", "medium",
        "-x265-params", "log-level=error:pools=4:frame-threads=2",
        "-c:a", "copy", "-c:s", "copy", "-threads", "4", str(DST)]
    qsv = build_command(SRC, DST, "hevc", "qsv", 2, device=DEV, options=o)
    assert "-preset" not in qsv


@pytest.mark.parametrize("enc,codec,flag,base", [
    ("cpu", "h264", "-crf", 20), ("cpu", "hevc", "-crf", 22), ("cpu", "av1", "-crf", 30),
    ("qsv", "h264", "-global_quality", 22), ("qsv", "hevc", "-global_quality", 24),
    ("qsv", "av1", "-global_quality", 28),
    ("nvenc", "h264", "-cq", 22), ("nvenc", "hevc", "-cq", 24), ("nvenc", "av1", "-cq", 28),
    ("vaapi", "h264", "-qp", 22), ("vaapi", "hevc", "-qp", 24), ("vaapi", "av1", "-qp", 28),
])
@pytest.mark.parametrize("quality,offset", [
    ("smallest", 4), ("smaller", 2), ("balanced", 0), ("better", -2), ("best", -4)])
def test_quality_offsets(enc, codec, flag, base, quality, offset):
    cmd = build_command(SRC, DST, codec, enc, 2, device=DEV,
                        options=ConvertOptions(quality=quality))
    assert _after(cmd, flag) == str(base + offset)


@pytest.mark.parametrize("speed,svt,nv", [
    ("veryfast", "10", "p1"), ("fast", "8", "p3"), ("medium", "6", "p5"),
    ("slow", "4", "p6"), ("veryslow", "2", "p7")])
def test_speed_presets(speed, svt, nv):
    o = ConvertOptions(speed=speed)
    for codec in ("h264", "hevc"):
        assert _after(build_command(SRC, DST, codec, "cpu", 2, options=o), "-preset") == speed
    assert _after(build_command(SRC, DST, "av1", "cpu", 2, options=o), "-preset") == svt
    for codec in ("h264", "hevc", "av1"):
        assert _after(build_command(SRC, DST, codec, "nvenc", 2, options=o), "-preset") == nv
        qsv = build_command(SRC, DST, codec, "qsv", 2, device=DEV, options=o)
        if speed == "medium":
            assert "-preset" not in qsv
        else:
            assert _after(qsv, "-preset") == speed
        assert "-preset" not in build_command(SRC, DST, codec, "vaapi", 2, device=DEV, options=o)


def test_options_do_not_leak_between_calls():
    build_command(SRC, DST, "hevc", "cpu", 2, options=ConvertOptions("veryslow", "smallest"))
    cmd = build_command(SRC, DST, "hevc", "cpu", 2)
    assert (_after(cmd, "-crf"), _after(cmd, "-preset")) == ("22", "medium")
