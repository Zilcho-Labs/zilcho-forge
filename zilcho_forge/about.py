"""About and licence information shown in the app footer dialog.

Reads only static bundled licence files and ffmpeg's own version/licence output.
Never reads user media, configuration or secrets.
"""
from functools import lru_cache
from pathlib import Path
import subprocess

from . import __version__
from .runner import NO_WINDOW

_ROOT = Path(__file__).resolve().parent.parent
_SEARCH_DIRS = (Path("/usr/share/zilcho-forge"), _ROOT)


def _read_first(filename: str) -> str:
    for folder in _SEARCH_DIRS:
        path = folder / filename
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
        except OSError:
            continue
    return ""


def _run_text(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (r.stdout or r.stderr or "").strip() if r.returncode == 0 else ""


@lru_cache(maxsize=1)
def _cached_details() -> dict[str, str]:
    return {
        "license_text": _read_first("LICENSE") or "GNU General Public License v3.0 or later (see LICENSE in the source repository).",
        "notices_text": _read_first("THIRD_PARTY_NOTICES.md") or "See THIRD_PARTY_NOTICES.md in the source repository.",
        "ffmpeg_version": _run_text(["ffmpeg", "-version"]) or "FFmpeg version information unavailable.",
        "ffmpeg_license": _run_text(["ffmpeg", "-L"]) or "",
    }


def info() -> dict[str, str]:
    details = _cached_details()
    return {
        "name": "Zilcho Forge Media",
        "version": __version__,
        "author": "Zilcho Labs",
        "license": "GNU General Public License v3.0 or later (GPL-3.0-or-later)",
        "summary": (
            "Copyright (c) 2026 Zilcho Labs. Zilcho Forge Media is free software released under "
            "the GNU General Public License version 3 or later. It uses FFmpeg and other "
            "open-source components listed below; matching source code and build notices "
            "accompany every public release."
        ),
        **details,
    }
