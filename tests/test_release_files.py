import struct
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_template_xml_has_required_fields():
    root = ET.parse(ROOT / "unraid" / "zilcho-forge.xml").getroot()
    assert root.findtext("Name") == "Zilcho-Forge"
    assert root.findtext("Repository") == "ghcr.io/zilcho-labs/zilcho-forge:latest"
    assert "[PORT:8787]" in root.findtext("WebUI")
    assert root.findtext("Privileged") == "false"
    assert root.find("Device") is None
    dev = [c for c in root.findall("Config") if c.get("Type") == "Device"]
    assert [c.get("Target") for c in dev] == ["/dev/dri"]
    assert "--memory" in root.findtext("ExtraParams")
    assert root.findtext("Author") == "Zilcho Labs"
    targets = {c.get("Target"): c for c in root.findall("Config")}
    for path in ("/config", "/temp", "/media"):
        assert path in targets
    assert targets["/media"].get("Mode") == "rw"
    assert "converting replaces files here" in targets["/media"].get("Description").lower()
    assert targets["8787"].get("Type") == "Port"
    assert targets["MAX_JOBS"].get("Type") == "Variable"
    assert targets["THREADS"].get("Type") == "Variable"
    assert root.findtext("Icon").endswith("/unraid/icon.png")


def test_dockerfile_has_healthcheck_cmd_and_pinned_base():
    text = (ROOT / "Dockerfile").read_text()
    assert "HEALTHCHECK" in text and "/api/health" in text
    assert 'CMD ["python", "-m", "zilcho_forge"]' in text or 'CMD ["python","-m","zilcho_forge"]' in text
    froms = [ln.split()[1] for ln in text.splitlines() if ln.startswith("FROM ")]
    assert froms and all(not f.endswith(":latest") and ":" in f for f in froms)
    for needle in ("EXPOSE 8787", "VOLUME", "CONFIG_DIR=/config", "TEMP_DIR=/temp",
                   "LIBRARY_ROOTS=/media"):
        assert needle in text


def test_dockerignore_excludes_dev_folders():
    lines = (ROOT / ".dockerignore").read_text().split()
    for item in (".venv", ".git", "__pycache__"):
        assert item in lines


def test_icon_is_a_256_png():
    data = (ROOT / "unraid" / "icon.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[12:16] == b"IHDR"
    assert struct.unpack(">II", data[16:24]) == (256, 256)


def test_template_has_the_waiting_folder():
    root = ET.parse(ROOT / "unraid" / "zilcho-forge.xml").getroot()
    cfg = {c.get("Target"): c for c in root.findall("Config")}
    p = cfg["/review"]
    assert p.get("Type") == "Path" and p.get("Mode") == "rw" and p.get("Required") == "true"
    assert p.get("Default") == "/mnt/user/forge-waiting-to-delete"
    assert p.text == "/mnt/user/forge-waiting-to-delete"
    assert "OUTSIDE your media folders" in p.get("Description")
    assert "only when you click Delete" in p.get("Description")
    v = cfg["REVIEW_DIR"]
    assert v.get("Type") == "Variable" and v.get("Default") == "/review"
    assert "waiting" in root.findtext("Overview").lower()


def test_nothing_published_offers_deleting_the_original():
    for name in ("README.md", "unraid/zilcho-forge.xml"):
        text = (ROOT / name).read_text(encoding="utf-8").lower()
        assert "delete original" not in text and "delete the original after" not in text, name


def test_dockerfile_sets_review_dir():
    text = (ROOT / "Dockerfile").read_text()
    assert "REVIEW_DIR=/review" in text
    assert "REVIEW_REQUIRE_MOUNT=1" in text
    assert "mkdir" in text and "/review" in text.split("mkdir", 1)[1]


def test_gpl_license_and_third_party_notices_present():
    lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in lic
    assert "Version 3, 29 June 2007" in lic
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for name in ("GPL-3.0-or-later", "FFmpeg 8.1.3", "VMAF 3.0.0", "Intel Media Driver", "x264", "x265", "SVT-AV1"):
        assert name in notices, name


def test_dockerfile_uses_one_clean_ffmpeg_without_fdk_or_static_vmaf():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    code_only = "\n".join(ln for ln in dockerfile.splitlines() if not ln.lstrip().startswith("#"))
    assert "jellyfin-ffmpeg" not in code_only
    assert "libfdk" not in code_only.lower()
    assert "mwader/static-ffmpeg" not in code_only
    assert "build-ffmpeg.sh" in code_only
    assert "collect_licenses.py" in code_only
    assert "/usr/share/zilcho-forge" in code_only

    script = (ROOT / "docker" / "build-ffmpeg.sh").read_text(encoding="utf-8")
    script_code = "\n".join(ln for ln in script.splitlines() if not ln.lstrip().startswith("#"))
    assert "--enable-nonfree" not in script_code
    assert "--enable-libfdk-aac" not in script_code
    for flag in ("--enable-gpl", "--enable-version3", "--enable-libvmaf", "--enable-libvpl",
                 "--enable-vaapi", "--enable-nvenc", "--enable-libx264", "--enable-libx265",
                 "--enable-libsvtav1"):
        assert flag in script_code, flag


def test_ca_profile_xml_has_required_fields():
    root = ET.parse(ROOT / "ca_profile.xml").getroot()
    assert root.tag == "CommunityApplications"
    assert "Zilcho Labs" in (root.findtext("Profile") or "")
    assert "Zilcho Forge Media" in (root.findtext("Profile") or "")
    assert (root.findtext("Icon") or "").endswith("/unraid/icon.png")
    assert root.findtext("WebPage") == "https://zilcholabs.com"
