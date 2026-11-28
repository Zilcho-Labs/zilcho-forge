"""The app-wide switches chosen on the Settings page (saved in the app database)."""
import json
import re
from dataclasses import asdict, dataclass, fields

from .db import Database

_META = "preferences"
DEFAULT_GROUP = "ZilchoForge"
ID_STYLES = ("off", "jellyfin", "plex")
_GROUP = re.compile(r"[A-Za-z0-9]{1,30}")


@dataclass(frozen=True)
class Prefs:
    gpu_decode: bool = True      # let the graphics chip read the original video too
    quality_score: bool = True   # score the new video against the original
    release_group: str = DEFAULT_GROUP  # ends new file names, after a hyphen
    id_in_name: str = "off"      # add the movie's ID to its name, in this server's style
    convert_while_watching: bool = False  # only the watched file waits, not every file
    auto_scan: bool = True       # look for new and removed videos every 15 minutes


def valid_group(text: str) -> bool:
    return bool(_GROUP.fullmatch(text))


def load(db: Database) -> Prefs:
    """Saved switches; anything missing or unreadable falls back to the default."""
    try:
        data = json.loads(db.get_meta(_META) or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    saved = {f.name: data[f.name] for f in fields(Prefs)
             if type(data.get(f.name)) is type(f.default)}
    if not valid_group(saved.get("release_group", DEFAULT_GROUP)):
        del saved["release_group"]
    if saved.get("id_in_name", "off") not in ID_STYLES:
        del saved["id_in_name"]
    return Prefs(**saved)


def save(db: Database, prefs: Prefs) -> Prefs:
    db.set_meta(_META, json.dumps(asdict(prefs)))
    return prefs
