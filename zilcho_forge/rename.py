"""Rename a converted video, and the files that go with it, without ever overwriting.

Runs after the conversion has safely finished. If the video cannot be renamed nothing
changes; a matching file that cannot be renamed stays and is reported.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

# Files that belong to a video by sharing its name: "<name><tail><extension>".
_COMPANION_EXTENSIONS = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".nfo", ".jpg",
                         ".jpeg", ".png", ".tbn")
_ART_TAILS = ("-thumb", "-poster", "-fanart", "-banner", "-clearlogo")
_VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".wmv", ".webm", ".mpg")


@dataclass
class Renamed:
    path: Path  # where the video is now
    records: list[dict] = field(default_factory=list)  # [{"from", "to"}], video first
    warnings: list[str] = field(default_factory=list)


def _move_exclusive(old: Path, new: Path) -> None:
    """Rename old to new; raises FileExistsError rather than replace anything."""
    try:
        os.link(old, new)
    except FileExistsError:
        raise
    except OSError:  # no hard links here (common on network and FUSE shares)
        if os.path.lexists(new):
            raise FileExistsError(str(new)) from None
        os.rename(old, new)
        return
    try:
        os.remove(old)
    except OSError:
        os.remove(new)  # keep exactly one name for the file
        raise


def _companions(video: Path) -> list[tuple[Path, str]]:
    """(file, the part of its name after the video's name)."""
    stem = video.stem
    try:
        names = sorted(os.listdir(video.parent))
    except OSError:
        return []
    others = [Path(n).stem for n in names
              if Path(n).suffix.lower() in _VIDEO_EXTENSIONS and n != video.name]
    if stem in others:
        return []  # another video shares this name, so the files may be its own
    found = []
    for name in names:
        if not name.startswith(stem):
            continue
        tail = name[len(stem):]
        if not (tail.startswith(".") or tail.lower().startswith(_ART_TAILS)):
            continue
        if Path(name).suffix.lower() not in _COMPANION_EXTENSIONS:
            continue
        if any(len(o) > len(stem) and name.startswith(o) for o in others):
            continue  # belongs to a video with a longer name
        path = video.parent / name
        if path.is_file() and not path.is_symlink():
            found.append((path, tail))
    return found


def apply(video: Path, new_stem: str) -> Renamed:
    video = Path(video)
    target = video.with_name(new_stem + video.suffix)
    if target.name == video.name:
        return Renamed(video)
    companions = _companions(video)
    try:
        _move_exclusive(video, target)
    except FileExistsError:
        return Renamed(video, warnings=[
            f"The name was not changed because a file called {target.name} already exists."])
    except OSError as e:
        return Renamed(video, warnings=[
            f"The name could not be changed ({e.strerror or e})."])
    done = Renamed(target, [{"from": str(video), "to": str(target)}])
    for path, tail in companions:
        new = path.with_name(new_stem + tail)
        try:
            _move_exclusive(path, new)
        except OSError:
            done.warnings.append(f"The file {path.name} kept its old name.")
        else:
            done.records.append({"from": str(path), "to": str(new)})
    return done


def undo_companions(records: list[dict], allowed) -> list[str]:
    """Give the matching files their old names back (the video itself is handled by the
    restore). `allowed(path)` must confirm a path is inside the library. Returns warnings."""
    warnings = []
    for record in records[1:]:
        old, new = Path(record["from"]), Path(record["to"])
        if not (allowed(old.parent) and allowed(new.parent) and old.parent == new.parent
                and old.suffix.lower() in _COMPANION_EXTENSIONS):
            continue
        if not new.is_file() or new.is_symlink():
            continue
        try:
            _move_exclusive(new, old)
        except OSError:
            warnings.append(f"The file {new.name} could not be given its old name back.")
    return warnings
