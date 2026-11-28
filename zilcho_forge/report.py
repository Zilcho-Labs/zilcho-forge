"""The savings report: space freed by deleted originals and space still waiting to be."""
import re
import time
from pathlib import Path

from .db import Database

LIMIT = 200
_SEASON = re.compile(r"^(season[ ._-]*\d+|series[ ._-]*\d+|specials|s\d{1,2})$", re.IGNORECASE)


def group_name(path: str, roots: list[Path]) -> str:
    """The show or movie folder a video belongs to (its file name when it has no folder)."""
    p = Path(path)
    for root in roots:
        try:
            parts = p.relative_to(root).parts
        except ValueError:
            continue
        folders = list(parts[:-1])
        if folders and _SEASON.match(folders[-1]):
            folders.pop()
        return folders[-1] if folders else p.stem
    return p.parent.name or p.stem


def savings(db: Database, roots: list[Path]) -> dict:
    groups: dict[str, dict] = {}
    months: dict[str, int] = {}
    totals = {"freed": 0, "waiting": 0}

    def add(path: str, freed: int = 0, waiting: int = 0, when: float | None = None) -> None:
        if not freed and not waiting:
            return
        name = group_name(path, roots)
        group = groups.setdefault(name, {"name": name, "files": 0, "freed": 0, "waiting": 0})
        group["files"] += 1
        group["freed"] += freed
        group["waiting"] += waiting
        totals["freed"] += freed
        totals["waiting"] += waiting
        if freed and when:
            month = time.strftime("%Y-%m", time.localtime(when))
            months[month] = months.get(month, 0) + freed

    for job in db.done_jobs():  # conversions from 0.1 that deleted the original themselves
        add(job.path, freed=job.bytes_saved, when=job.finished_at)
    for item in db.review_items():
        if item.status == "deleted" and not item.linked and item.final_path:
            add(item.source_path, freed=item.original_size - item.new_size,
                when=item.closed_at or item.created_at)
        elif item.status == "waiting" and not item.linked:
            add(item.source_path, waiting=item.original_size)
    ordered = sorted(groups.values(), key=lambda g: (-(g["freed"] + g["waiting"]), g["name"]))
    return {**totals, "group_count": len(ordered), "groups": ordered[:LIMIT],
            "months": [{"month": m, "freed": v} for m, v in sorted(months.items(), reverse=True)]}
