"""Decide which audio and subtitle tracks a conversion keeps, and find subtitle files."""
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .langs import norm_lang
from .options import BOOSTS, ConvertOptions
from .probe import Track

SIDECAR_EXTENSIONS = {".srt", ".ass", ".ssa"}
# Wider than what Forge converts: any of these beside the video may own a subtitle file.
_NEIGHBOUR_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".wmv", ".webm", ".mpg",
                         ".mpeg", ".m2ts", ".m2v", ".flv", ".ogm", ".ogv", ".iso", ".vob",
                         ".divx", ".asf"}
_SDH = {"sdh", "cc"}
_KEPT_ALL_AUDIO = ("None of the audio languages you ticked are in this video, so all of its "
                   "audio was kept.")
_ALREADY_ADJUSTED = ("This video only has a Forge-adjusted sound track (no untouched original), "
                     "so another was not added.")
_REPLACED_ADJUSTED = ("Replaced the previous Forge audio track using the untouched original audio.")
# how far past the end of the video a packed subtitle line may run
SUBTITLE_TAIL_S = 0.05


@dataclass(frozen=True)
class Sidecar:
    """A subtitle file lying beside a video."""
    path: Path
    language: str
    forced: bool
    sdh: bool
    digest: str = ""  # checksum of the contents, noted on the packed track


@dataclass(frozen=True)
class TrackPlan:
    audio: list[Track]
    subtitles: list[Track]
    packed: list[Sidecar]
    effect: Track | None  # the audio track that gets an extra, adjusted copy
    warnings: list[str]
    boost_db: float = 0.0  # resolved loudness gain in dB (manual or auto)
    auto_level: bool = False  # True when auto-boost also enables gentle dynamic leveling

    @property
    def expected_audio(self) -> int:
        return len(self.audio) + (self.effect is not None)

    @property
    def expected_subtitles(self) -> int:
        return len(self.subtitles) + len(self.packed)


def _read_tokens(path: Path, tokens: list[str]) -> Sidecar:
    words = [t.strip().lower() for t in tokens]
    forced = "forced" in words
    sdh = any(w in _SDH for w in words)
    language = "und"
    for word in words:
        if word in _SDH or word in ("forced", "hi"):
            continue
        found = norm_lang(word)
        if found != "und":
            language = found
    if "hi" in words:
        # "Movie.en.hi.srt" is hearing-impaired English; "hi" on its own is Hindi
        if language == "und":
            language = "hin"
        else:
            sdh = True
    return Sidecar(path, language, forced, sdh)


def folder_entries(folder: Path) -> list[os.DirEntry]:
    """What is in a folder, sorted by name ([] when it cannot be read)."""
    try:
        with os.scandir(folder) as it:
            return sorted(it, key=lambda e: e.name)
    except OSError:
        return []


def sidecar_from_name(video: Path, original_name: Path, path: Path) -> Sidecar:
    """Read the language and flags from a subtitle's name before it was moved."""
    stem = original_name.stem
    tokens = (stem[len(video.stem) + 1:].split(".")
              if stem.casefold().startswith(video.stem.casefold() + ".") else [])
    return _read_tokens(path, tokens)


def find_sidecars(video: Path, entries: list[os.DirEntry] | None = None) -> list[Sidecar]:
    """Subtitle files named "<video name>.srt" or "<video name>.<words>.srt" (.ass, .ssa too).

    Links are skipped, and so is a file that fits a longer video name in the same folder
    ("Movie.2.srt" belongs to "Movie.2.mkv", not to "Movie.mkv").

    `entries` is the folder_entries() of the video's folder, for a caller that already has
    it."""
    video = Path(video)
    if entries is None:
        entries = folder_entries(video.parent)
    longer = []  # names of videos beside this one that start with "<video name>."
    for e in entries:
        base, ext = os.path.splitext(e.name)
        if ext.lower() in _NEIGHBOUR_EXTENSIONS and base.casefold().startswith(
                video.stem.casefold() + "."):
            longer.append(base.casefold() + ".")
    stem = os.path.normcase(video.stem)
    found = []
    for e in entries:
        base, ext = os.path.splitext(e.name)
        if ext.lower() not in SIDECAR_EXTENSIONS:
            continue
        if os.path.normcase(base) == stem:
            tokens = []
        elif os.path.normcase(base).startswith(stem + "."):
            tokens = base[len(video.stem) + 1:].split(".")
        else:
            continue
        if any((base.casefold() + ".").startswith(other) for other in longer):
            continue
        try:
            if e.is_symlink() or not e.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        found.append(_read_tokens(video.parent / e.name, tokens))
    return found


def shares_subtitles(video: Path, replaced: Iterable[str] = ()) -> bool:
    """True when another video beside this one has the same name, so the same subtitle files
    are also its own. `replaced` names files that are this very video. When the folder cannot
    be read the answer is True."""
    video = Path(video)
    ours = {os.path.normcase(n) for n in (video.name, *replaced)}
    try:
        names = os.listdir(video.parent)
    except OSError:
        return True
    for name in names:
        base, ext = os.path.splitext(name)
        if (ext.lower() in _NEIGHBOUR_EXTENSIONS and base.casefold() == video.stem.casefold()
                and os.path.normcase(name) not in ours):
            return True
    return False


def _wanted(langs: tuple[str, ...] | None) -> set[str] | None:
    """The chosen languages as ISO 639-2 codes. A code that means nothing is dropped rather
    than being read as "unknown language"."""
    if langs is None:
        return None
    out = set()
    for code in langs:
        norm = norm_lang(code)
        if norm != "und" or code.strip().lower() == "und":
            out.add(norm)
    return out


def plan_tracks(tracks: Iterable[Track], sidecars: Iterable[Sidecar],
                options: ConvertOptions, auto_boost_db: float = 0.0,
                auto_level: bool = False) -> TrackPlan:
    tracks = list(tracks)
    audio_langs, sub_langs = _wanted(options.audio_langs), _wanted(options.sub_langs)
    warnings: list[str] = []
    every_audio = [t for t in tracks if t.kind == "audio"]
    audio = [t for t in every_audio if audio_langs is None or t.language in audio_langs]
    if every_audio and not audio:  # never leave a video with no sound
        audio = every_audio
        warnings.append(_KEPT_ALL_AUDIO)
    subtitles = [t for t in tracks if t.kind == "subtitle"
                 and (sub_langs is None or t.language in sub_langs)]
    packed = [s for s in sidecars
              if options.pack_subtitles and (sub_langs is None or s.language in sub_langs)]
    gain = float(auto_boost_db) if options.boost == "auto" else float(BOOSTS[options.boost])
    want_level = bool(options.level_audio or (options.boost == "auto" and auto_level))
    effect = None
    if audio and (want_level or gain > 0):
        originals = [t for t in audio if not t.forge]
        prior_forge = [t for t in audio if t.forge]
        if originals:
            audio = originals  # drop any earlier Forge track so the new one replaces it cleanly
            effect = next((t for t in originals if t.default), originals[0])
            if prior_forge:
                warnings.append(_REPLACED_ADJUSTED)
        else:
            warnings.append(_ALREADY_ADJUSTED)
    return TrackPlan(
        audio, subtitles, packed, effect, warnings,
        boost_db=gain if effect is not None else 0.0,
        auto_level=bool(effect is not None and options.boost == "auto" and auto_level),
    )
