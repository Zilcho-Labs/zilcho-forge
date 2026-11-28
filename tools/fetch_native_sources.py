"""Fetch checksum-pinned native build sources; never reads user media or configuration."""
import hashlib
import json
from pathlib import Path
import sys
import tarfile
from urllib.request import urlopen


def main(lock_path: str, archive_dir: str, work_dir: str) -> None:
    lock = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    archives = Path(archive_dir)
    work = Path(work_dir)
    archives.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    for key in ("ffmpeg", "ffmpeg_signature", "ffmpeg_key", "vmaf", "nv_codec_headers"):
        item = lock[key]
        filename = item["url"].rsplit("/", 1)[1]
        if key == "vmaf":
            filename = f"vmaf-{item['version']}.tar.gz"
        with urlopen(item["url"], timeout=120) as response:
            data = response.read()
        actual = hashlib.sha256(data).hexdigest()
        if actual != item["sha256"]:
            raise ValueError(f"Native source checksum mismatch for {key}: {actual}")
        path = archives / filename
        path.write_bytes(data)
        if key in ("ffmpeg", "vmaf", "nv_codec_headers"):
            with tarfile.open(path) as archive:
                archive.extractall(work, filter="data")

    (archives / "native-lock.json").write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    manifest = [
        {
            "file": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
        }
        for path in sorted(archives.iterdir())
        if path.is_file()
    ]
    (archives / "SHA256-MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
