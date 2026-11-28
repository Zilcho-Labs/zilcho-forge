"""Safe file copy/move helpers shared by the convert flow and the waiting-folder service.

Nothing here ever overwrites an existing file, and a half-written file never carries its
final name: data is copied to "<target>.<tag>.forge-tmp", flushed to disk, size-checked and
only then renamed (exclusively) into place.
"""
import os
import shutil
import uuid
from pathlib import Path

TEMP_MARK = ".forge-tmp"
NEW_MARK = ".forge-new"
HOLD_MARK = ".forge-hold"  # a hold-mode aside: never deleted, only moved or renamed


def _norm(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def inside(path, root) -> bool:
    """True when path is root or lies below it (links followed)."""
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def strictly_inside(path, root) -> bool:
    return inside(path, root) and _norm(path) != _norm(root)


def remove_quiet(path: Path | None) -> None:
    if path is not None:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass


def owner_of(path) -> tuple[int, int]:
    st = os.stat(path)
    return st.st_uid, st.st_gid


def set_owner(path, owner: tuple[int, int]) -> None:
    """Best effort: give a file this (user, group). Only root may change the user, and some
    shares refuse altogether; neither is an error. Does nothing where owners do not exist."""
    chown = getattr(os, "chown", None)
    if chown is None:
        return
    try:
        chown(path, *owner)
    except (OSError, NotImplementedError):
        pass


def copy_verified(src: Path, dst: Path) -> None:
    """Copy src to a NEW file dst, flush it to disk and check the size. A failed copy
    removes its partial file and raises OSError. The owner and permissions are copied too
    where that is possible."""
    created = False
    try:
        with open(dst, "xb") as w:
            created = True
            with open(src, "rb") as r:
                shutil.copyfileobj(r, w, 1024 * 1024)
            w.flush()
            os.fsync(w.fileno())
        if os.path.getsize(dst) != os.path.getsize(src):
            raise OSError("The copy is not the same size as the original.")
        try:
            set_owner(dst, owner_of(src))  # before copystat: a new owner can clear mode bits
        except OSError:
            pass
        try:
            shutil.copystat(src, dst)
        except OSError:
            pass
    except BaseException:
        if created:
            remove_quiet(dst)
        raise


def publish_exclusive(staged: Path, final: Path) -> None:
    """Put staged at final without overwriting anything (raises FileExistsError)."""
    try:
        os.link(staged, final)
    except FileExistsError:
        raise
    except OSError:
        if os.path.lexists(final):
            raise FileExistsError(str(final)) from None
        os.replace(staged, final)
        return
    remove_quiet(staged)


def _numbered(path: Path, n: int) -> Path:
    return path if n == 1 else path.with_name(f"{path.stem} ({n}){path.suffix}")


def identical(a: Path, b: Path) -> bool:
    """True when a and b are the same file (hard link) or have exactly the same bytes."""
    try:
        if os.path.samefile(a, b):
            return True
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                ca, cb = fa.read(1024 * 1024), fb.read(1024 * 1024)
                if ca != cb:
                    return False
                if not ca:
                    return True
    except OSError:
        return False


def discard(path: Path) -> None:
    """Remove a file we created; if that fails, rename it so start-up cleanup removes it."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        try:
            os.replace(path, Path(path).with_name(
                f"{Path(path).name}.{uuid.uuid4().hex[:8]}{TEMP_MARK}"))
        except OSError:
            pass


class HoldRecordError(Exception):
    """The old video could not be recorded, so it must not be removed from its old place."""


def move_to_review(src: Path, wanted: Path, before_remove=None,
                   is_ours=None) -> tuple[Path, bool]:
    """Move src to `wanted` (or `name (2).ext`, ... if taken) and return (placed, src_removed).

    Same filesystem: an exclusive hard link. Otherwise: copy to a temp name beside the
    target, fsync, check the size, then rename into place. The source is removed only
    after the placed file is confirmed to have the same size. Raises OSError (leaving the
    source untouched) if nothing could be placed.

    A target that already holds the very same file (same file, or identical bytes) is reused
    ONLY when `is_ours(target)` says Forge itself registered it (default: never); anything
    else at the target is left alone and the next free numbered name is used.
    `before_remove(placed)` runs once the placed file is confirmed and just before the source
    is removed (used to record it in the database); if it raises, a copy made here is taken
    away again, the source stays where it is and the error is raised.
    """
    src, wanted = Path(src), Path(wanted)
    wanted.parent.mkdir(parents=True, exist_ok=True)
    size = os.path.getsize(src)
    tag = uuid.uuid4().hex[:8]
    tmp: Path | None = None
    placed: Path | None = None
    reused = False
    try:
        for n in range(1, 1000):
            cand = _numbered(wanted, n)
            if os.path.lexists(cand):
                if (is_ours is not None and not os.path.islink(cand) and is_ours(cand)
                        and identical(src, cand)):
                    placed = cand
                    reused = True
                    break
                continue
            if tmp is None:
                try:
                    os.link(src, cand)
                    placed = cand
                    break
                except FileExistsError:
                    continue
                except OSError:
                    pass  # another filesystem (or no link support): copy instead
                tmp = cand.with_name(f"{cand.name}.{tag}{TEMP_MARK}")
                copy_verified(src, tmp)
            try:
                publish_exclusive(tmp, cand)
                tmp = None
                placed = cand
                break
            except FileExistsError:
                continue
        else:
            raise OSError("No free name was found in the waiting folder.")
    finally:
        remove_quiet(tmp)
    if os.path.getsize(placed) != size:
        remove_quiet(placed)
        raise OSError("The copy in the waiting folder is not the same size.")
    if before_remove is not None:
        try:
            before_remove(placed)
        except Exception:
            if not reused:
                discard(placed)
            raise
    try:
        os.remove(src)
        return placed, True
    except OSError:
        return placed, False


def mirror_path(review_dir: Path, roots, original: Path) -> Path:
    """<review_dir>/<library folder name>/<path relative to that library folder>."""
    original = Path(original)
    real = Path(os.path.realpath(original.parent)) / original.name
    for root in roots or []:
        r = Path(os.path.realpath(root))
        try:
            rel = real.relative_to(r)
        except ValueError:
            continue
        return Path(review_dir) / (r.name or "library") / rel
    return Path(review_dir) / "_other" / original.name


def prune_empty_dirs(start: Path, stop: Path) -> None:
    """Remove now-empty folders from `start` upwards, never `stop` itself or anything above."""
    cur = Path(start)
    while strictly_inside(cur, stop):
        try:
            os.rmdir(cur)
        except OSError:
            return
        cur = cur.parent
