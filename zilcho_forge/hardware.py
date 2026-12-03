"""Detect which video encoders this machine can really use (CPU, QuickSync, NVENC, VAAPI)."""
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .options import SPEEDS

CODECS = ("h264", "hevc", "av1")
TEST_TIMEOUT_S = 20
AV1_SENTENCE = (
    "Your graphics hardware cannot encode AV1. AV1 will use the CPU, which is much slower."
)

CPU_NAMES = {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1"}
CPU_AV1_ALTERNATES = ("libsvtav1",)


@dataclass
class Encoder:
    id: str
    label: str
    codecs: list[str]
    available: bool
    reason: str
    speeds: list[str] = field(default_factory=list)  # speed steps that may be offered
    ten_bit_codecs: list[str] = field(default_factory=list)


def _ffmpeg_ok(run, cmd: list[str]) -> bool:
    try:
        r = run(cmd, capture_output=True, text=True, timeout=TEST_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _encoder_names(run) -> set[str] | None:
    """Names listed by `ffmpeg -encoders`, or None if the list can't be read.

    Raises FileNotFoundError/OSError when ffmpeg itself is missing.
    """
    try:
        r = run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=TEST_TIMEOUT_S)
    except subprocess.SubprocessError:
        return None
    if r.returncode != 0:
        return None
    return set(re.findall(r"[A-Za-z0-9_.\-]+", r.stdout or ""))


# NOTE: these hardware flags are not verified on real hardware. Verify on the Unraid box.
def hw_init_args(encoder_id: str, device: str | None) -> list[str]:
    """ffmpeg device-setup flags for an encoder; shared with the command builder."""
    if encoder_id == "qsv":
        return ["-init_hw_device", f"vaapi=va:{device}", "-init_hw_device", "qsv=hw@va", "-filter_hw_device", "hw"]
    if encoder_id == "vaapi":
        return ["-init_hw_device", f"vaapi=va:{device}", "-filter_hw_device", "va"]
    return []


def hw_filter(encoder_id: str, bit_depth: int = 8) -> str | None:
    """Video filter chain that uploads frames to the GPU, or None when not needed."""
    ten = bit_depth == 10
    if encoder_id == "qsv":
        return f"format={'p010le' if ten else 'nv12'},hwupload=extra_hw_frames=64,format=qsv"
    if encoder_id == "vaapi":
        return f"format={'p010' if ten else 'nv12'},hwupload"
    return None


def pixel_format_args(kind: str, codec: str, depth: int) -> list[str]:
    if kind == "cpu":
        args = ["-pix_fmt", "yuv420p10le" if depth == 10 else "yuv420p"]
        return args + ["-profile:v", "high10"] if depth == 10 and codec == "h264" else args
    args = ["-pix_fmt", "p010le" if depth == 10 else "yuv420p"] if kind == "nvenc" else []
    return args + ["-profile:v", "main10"] if depth == 10 and codec == "hevc" else args


def _test_cmd(encoder: str, kind: str, device: Path | None, preset: str | None = None,
              codec: str = "", depth: int = 8) -> list[str]:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    cmd += hw_init_args(kind, str(device) if device else None)
    source = "color=c=black:s=256x144:d=0.2"
    if depth == 10 and kind in ("cpu", "nvenc"):
        source += ",format=" + ("yuv420p10le" if kind == "cpu" else "p010le")
    cmd += ["-f", "lavfi", "-i", source]
    vf = hw_filter(kind, depth)
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-c:v", encoder]
    if depth == 10:
        pixels = pixel_format_args(kind, codec, depth)
        if "-pix_fmt" in pixels:
            pixels[1] = "+" + pixels[1]  # fail this probe if FFmpeg would substitute a format
        cmd += pixels
    if kind == "cpu":
        cmd += ["-threads", "1"]
        if codec == "hevc":
            cmd += ["-x265-params", "pools=1:frame-threads=1"]
        elif codec == "av1":
            cmd += ["-svtav1-params", "lp=1", "-preset", "10"]
    if preset:
        cmd += ["-preset", preset]
    return cmd + ["-f", "null", "-"]


def _speeds(run, kind: str, codecs: list[str], device: Path | None) -> list[str]:
    """Speed steps for a working hardware encoder. VAAPI has no speed setting."""
    if kind == "nvenc":
        return list(SPEEDS)
    if kind != "qsv":
        return []
    name = f"{'hevc' if 'hevc' in codecs else codecs[0]}_{kind}"
    # "medium" sends no -preset, so the codec test that already passed covers it.
    return [s for s in SPEEDS
            if s == "medium" or _ffmpeg_ok(run, _test_cmd(name, kind, device, s))]


def _hardware(run, names, kind: str, label: str, device: Path | None, missing_reason: str) -> Encoder:
    if missing_reason:
        return Encoder(kind, label, [], False, missing_reason)
    if names is None:
        return Encoder(kind, label, [], False, "ffmpeg could not be run, so this could not be checked.")
    codecs = []
    absent = []
    for codec in CODECS:
        name = f"{codec}_{kind}"
        if name not in names:
            absent.append(name)
        elif _ffmpeg_ok(run, _test_cmd(name, kind, device)):
            codecs.append(codec)
    if not codecs:
        if len(absent) == len(CODECS):
            return Encoder(kind, label, [], False, f"This ffmpeg build has no {absent[0].rsplit('_', 1)[0]}_{kind} encoder, so {label} cannot be used.")
        return Encoder(kind, label, [], False, f"{label} was found but a short test video could not be encoded with it (test encode failed).")
    reason = "" if "av1" in codecs else f"{label} cannot encode AV1."
    return Encoder(kind, label, codecs, True, reason, _speeds(run, kind, codecs, device))


def _cpu(names) -> Encoder:
    label = "CPU (software)"
    speeds = list(SPEEDS)
    if names is None:
        return Encoder("cpu", label, ["h264", "hevc"], True, "Could not read the ffmpeg encoder list; assuming H.264 and H.265 work.", speeds)
    if "libx264" not in names and "libx265" not in names:
        return Encoder("cpu", label, [], False, "ffmpeg has no software video encoders. Check that ffmpeg is installed correctly.")
    codecs = [c for c in ("h264", "hevc") if CPU_NAMES[c] in names]
    if any(n in names for n in CPU_AV1_ALTERNATES):
        return Encoder("cpu", label, codecs + ["av1"], True, "", speeds)
    return Encoder("cpu", label, codecs, True, "This copy of ffmpeg cannot encode AV1 on the CPU, so AV1 is not offered.", speeds)


def _check_ten_bit(run, encoder: Encoder, device: Path | None) -> None:
    for codec in encoder.codecs:
        if codec == "h264" and encoder.id != "cpu":
            continue
        name = CPU_NAMES[codec] if encoder.id == "cpu" else f"{codec}_{encoder.id}"
        if _ffmpeg_ok(run, _test_cmd(name, encoder.id, device, codec=codec, depth=10)):
            encoder.ten_bit_codecs.append(codec)


def detect(run=subprocess.run, dri_path: Path = Path("/dev/dri"), nvidia_path: Path = Path("/dev/nvidia0")) -> list[Encoder]:
    """Probe encoders and supported 10-bit modes. Call in the background and cache the result."""
    dri_path = Path(dri_path)
    try:
        names = _encoder_names(run)
    except OSError:
        msg = "ffmpeg was not found, so nothing can be converted."
        return [
            Encoder("cpu", "CPU (software)", [], False, msg),
            Encoder("qsv", "Intel QuickSync", [], False, msg),
            Encoder("nvenc", "NVIDIA NVENC", [], False, msg),
            Encoder("vaapi", "Graphics chip (VAAPI)", [], False, msg),
        ]

    render = sorted(dri_path.glob("renderD*")) if dri_path.is_dir() else []
    device = render[0] if render else None

    nvidia_present = Path(nvidia_path).exists() or _ffmpeg_ok(run, ["nvidia-smi"])
    nv_missing = "" if nvidia_present else "No NVIDIA graphics card found. Add the NVIDIA runtime to the container to use NVENC."

    encoders = [
        _cpu(names),
        _hardware(run, names, "qsv", "Intel QuickSync", device,
                  "" if device else "No Intel graphics device found. Add /dev/dri to the container to use QuickSync."),
        _hardware(run, names, "nvenc", "NVIDIA NVENC", None, nv_missing),
        _hardware(run, names, "vaapi", "Graphics chip (VAAPI)", device,
                  "" if device else "No Intel or AMD graphics device found. Add /dev/dri to the container to use hardware encoding."),
    ]
    for encoder in encoders:
        _check_ten_bit(run, encoder, device if encoder.id in ("qsv", "vaapi") else None)
    return encoders


def av1_note(encoders: list[Encoder]) -> str:
    """Plain-words sentence for the UI when no hardware encoder can do AV1; else empty."""
    if any(e.id != "cpu" and e.available and "av1" in e.codecs for e in encoders):
        return ""
    return AV1_SENTENCE
