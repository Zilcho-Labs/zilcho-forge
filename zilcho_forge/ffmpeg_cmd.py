"""Build the ffmpeg argument list for one transcode (always a list, never a shell string).

Known v1 limitation: HEVC HDR10 static mastering metadata (master-display / MaxCLL)
is not carried over; only the colour primaries/transfer/matrix tags are preserved.
"""
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from .audio import format_db
from .hardware import hw_filter, hw_init_args, pixel_format_args
from .options import BOOSTS, QUALITY_MAX, QUALITY_MIN, ConvertOptions
from .probe import FORGE_TAG
from .tracks import SUBTITLE_TAIL_S, TrackPlan

_CPU = {
    "h264": ["libx264", "-crf", "20", "-preset", "medium"],
    "hevc": ["libx265", "-crf", "22", "-preset", "medium", "-x265-params", "log-level=error"],
    "av1": ["libsvtav1", "-crf", "30", "-preset", "6"],
}
_QSV = {
    "h264": ["h264_qsv", "-global_quality", "22"],
    "hevc": ["hevc_qsv", "-global_quality", "24"],
    "av1": ["av1_qsv", "-global_quality", "28"],
}
_NVENC = {
    "h264": ["h264_nvenc", "-cq", "22", "-preset", "p5"],
    "hevc": ["hevc_nvenc", "-cq", "24", "-preset", "p5"],
    "av1": ["av1_nvenc", "-cq", "28", "-preset", "p5"],
}
_VAAPI = {
    "h264": ["h264_vaapi", "-qp", "22"],
    "hevc": ["hevc_vaapi", "-qp", "24"],
    "av1": ["av1_vaapi", "-qp", "28"],
}
_ENCODERS = {"cpu": _CPU, "qsv": _QSV, "nvenc": _NVENC, "vaapi": _VAAPI}
# Added to the CRF / global_quality / cq / qp numbers above; lower means better and bigger.
_QUALITY_OFFSET = {"smallest": 4, "smaller": 2, "balanced": 0, "better": -2, "best": -4}
_QUALITY_FLAGS = ("-crf", "-global_quality", "-cq", "-qp")
_QUALITY_LABELS = dict(zip(_QUALITY_FLAGS, ("CRF", "Global Quality", "CQ", "QP")))
_SVT_PRESET = {"veryfast": "10", "fast": "8", "medium": "6", "slow": "4", "veryslow": "2"}
_NVENC_PRESET = {"veryfast": "p1", "fast": "p3", "medium": "p5", "slow": "p6", "veryslow": "p7"}
_COLOUR_FLAGS = {
    "color_primaries": "-color_primaries",
    "color_trc": "-color_trc",
    "colorspace": "-colorspace",
}


def quality_controls() -> dict:
    """UI controls derived from the same defaults used to build the command."""
    controls = {}
    for encoder, codecs in _ENCODERS.items():
        controls[encoder] = {}
        for codec, args in codecs.items():
            index = next(i for i, arg in enumerate(args) if arg in _QUALITY_FLAGS)
            default = int(args[index + 1])
            controls[encoder][codec] = {
                "min": QUALITY_MIN, "max": QUALITY_MAX, "metric": _QUALITY_LABELS[args[index]],
                "presets": {k: default + offset for k, offset in _QUALITY_OFFSET.items()},
            }
    return controls


def _video_args(codec: str, encoder_id: str, options: ConvertOptions) -> list[str]:
    """The encoder arguments for this codec with the chosen quality and speed applied."""
    args = list(_ENCODERS[encoder_id][codec])
    i = next(i for i, a in enumerate(args) if a in _QUALITY_FLAGS) + 1
    value = options.quality_value
    args[i] = str(value if value is not None else int(args[i]) + _QUALITY_OFFSET[options.quality])
    speed = options.speed
    if encoder_id == "cpu":
        args[args.index("-preset") + 1] = _SVT_PRESET[speed] if codec == "av1" else speed
    elif encoder_id == "nvenc":
        args[args.index("-preset") + 1] = _NVENC_PRESET[speed]
    elif encoder_id == "qsv" and speed != "medium":
        args += ["-preset", speed]
    return args  # VAAPI has no speed setting


def _map_args(plan: TrackPlan) -> list[str]:
    """Picture, then each kept audio track (the adjusted copy last), subtitles, attachments."""
    # Uppercase V selects video streams without embedded cover images.
    args = ["-map", "0:V"]
    for t in plan.audio + ([plan.effect] if plan.effect else []):
        args += ["-map", f"0:{t.index}"]
    for t in plan.subtitles:
        args += ["-map", f"0:{t.index}"]
    for n in range(1, len(plan.packed) + 1):
        args += ["-map", f"{n}:0"]
    return args + ["-map", "0:t?"]


