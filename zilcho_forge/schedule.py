"""The week of hours in which Forge may start new work, in the server's own time.

Only starting is limited: a file already being worked on is always finished.
"""
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from .db import Database

_META = "schedule"
_DAY = re.compile(r"[01]{24}")
ALL_DAY = "1" * 24


@dataclass(frozen=True)
class Schedule:
    enabled: bool = False
    days: tuple[str, ...] = (ALL_DAY,) * 7  # Monday first; one "1" or "0" per hour


def valid_days(days) -> bool:
    return (isinstance(days, (list, tuple)) and len(days) == 7
            and all(isinstance(d, str) and _DAY.fullmatch(d) for d in days))


def load(db: Database) -> Schedule:
    """The saved week; anything unreadable counts as no schedule."""
    try:
        data = json.loads(db.get_meta(_META) or "{}")
        days = data["days"]
        if not valid_days(days) or not isinstance(data["enabled"], bool):
            return Schedule()
        return Schedule(data["enabled"], tuple(days))
    except (ValueError, TypeError, KeyError):
        return Schedule()


def save(db: Database, schedule: Schedule) -> Schedule:
    db.set_meta(_META, json.dumps(asdict(schedule)))
    return schedule


def allowed(schedule: Schedule, when: datetime) -> bool:
    return not schedule.enabled or schedule.days[when.weekday()][when.hour] == "1"


def next_allowed(schedule: Schedule, when: datetime) -> datetime | None:
    """The start of the next allowed hour (`when` itself if allowed now), or None if the
    week has no allowed hour."""
    if allowed(schedule, when):
        return when
    hour = when.replace(minute=0, second=0, microsecond=0)
    for n in range(1, 7 * 24 + 2):
        later = hour + timedelta(hours=n)
        if allowed(schedule, later):
            return later
    return None


def waiting_reason(db: Database, now: datetime | None = None) -> str:
    """Why nothing new may start now, or ""."""
    schedule = load(db)
    now = now or datetime.now()
    if allowed(schedule, now):
        return ""
    later = next_allowed(schedule, now)
    if later is None:
        return "Waiting: the schedule has no allowed hours."
    clock = later.strftime("%I:%M %p").lstrip("0")
    day = "today" if later.date() == now.date() else later.strftime("%A")
    return f"Waiting for the schedule: starts {day} at {clock}."
