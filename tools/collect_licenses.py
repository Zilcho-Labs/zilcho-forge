"""Collect installed-image attribution evidence during the Docker build.

Never inspects user media, environment secrets or app data.
"""
from importlib import metadata
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys


def collect(destination: str | Path) -> dict:
    dest = Path(destination)
    dest.mkdir(parents=True, exist_ok=True)
    packages = []
    for dist in sorted(metadata.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower()):
        name = dist.metadata.get("Name") or "unknown"
        version = dist.version
        folder = dest / "python" / name
        folder.mkdir(parents=True, exist_ok=True)
        notices = []
        for entry in dist.files or []:
            path = PurePosixPath(str(entry))
            is_notice = any(w in path.name.lower() for w in ("license", "copying", "notice", "copyright"))
            in_license_folder = any(part.lower() in ("license", "licenses") for part in path.parts[:-1])
            if not (is_notice or in_license_folder):
                continue
            original = Path(dist.locate_file(entry))
            if not original.is_file():
                continue
            target = folder / f"{len(notices)}-{path.name}"
            shutil.copyfile(original, target)
            notices.append({
                "installed_path": str(entry),
                "bundled_path": target.relative_to(dest).as_posix(),
            })
        (folder / "METADATA.txt").write_text(
            dist.read_text("METADATA") or dist.read_text("PKG-INFO") or "",
            encoding="utf-8",
        )
        packages.append({
            "name": name,
            "version": version,
            "license_expression": dist.metadata.get("License-Expression"),
            "declared_license": dist.metadata.get("License"),
            "project_urls": dist.metadata.get_all("Project-URL", []),
            "notices": notices,
            "needs_notice_review": not notices,
        })

    result: dict = {
        "python": packages,
        "debian": [],
        "scope": "Installed metadata and available notices collected at image build time.",
    }
    if shutil.which("dpkg-query"):
        query = subprocess.run(
            ["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n"],
            capture_output=True, text=True, check=True,
        )
        for row in query.stdout.splitlines():
            name, version, source, source_version = row.split("\t")
            copyright_file = Path("/usr/share/doc") / name.split(":")[0] / "copyright"
            target = dest / "debian" / name.replace(":", "_") / "copyright"
            copied = copyright_file.is_file()
            if copied:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(copyright_file, target)
            result["debian"].append({
                "name": name,
                "version": version,
                "source": source,
                "source_version": source_version,
                "copyright_bundled": copied,
                "copyright_path": target.relative_to(dest).as_posix() if copied else None,
            })
        common = Path("/usr/share/common-licenses")
        if common.is_dir():
            shutil.copytree(common, dest / "common-licenses", dirs_exist_ok=True)

    for program, args in [("ffmpeg", ["-version"]), ("ffmpeg", ["-L"]), ("ffprobe", ["-version"])]:
        if shutil.which(program):
            output = subprocess.run([program, *args], capture_output=True, text=True, check=True)
            (dest / f"{program}-{args[0].lstrip('-')}.txt").write_text(
                output.stdout + output.stderr, encoding="utf-8"
            )

    (dest / "inventory.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    collect(sys.argv[1])
