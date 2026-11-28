"""Build a demo library with real held items in the waiting folder, to look at the
"Waiting to Delete" tab.

Usage (from the repo root):
    .venv/Scripts/python tests/fixtures/make_demo_review.py <library> <waiting> <config> <temp> [count]
It makes a few small H.264 videos, then converts them to H.265 with the app's own job queue
(keep-original mode), so each old video is really moved into <waiting> and listed in the
database under <config>. Start the server afterwards with the same folders:
    LIBRARY_ROOTS=<library> REVIEW_DIR=<waiting> CONFIG_DIR=<config> TEMP_DIR=<temp>
Needs ffmpeg on PATH.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from media import make_video  # noqa: E402

from zilcho_forge.config import Settings  # noqa: E402
from zilcho_forge.db import Database  # noqa: E402
from zilcho_forge.jobqueue import JobOptions, JobQueue  # noqa: E402
from zilcho_forge.probe import probe  # noqa: E402
from zilcho_forge.review import configure_review_dir, review_status  # noqa: E402

NAMES = [
    "Movies/Casablanca (1942)/Casablanca (1942).mp4",
    "Movies/Metropolis (1927)/Metropolis (1927).mp4",
    "Movies/Heat (1995)/Heat (1995).mp4",
    "TV Shows/Show/Season 1/Show S01E01.mp4",
    "TV Shows/Show/Season 1/Show S01E02.mp4",
    "TV Shows/Show/Season 1/Show S01E03.mp4",
]


def main(argv: list[str]) -> int:
    if len(argv) not in (5, 6):
        print(__doc__)
        return 2
    lib, review, config, temp = (Path(a).resolve() for a in argv[1:5])
    count = int(argv[5]) if len(argv) == 6 else len(NAMES)
    settings = Settings(config_dir=config, temp_dir=temp, library_roots=[lib], threads=1,
                        review_dir=review)
    configure_review_dir(settings)
    config.mkdir(parents=True, exist_ok=True)
    db = Database(config / "forge.db")
    review_status(settings, db)  # first start: writes the folder marker
    queue = JobQueue(db, settings)
    paths = []
    for rel in NAMES[:count]:
        p = make_video(lib / rel, codec="h264", seconds=2)
        db.upsert_file(probe(p))
        paths.append(p)
    queue.enqueue(paths, JobOptions("hevc", "cpu"))
    while queue.run_once():
        pass
    held = sum(1 for _ in db.review_items())
    print(f"Done: {held} old videos are waiting in {review}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
