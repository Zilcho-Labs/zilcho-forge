"""The name a converted video gets, worked out from its old name.

`Title.Year.<resolution>.<source>.<codec>-<group>`, or for episodes
`Show.SxxEyy.Episode.Title.<resolution>.<source>.<codec>-<group>`.
Never guesses: when the old name is not clearly a movie or an episode the answer is None and
the name is left alone.
"""
import re
from .prefs import DEFAULT_GROUP

OLD_SUFFIX = ".ZilchoLabs"  # how 0.4 and 0.5 ended their names
MAX_BYTES = 230  # leaves room for ".mkv" and the suffixes of matching files

_CODEC = {"hevc": "H265", "h264": "H264", "av1": "AV1"}
_EPISODE = re.compile(r"^(?P<title>.*?)[ ._\-\[(]+(?P<ep>S\d{1,2}(?:[ ._-]?E\d{1,3})+(?:-E?\d{1,3})?)"
                      r"(?![A-Za-z0-9])(?P<rest>.*)$", re.IGNORECASE)
_YEAR = re.compile(r"(?<![A-Za-z0-9])(?:19|20)\d\d(?![A-Za-z0-9])")
_ID_TAG = re.compile(r"\{[^{}]*\}|\[(?:imdb|tmdb|tvdb)[^\[\]]*\]", re.IGNORECASE)
_PREPARE = (
    (r"web[ ._-]?dl", "webdl"), (r"web[ ._-]rip", "webrip"), (r"blu[ ._-]?ray", "bluray"),
    (r"h[ .]?(26[45])", r"h\1"), (r"dts[ ._-]?hd", "dtshd"), (r"director'?s[ ._-]cut", "directors cut"),
)
_SOURCES = {
    "bluray": "BluRay", "bdrip": "BluRay", "brrip": "BluRay", "remux": "BluRay", "bdremux": "BluRay",
    "webdl": "WEB-DL", "web": "WEB-DL", "webrip": "WEBRip", "hdtv": "HDTV", "pdtv": "HDTV",
    "dvd": "DVD", "dvdrip": "DVD",
}
# Words that start the technical part of a name; everything from there on is replaced.
_TECHNICAL = set(_SOURCES) | {
    "2160p", "1080p", "1080i", "720p", "576p", "480p", "4k", "uhd", "x264", "x265", "h264",
    "h265", "hevc", "avc", "av1", "xvid", "divx", "hdr", "hdr10", "dv", "sdr", "10bit", "8bit",
    "aac", "ac3", "eac3", "ddp", "ddp5", "dd5", "dts", "dtshd", "truehd", "atmos", "amzn",
    "dsnp", "proper", "repack", "internal", "multi", "yify", "yts", "zilcholabs",
    DEFAULT_GROUP.lower(),
}
# Words that tell two copies of a film apart, so they are kept.
_EDITIONS = (
    ("directors", "cut"), ("final", "cut"), ("extended", "cut"), ("extended", "edition"),
    ("special", "edition"), ("ultimate", "edition"), ("anniversary", "edition"),
    ("theatrical", "cut"), ("extended",), ("unrated",), ("uncut",), ("remastered",),
    ("theatrical",), ("imax",), ("criterion",), ("redux",),
)
_PART = re.compile(r"^(?:cd|disc|part|pt)(\d{1,2})?$")


def _resolution(width: int, height: int) -> str | None:
    if width <= 0 or height <= 0:
        return None
    for name, min_width, min_height in (("2160p", 3200, 1800), ("1080p", 1800, 1000),
                                        ("720p", 1200, 700), ("576p", 10_000, 540)):
        if width >= min_width or height >= min_height:
            return name
    return "480p"


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[ ._]+", text) if w.strip("-")]


def _tokens(text: str) -> list[str]:
    for pattern, repl in _PREPARE:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)
    return [t for t in re.split(r"[ ._\-\[\]()]+", text) if t]


