"""Give files named by earlier versions (ending ".ZilchoLabs") the current release group.

Names only: nothing inside the files changes. Waiting-list records follow the new names, so
Restore Original keeps working.
"""
import logging
from pathlib import Path

from . import naming, prefs, rename
from .config import Settings
from .db import Database, FileRow
from .probe import probe

log = logging.getLogger(__name__)


def _candidates(db: Database, roots: list[Path]) -> list[tuple[FileRow, str]]:
    """(library file with the old ending and no job waiting for it, its new name's stem)."""
    suffix = "-" + prefs.load(db).release_group
    busy = db.active_job_paths()
    found = []
    for root in roots:
        for row in db.files_under(root):
            stem = Path(row.path).stem
            if stem.endswith(naming.OLD_SUFFIX) and row.path not in busy:
                found.append((row, stem[:-len(naming.OLD_SUFFIX)] + suffix))
    return found


def plan(db: Database, roots: list[Path]) -> list[dict]:
    return [{"path": row.path, "name": Path(row.path).name,
             "new_name": stem + Path(row.path).suffix}
            for row, stem in _candidates(db, roots)]


def _follow(db: Database, old: Path, records: list[dict]) -> None:
    """Point the waiting item for this video at its new name, keeping the chain of names."""
    for item in db.review_items("waiting"):
        if Path(item.final_path) != old:
            continue
        chain = [dict(r) for r in item.renamed]
        for record in records:
            earlier = next((c for c in chain if Path(c["to"]) == Path(record["from"])), None)
            if earlier:
                earlier["to"] = record["to"]
            else:
                chain.append(dict(record))
        db.update_review_item(item.id, final_path=records[0]["to"], renamed=chain)


def apply(db: Database, settings: Settings, paths: list[str], arr=None) -> dict:
    """Rename the listed files that are still candidates."""
    wanted = set(paths)
    roots = [Path(r) for r in settings.library_roots]
    renamed, warnings = 0, []
    for row, stem in _candidates(db, roots):
        if row.path not in wanted:
            continue
        old = Path(row.path)
        if not old.is_file() or old.is_symlink():
            warnings.append(f"{old.name} is not there any more, so it was not renamed.")
            continue
        # asked before renaming: Sonarr and Radarr still know the file by its old name
        app, item, trouble = arr.locate(row.path) if arr else ("", None, "")
        done = rename.apply(old, stem)
        warnings.extend(done.warnings)
        if not done.records:
            continue
        renamed += 1
        db.mark_handled(done.path)  # a rule must not take a renamed file for a new one
        try:
            _follow(db, old, done.records)
            db.delete_file(row.path)
            db.upsert_file(probe(done.path), state=row.state)
            db.set_state(done.path, row.state)
        except Exception:
            log.exception("could not record the new name of %s", old)
            warnings.append(f"{done.path.name} was renamed. Scan the library to refresh it.")
        if arr:
            trouble = arr.rescan_item(app, item) or trouble
        if trouble:
            warnings.append(f"{done.path.name}: Sonarr or Radarr were not told. {trouble}")
    return {"renamed": renamed, "warnings": warnings}
