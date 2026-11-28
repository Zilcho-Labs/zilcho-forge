"""Build a small fake media library to look at the web UI.

Usage (from the repo root):
    .venv/Scripts/python tests/fixtures/make_demo_library.py C:/temp/demo-library
Then run the server with LIBRARY_ROOTS pointing at that folder, press "Scan library",
and you will see every folder colour:
    grey   Movies/Old Classics      (all H.264, nothing converted)
    blue   Movies/Mixed Bag         (some H.265, some H.264)
    green  TV Shows/Show/Season 1   (all H.265)
    blue   TV Shows/Show/Season 2   (mixed)
    grey   TV Shows/Show/Season 3   (all H.264)
    grey   Movies/HDR Night         (an HDR file)
For yellow, press Start on Season 3 (waiting in the queue). For red, queue a file and
then delete or break it before it runs, or point a job at a file ffmpeg cannot read.
Needs ffmpeg on PATH. Files are tiny and silent.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from media import make_video  # noqa: E402

PLAN = [
    ("Movies/Old Classics/Casablanca (1942).mkv", "h264", {}),
    ("Movies/Old Classics/Metropolis (1927).mkv", "h264", {}),
    ("Movies/Mixed Bag/Alien (1979).mkv", "hevc", {}),
    ("Movies/Mixed Bag/Heat (1995).mkv", "h264", {}),
    ("Movies/HDR Night/Blade Runner 2049 (2017).mkv", "hevc", {"hdr": True}),
    ("Movies/Standalone Movie (2020).mkv", "h264", {"subs": True}),
    ("TV Shows/Show/Season 1/Show S01E01.mkv", "hevc", {}),
    ("TV Shows/Show/Season 1/Show S01E02.mkv", "hevc", {}),
    ("TV Shows/Show/Season 2/Show S02E01.mkv", "hevc", {}),
    ("TV Shows/Show/Season 2/Show S02E02.mkv", "h264", {}),
    ("TV Shows/Show/Season 3/Show S03E01.mkv", "h264", {}),
    ("TV Shows/Show/Season 3/Show S03E02.mkv", "h264", {}),
    ("TV Shows/Show/Season 3/Show S03E03.mkv", "mpeg4", {}),
]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    root = Path(argv[1])
    for rel, codec, kw in PLAN:
        target = root / rel
        if not target.exists():
            make_video(target, codec=codec, seconds=2, **kw)
        print("ok", target)
    (root / "Movies" / "Empty Folder").mkdir(exist_ok=True)
    print(f"\nDemo library ready in {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