def _editions(tokens: list[str]) -> tuple[list[str], set[int]]:
    """Edition words found, and the positions they take."""
    low = [t.lower() for t in tokens]
    found, used = [], set()
    for phrase in _EDITIONS:
        n = len(phrase)
        for i in range(len(low) - n + 1):
            places = set(range(i, i + n))
            if tuple(low[i:i + n]) == phrase and not places & used:
                found.append((i, [w.capitalize() for w in phrase]))
                used |= places
    return [w for _, words in sorted(found) for w in words], used


def _source(tokens: list[str]) -> str | None:
    return next((_SOURCES[t.lower()] for t in tokens if t.lower() in _SOURCES), None)


def _movie(stem: str) -> tuple[list[str], list[str]] | None:
    """(name parts, technical tokens) for "Title (Year) ..."."""
    ids = _ID_TAG.findall(stem)
    plain = _ID_TAG.sub(" ", stem)
    years = list(_YEAR.finditer(plain))
    if not years:
        return None
    year = years[-1]
    title = _words(plain[:year.start()].rstrip(" ._-(["))
    if not title or plain.startswith("["):
        return None
    tokens = _tokens(plain[year.end():])
    editions, used = _editions(tokens)
    first = next((i for i, t in enumerate(tokens) if t.lower() in _TECHNICAL), len(tokens))
    parts = []
    i = 0
    while i < first:  # everything between the year and the technical part must be understood
        if i in used:
            i += 1
            continue
        m = _PART.match(tokens[i].lower())
        if m and m.group(1):
            parts.append(tokens[i])
        elif m and i + 1 < first and tokens[i + 1].isdigit():
            parts += [tokens[i], tokens[i + 1]]
            i += 1
        else:
            return None
        i += 1
    return [*title, year.group(), *ids, *editions, *parts], tokens[first:]


def _episode(match: re.Match) -> tuple[list[str], list[str]] | None:
    title = _words(match["title"].rstrip(" ._-(["))
    if not title or match["title"].startswith("["):
        return None
    rest = match["rest"]
    ids = _ID_TAG.findall(rest)
    rest = _ID_TAG.sub(" ", rest)
    for pattern, repl in _PREPARE[:5]:
        rest = re.sub(pattern, repl, rest, flags=re.IGNORECASE)
    name, technical = [], []
    for word in _words(rest):
        pieces = _tokens(word)
        if technical or any(p.lower() in _TECHNICAL for p in pieces):
            technical += pieces
        else:
            name.append(word.strip("[]()"))
    episode = re.sub(r"[ ._]", "", match["ep"]).upper()
    return [*title, episode, *[w for w in name if w], *ids], technical


def identity(stem: str) -> str | None:
    """The same text for two files that are clearly the same movie (title, year and
    edition) or the same episode; None when the name does not say."""
    if re.match(r"^S\d{1,2}E\d", stem, re.IGNORECASE):
        return None
    match = _EPISODE.match(stem)
    if match:
        title = _words(match["title"].rstrip(" ._-(["))
        if not title or match["title"].startswith("["):
            return None
        words = [*title, re.sub(r"[ ._]", "", match["ep"])]
    else:
        found = _movie(stem)
        if found is None:
            return None
        words = [w for w in found[0] if not _ID_TAG.fullmatch(w)]
    return " ".join(w.strip("()[]").lower() for w in words)


def new_stem(old_stem: str, width: int, height: int, codec: str,
             group: str = DEFAULT_GROUP, movie_id: str = "") -> str | None:
    """The new file name without ".mkv", or None to leave the name alone."""
    resolution, label = _resolution(width, height), _CODEC.get(codec)
    if not resolution or not label:
        return None
    match = _EPISODE.match(old_stem)
    if re.match(r"^S\d{1,2}E\d", old_stem, re.IGNORECASE):
        return None
    found = _episode(match) if match else _movie(old_stem)
    if found is None:
        return None
    parts, technical = found
    source = _source(technical)
    if movie_id and not match and not any(_ID_TAG.fullmatch(p) for p in parts):
        parts = [*parts, movie_id]
    name = ".".join([*parts, resolution, *([source] if source else []), label]) + f"-{group}"
    if len(name.encode("utf-8")) > MAX_BYTES or "/" in name or "\\" in name:
        return None
    return name
