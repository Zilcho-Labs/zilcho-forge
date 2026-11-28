"""The details written inside a new video so media servers recognise it. Built only from what
Sonarr or Radarr say about the file; nothing is guessed."""


def _clean(value) -> str:
    return " ".join(str(value if value is not None else "").split())[:300]


def build(details: dict | None, group: str) -> dict[str, str]:
    """Container tags for ffmpeg. Empty when the video was not identified: its details are
    then left as they are."""
    if not details or not _clean(details.get("title")):
        return {}
    tags = {"title": details.get("title"), "DATE_RELEASED": details.get("year"),
            "IMDB": details.get("imdb"), "TMDB": details.get("tmdb"),
            "TVDB": details.get("tvdb"), "show": details.get("show"),
            "season_number": details.get("season"), "episode_sort": details.get("episode")}
    if tags["TMDB"]:
        tags["TMDB"] = f"movie/{tags['TMDB']}"
    out = {k: _clean(v) for k, v in tags.items() if v not in (None, "", 0) or k == "season_number"
           and v == 0}
    out.update(RELEASE_GROUP=group, ENCODED_BY=group, comment="")  # old release text goes
    return out


def movie_id(details: dict | None, style: str) -> str:
    """The ID as a media server reads it in a file name, or "" when not wanted or unknown."""
    if not details or details.get("show") or style == "off":
        return ""
    imdb = _clean(details.get("imdb"))
    if not (imdb.startswith("tt") and imdb[2:].isdigit()):
        return ""
    return {"jellyfin": f"[imdbid-{imdb}]", "plex": f"{{imdb-{imdb}}}"}.get(style, "")