def _mkv_subtitle_args(codecs: Sequence[str]) -> list[str]:
    """Convert the subtitle tracks MKV cannot hold (the usual MP4 kind). `codecs` lists the
    output's subtitle tracks in order."""
    return [a for n, codec in enumerate(codecs) if codec == "mov_text"
            for a in (f"-c:s:{n}", "srt")]


def _subtitle_args(plan: TrackPlan, duration_s: float | None) -> list[str]:
    args = _mkv_subtitle_args([t.codec for t in plan.subtitles])
    for n, car in enumerate(plan.packed, start=len(plan.subtitles)):
        flags = [name for name, on in (("forced", car.forced), ("hearing_impaired", car.sdh))
                 if on]
        end = duration_s + SUBTITLE_TAIL_S
        if car.digest:
            args += [f"-metadata:s:s:{n}", f"{FORGE_TAG}={car.digest}"]
        args += [f"-metadata:s:s:{n}", f"language={car.language}",
                 f"-disposition:s:{n}", "+".join(flags) or "0",
                 # a line still showing at the end must not make the new file longer
                 f"-bsf:s:{n}", f"setts=duration='max(0,min(DURATION,{end:.3f}/TB-PTS))'"]
    return args


def _effect_args(plan: TrackPlan, options: ConvertOptions) -> list[str]:
    """Encode the extra audio copy with the chosen effects and make it the one that plays."""
    n = len(plan.audio)  # its position among the output's audio tracks
    filters, done = [], []
    leveled = bool(options.level_audio or plan.auto_level)
    gain = plan.boost_db if plan.boost_db > 0 else float(BOOSTS[options.boost])
    if gain > 0 and leveled:
        # Boost & peak-limit BEFORE dynamic leveling so dynaudnorm lifts quiet dialogue
        # smoothly without pushing already-normalized peaks into brickwall clipping.
        gain_str = format_db(gain)
        filters += [f"volume={gain_str}dB", "alimiter=limit=0.95",
                    "dynaudnorm=f=250:g=15:p=0.9:m=6"]
        if options.boost == "auto":
            done.append(f"auto-boosted (+{gain_str} dB)")
        else:
            done.append(f"{gain_str} dB louder")
        done.append("evened out")
    elif gain > 0:
        gain_str = format_db(gain)
        filters += [f"volume={gain_str}dB", "alimiter=limit=0.95"]
        if options.boost == "auto":
            done.append(f"auto-boosted (+{gain_str} dB)")
        else:
            done.append(f"{gain_str} dB louder")
    elif leveled:
        filters.append("dynaudnorm=f=150:g=15")
        done.append("evened out")
    title = ", ".join(done)
    args = [f"-c:a:{n}", "aac",
            f"-b:a:{n}", "192k" if plan.effect.channels <= 2 else "384k",
            f"-filter:a:{n}", ",".join(filters),
            f"-metadata:s:a:{n}", f"title={title[:1].upper()}{title[1:]}",
            f"-metadata:s:a:{n}", f"{FORGE_TAG}=adjusted"]
    for i in range(n):
        args += [f"-disposition:a:{i}", "-default"]  # other flags stay as they were
    return args + [f"-disposition:a:{n}", "default"]


_CHIP_READERS = ("qsv", "vaapi")


def can_read_on_chip(encoder_id: str, codec: str, source_codec: str, bit_depth: int) -> bool:
    """Whether it is worth letting the graphics chip read the original. MPEG-4 and 10-bit
    H.264 failed on the test hardware with both engines, so they go to the processor."""
    if encoder_id not in _CHIP_READERS or codec == "copy" or bit_depth > 10:
        return False
    return not (source_codec == "mpeg4" or (source_codec == "h264" and bit_depth > 8))


