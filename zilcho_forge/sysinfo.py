"""Read what computer this is and suggest a setup. Suggests only; nothing is changed here.

Inside Docker not everything is visible, so every value can be unknown (None) and the page
says so instead of guessing.
"""
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from .hardware import Encoder

_MAKERS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA"}
_SMALL_PROCESSOR_THREADS = 4

UNKNOWN_SYSTEM = {"processor": None, "threads": None, "graphics": [], "graphics_checked": False}


def _processor(cpuinfo: Path) -> str | None:
    try:
        text = cpuinfo.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "model name" and value.strip():
            return " ".join(value.split())
    return None


def _nvidia_names(run) -> list[str]:
    try:
        r = run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:
        return []
    return [line.strip() for line in r.stdout.splitlines() if line.strip()]


def read_system(cpuinfo: Path = Path("/proc/cpuinfo"), drm: Path = Path("/sys/class/drm"),
                dri: Path = Path("/dev/dri"), run: Callable = subprocess.run,
                cpu_count: Callable[[], int | None] = os.cpu_count) -> dict:
    """Processor name, thread count and graphics devices. A graphics device is `usable` when
    the app has been given access to it (the encode tests say whether it really works)."""
    drm, dri = Path(drm), Path(dri)
    checked = drm.is_dir()
    nodes = sorted(drm.glob("renderD*")) if checked else []
    names = _nvidia_names(run)
    spare = list(names)
    graphics = []
    for node in nodes:
        try:
            vendor = (node / "device" / "vendor").read_text().strip().lower()
        except (OSError, UnicodeError):
            vendor = ""
        maker = _MAKERS.get(vendor)
        name = spare.pop(0) if maker == "NVIDIA" and spare else None
        usable = name is not None or (dri / node.name).exists()
        graphics.append({"maker": maker, "name": name, "usable": usable})
    # NVIDIA cards handed over by the NVIDIA runtime may have no render node here
    graphics += [{"maker": "NVIDIA", "name": n, "usable": True} for n in spare]
    return {"processor": _processor(Path(cpuinfo)), "threads": cpu_count(),
            "graphics": graphics, "graphics_checked": checked or bool(names)}


def recommend(encoders: list[Encoder], system: dict) -> dict | None:
    """The suggested saved choices, from what the test encodes proved; None if nothing works."""
    gpu = next((e for e in encoders
                if e.id != "cpu" and e.available and "hevc" in e.codecs), None)
    if gpu:
        return {"use_gpu": True, "codec": "hevc", "quality": "balanced", "speed": "medium",
                "why": "The graphics chip passed a test conversion, so it can do the work "
                       "much faster and with less power. Choose the processor instead if the "
                       "smallest files matter more than time."}
    cpu = next((e for e in encoders if e.id == "cpu" and e.available and e.codecs), None)
    if cpu is None:
        return None
    speed = "medium"
    threads = system.get("threads")
    known = [g for g in system.get("graphics", []) if g["maker"]]
    if any(g["usable"] for g in known):
        why = ("Graphics hardware was found, but making H.265 with it did not work here, so "
               "the processor is suggested.")
    elif known:
        why = ("Graphics hardware was found, but Forge has not been given access to it, so "
               "the processor is suggested.")
    else:
        why = "No working graphics chip or card was found, so the processor is suggested."
    if threads and threads <= _SMALL_PROCESSOR_THREADS:
        speed = "fast"
        why += " Fast speed is suggested because this processor is a small one."
    return {"use_gpu": False, "codec": "hevc" if "hevc" in cpu.codecs else "h264",
            "quality": "balanced", "speed": speed, "why": why}
