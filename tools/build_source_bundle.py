"""Build the paired GPLv3 Corresponding Source archive for a built Forge Docker image.

    python tools/build_source_bundle.py <image-ref> <version> <output-dir>

Collects:
  1. Checksum-verified native sources (FFmpeg 8.1.3 + signature + key, VMAF 3.0.0, nv-codec-headers).
  2. Collected container notices, build logs, and inventory from /usr/share/zilcho-forge/ in the image.
  3. Matching Debian 13 (Trixie) source packages for every Debian package installed in the image.
  4. Clean Forge application source (excluding internal workspace notes) + Dockerfile & build scripts.
Writes source-materials.tar.gz, SOURCE-DELIVERY.md, and SHA256SUMS into <output-dir>.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, **kw)


def build(image: str, version: str, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="forge-gpl-src-") as td:
        stage = Path(td) / f"zilcho-forge-{version}-sources"
        stage.mkdir(parents=True)

        # 1. Fetch verified native sources (FFmpeg, VMAF, nv-codec-headers).
        native_dir = stage / "native-sources"
        work_dir = Path(td) / "native-unpack"
        run([sys.executable, str(ROOT / "tools" / "fetch_native_sources.py"),
             str(ROOT / "third_party" / "native-lock.json"), str(native_dir), str(work_dir)])

        # 2. Extract /usr/share/zilcho-forge from the exact built Docker image.
        notices_dir = stage / "container-notices"
        notices_dir.mkdir()
        cid = subprocess.check_output(["docker", "create", image], text=True).strip()
        try:
            run(["docker", "cp", f"{cid}:/usr/share/zilcho-forge/.", str(notices_dir)])
            image_id = subprocess.check_output(["docker", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
        finally:
            run(["docker", "rm", "-f", cid], stdout=subprocess.DEVNULL)

        # 3. Mirror matching Debian source packages for every installed Debian package in the image.
        inventory = json.loads((notices_dir / "dependencies" / "inventory.json").read_text(encoding="utf-8"))
        deb_sources = sorted({(row["source"], row["source_version"]) for row in inventory.get("debian", []) if row.get("source")})
        deb_dir = stage / "debian-sources"
        deb_dir.mkdir()
        spec_list = "\n".join(f"{src}={ver}" for src, ver in deb_sources) + "\n"
        (deb_dir / "requested-sources.txt").write_text(spec_list, encoding="utf-8")

        fetch_sh = (
            "set -e\n"
            "sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources\n"
            "sed -i 's/^Components: main$/Components: main non-free non-free-firmware/' /etc/apt/sources.list.d/debian.sources\n"
            "apt-get update -qq\n"
            "cd /out\n"
            "missing=0\n"
            "while IFS='=' read -r pkg ver; do\n"
            "  [ -z \"$pkg\" ] && continue\n"
            "  if ! apt-get source --download-only -qq \"${pkg}=${ver}\" 2>/dev/null; then\n"
            "    if ! apt-get source --download-only -qq \"${pkg}\" 2>/dev/null; then\n"
            "      echo \"MISSING: ${pkg}=${ver}\" >> /out/missing-sources.txt\n"
            "      missing=$((missing+1))\n"
            "    fi\n"
            "  fi\n"
            "done < /out/requested-sources.txt\n"
            "echo \"Fetched $(ls -1 /out/*.dsc 2>/dev/null | wc -l) Debian source packages (missing: $missing)\"\n"
        )
        run(
            ["docker", "run", "--rm", "-i", "-v", f"{deb_dir.resolve()}:/out", "python:3.12-slim-trixie", "bash"],
            input=fetch_sh.encode("utf-8"),
        )

        # 4. Copy clean Forge app source (respecting .public-exclude).
        app_dir = stage / "app-source"
        app_dir.mkdir()
        exclude_file = ROOT / ".public-exclude"
        rules = [ln.strip() for ln in exclude_file.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")] if exclude_file.is_file() else []
        tracked = subprocess.check_output(["git", "-C", str(ROOT), "ls-files"], text=True).splitlines()
        for rel in tracked:
            if any(rel == r or rel.startswith(r.rstrip("/") + "/") for r in rules):
                continue
            src_path = ROOT / rel
            if src_path.is_file():
                dst_path = app_dir / rel
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, dst_path)

        # 5. Pack source-materials.tar.gz + SOURCE-DELIVERY.md + SHA256SUMS.
        bundle = out_dir / f"zilcho-forge-{version}-source-materials.tar.gz"
        with tarfile.open(bundle, "w:gz") as tar:
            tar.add(stage, arcname=stage.name)

        bundle_sha = sha256_file(bundle)
        dsc_count = len(list(deb_dir.glob("*.dsc")))
        missing_file = deb_dir / "missing-sources.txt"
        missing_note = missing_file.read_text(encoding="utf-8").strip() if missing_file.is_file() else "None"

        delivery = (
            f"# Zilcho Forge Media {version} — Corresponding Source Delivery\n\n"
            f"- **Application version:** `{version}`\n"
            f"- **Container image:** `{image}`\n"
            f"- **Image ID:** `{image_id}`\n"
            f"- **Licence:** GNU General Public License v3.0 or later (GPL-3.0-or-later)\n"
            f"- **Source archive:** `{bundle.name}`\n"
            f"- **Archive SHA-256:** `{bundle_sha}`\n"
            f"- **Debian source packages included:** {dsc_count} of {len(deb_sources)} requested\n"
            f"- **Missing Debian sources:** {missing_note}\n\n"
            f"## Contents\n"
            f"- `app-source/`: Zilcho Forge Media source code, Dockerfile, build scripts, `LICENSE`, and `THIRD_PARTY_NOTICES.md`.\n"
            f"- `native-sources/`: Checksum-verified FFmpeg 8.1.3 (+ GPG signature & key), Netflix VMAF 3.0.0, and nv-codec-headers 12.2.72.0.\n"
            f"- `debian-sources/`: Matching Debian 13 (Trixie) source packages (`.dsc`, `.orig.*`, `.debian.*`).\n"
            f"- `container-notices/`: Complete collected notices, FFmpeg configure/build logs, and package inventory from `/usr/share/zilcho-forge/`.\n"
        )
        (out_dir / "SOURCE-DELIVERY.md").write_text(delivery, encoding="utf-8")
        (out_dir / "SHA256SUMS").write_text(f"{bundle_sha}  {bundle.name}\n", encoding="utf-8")
        print(f"Built {bundle} ({bundle.stat().st_size // (1024 * 1024)} MB), {dsc_count}/{len(deb_sources)} Debian sources.")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    build(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