def build_command(
    src: Path,
    dst: Path,
    codec: str,
    encoder_id: str,
    threads: int,
    device: str | None = None,
    bit_depth: int = 8,
    colour: dict | None = None,
    subtitle_mode: Literal["copy", "srt"] = "copy",
    options: ConvertOptions | None = None,
    plan: TrackPlan | None = None,
    duration_s: float | None = None,
    subtitle_codecs: Sequence[str] = (),
    hw_read: bool = False,
    tags: dict[str, str] | None = None,
    start: float | None = None,
    seconds: float | None = None,
    metadata_source: Path | None = None,
    picture_only: bool = False,
) -> list[str]:
    """With no `plan` keep video, audio, subtitles and attachments. Embedded cover images
    are excluded from video conversion. `subtitle_codecs` names
    the source's subtitle tracks in order. A plan that packs subtitle files needs the video's
    length (`duration_s`)."""
    options = options or ConvertOptions()
    dst = Path(dst)
    if dst.suffix.lower() != ".mkv":
        raise ValueError(f"output must be .mkv, got {dst.name}")
    if encoder_id not in _ENCODERS:
        raise ValueError(f"unknown encoder: {encoder_id}")
    if codec != "copy" and codec not in _ENCODERS[encoder_id]:
        raise ValueError(f"codec {codec!r} is not offered by encoder {encoder_id!r}")
    if subtitle_mode not in ("copy", "srt"):
        raise ValueError(f"unknown subtitle mode: {subtitle_mode}")
    output_depth = options.output_bit_depth or bit_depth
    ten = output_depth == 10
    if ten and codec == "h264" and encoder_id != "cpu":
        raise ValueError("This graphics chip cannot make 10-bit H.264. Choose H.265.")
    packed = plan.packed if plan else []
    if packed and not (duration_s and duration_s > 0):
        raise ValueError("subtitle files cannot be packed into a video of unknown length")

    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1"]
    if codec != "copy":
        cmd += hw_init_args(encoder_id, device)
    cmd += ["-threads", str(threads)]  # caps the decoder
    hw_read = hw_read and codec != "copy" and encoder_id in _CHIP_READERS and output_depth == bit_depth
    if hw_read:  # the device is the "va" one set up above; frames stay on the chip
        cmd += ["-hwaccel", "vaapi", "-hwaccel_device", "va", "-hwaccel_output_format", "vaapi",
                "-extra_hw_frames", "32"]
    if start is not None:  # only this stretch of the video (Try First samples)
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    for car in packed:
        # The format is named so ffmpeg never guesses from the contents. The time limit is on
        # this input only: on the output it would cut the video itself short whenever the
        # file states the wrong length.
        cmd += ["-f", "srt" if car.path.suffix.lower() == ".srt" else "ass",
                "-t", f"{duration_s + SUBTITLE_TAIL_S:.3f}", "-i", str(car.path)]
    if metadata_source is not None:
        cmd += ["-i", str(metadata_source)]
    if picture_only:
        cmd += ["-map", "0:V:0"]
    else:
        cmd += _map_args(plan) if plan else ["-map", "0:V", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?"]
    if start is not None and not picture_only:  # fonts and the like would be counted in every sample
        cmd += ["-map", "-0:t?"]
    cmd += ["-map_metadata", str(len(packed) + 1) if metadata_source is not None else "0"]
    for key, value in (tags or {}).items():
        cmd += ["-metadata", f"{key}={value}"]
    if tags:
        cmd += ["-metadata:s:v:0", "title="]  # often holds the old release's text
    if codec == "copy":
        cmd += ["-c:v", "copy"]
    else:
        vf = hw_filter(encoder_id, output_depth)
        if hw_read:  # already on the chip: QuickSync only needs them handed over
            vf = "hwmap=derive_device=qsv,format=qsv" if encoder_id == "qsv" else None
        if vf:
            cmd += ["-vf", vf]
        cmd += ["-c:v"] + _video_args(codec, encoder_id, options)
        if encoder_id == "cpu" and codec == "hevc":
            i = cmd.index("-x265-params")
            frames = 3 if threads >= 8 else min(threads, 2)
            cmd[i + 1] += f":pools={threads}:frame-threads={frames}"
        if ten or options.output_bit_depth is not None:
            cmd += pixel_format_args(encoder_id, codec, output_depth)
        if encoder_id == "cpu" and codec == "av1":
            cmd += ["-svtav1-params", f"lp={threads}"]
        for key, flag in _COLOUR_FLAGS.items():
            if colour and colour.get(key):
                cmd += [flag, str(colour[key])]
    cmd += ["-c:a", "copy", "-c:s", "srt" if subtitle_mode == "srt" else "copy"]
    if plan:
        cmd += _subtitle_args(plan, duration_s)
        if plan.effect:
            cmd += _effect_args(plan, options)
    else:
        cmd += _mkv_subtitle_args(subtitle_codecs)
    if start is not None:
        # without this, sound copied from before the stretch pushes the picture late
        cmd += ["-ss", "0"]
    if seconds is not None:
        cmd += ["-t", f"{seconds:.3f}"]
    cmd += ["-threads", str(threads), str(dst)]
    return cmd
