"""Folder status roll-up: the colour each library folder glows."""
from pathlib import Path
from typing import Literal

Status = Literal["grey", "blue", "green", "yellow", "red"]

__all__ = ["Status", "folder_status", "status_tree"]


def _classify(failed: int, queued: int, total: int, in_target: int) -> Status:
    if failed:
        return "red"
    if queued:
        return "yellow"
    if total and in_target == total:
        return "green"
    if in_target:
        return "blue"
    return "grey"


def folder_status(rows, target_codec: str) -> Status:
    """Status of a set of files. Priority: red, yellow, green, blue, grey."""
    failed = queued = in_target = total = 0
    for r in rows:
        total += 1
        if r.state == "failed":
            failed += 1
        elif r.state == "queued":
            queued += 1
        if r.state != "failed" and r.video_codec == target_codec:
            in_target += 1
    return _classify(failed, queued, total, in_target)


def status_tree(db, root, target_codec: str) -> dict[str, Status]:
    """Map root and every folder holding files under it to its status.

    One pass over the rows; each file is counted in all its ancestor folders.
    """
    root_key = Path(root).as_posix().rstrip("/")
    # counters per folder: [failed, queued, total, in_target]
    counts: dict[str, list[int]] = {root_key: [0, 0, 0, 0]}
    for r in db.files_under(root):
        failed = r.state == "failed"
        queued = r.state == "queued"
        hit = (not failed) and r.video_codec == target_codec
        rel = r.path[len(root_key):].strip("/")
        parts = rel.split("/")[:-1]  # folder components; last part is the file
        folder = root_key
        chain = [folder]
        for p in parts:
            folder = f"{folder}/{p}"
            chain.append(folder)
        for f in chain:
            c = counts.get(f)
            if c is None:
                c = counts[f] = [0, 0, 0, 0]
            c[0] += failed
            c[1] += queued
            c[2] += 1
            c[3] += hit
    return {f: _classify(*c) for f, c in counts.items()}
