import subprocess
from types import SimpleNamespace

from zilcho_forge.hardware import Encoder
from zilcho_forge.options import SPEEDS
from zilcho_forge.sysinfo import read_system, recommend

CPUINFO = ("processor\t: 0\nvendor_id\t: GenuineIntel\n"
           "model name\t: 10th Gen Intel(R) Core(TM) i5-10400\nflags\t: fpu\n")


def no_nvidia(cmd, **kw):
    raise FileNotFoundError("nvidia-smi")


def machine(tmp_path, cpuinfo=CPUINFO, cards=(), dri=()):
    info = tmp_path / "cpuinfo"
    if cpuinfo is not None:
        info.write_text(cpuinfo)
    drm = tmp_path / "drm"
    drm.mkdir()
    for name, vendor in cards:
        d = drm / name / "device"
        d.mkdir(parents=True)
        if vendor is not None:
            (d / "vendor").write_text(vendor + "\n")
    dev = tmp_path / "dri"
    dev.mkdir()
    for name in dri:
        (dev / name).touch()
    return dict(cpuinfo=info, drm=drm, dri=dev, run=no_nvidia, cpu_count=lambda: 8)


def test_reads_processor_and_intel_graphics(tmp_path):
    got = read_system(**machine(tmp_path, cards=[("renderD128", "0x8086")], dri=["renderD128"]))
    assert got == {"processor": "10th Gen Intel(R) Core(TM) i5-10400", "threads": 8,
                   "graphics": [{"maker": "Intel", "name": None, "usable": True}],
                   "graphics_checked": True}


def test_graphics_seen_but_not_passed_to_the_app(tmp_path):
    got = read_system(**machine(tmp_path, cards=[("renderD128", "0x1002")]))
    assert got["graphics"] == [{"maker": "AMD", "name": None, "usable": False}]


def test_unknown_maker_and_unreadable_vendor(tmp_path):
    got = read_system(**machine(tmp_path, cards=[("renderD128", "0x1a03"), ("renderD129", None)]))
    assert [g["maker"] for g in got["graphics"]] == [None, None]


def test_only_render_nodes_count(tmp_path):
    got = read_system(**machine(tmp_path, cards=[("card0", "0x8086"), ("card0-HDMI-A-1", None)]))
    assert got["graphics"] == [] and got["graphics_checked"] is True


def test_nothing_readable_is_reported_as_unknown(tmp_path):
    got = read_system(cpuinfo=tmp_path / "no", drm=tmp_path / "no-drm", dri=tmp_path / "no-dri",
                      run=no_nvidia, cpu_count=lambda: None)
    assert got == {"processor": None, "threads": None, "graphics": [], "graphics_checked": False}


def test_cpuinfo_without_model_name(tmp_path):
    assert read_system(**machine(tmp_path, cpuinfo="processor\t: 0\n"))["processor"] is None


def test_nvidia_name_comes_from_nvidia_smi(tmp_path):
    m = machine(tmp_path, cards=[("renderD128", "0x10de")])
    m["run"] = lambda cmd, **kw: SimpleNamespace(
        returncode=0, stdout="NVIDIA GeForce RTX 3080\n", stderr="")
    assert read_system(**m)["graphics"] == [
        {"maker": "NVIDIA", "name": "NVIDIA GeForce RTX 3080", "usable": True}]


def test_nvidia_visible_only_to_nvidia_smi(tmp_path):
    m = machine(tmp_path)
    m["run"] = lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="Tesla T4\n", stderr="")
    assert read_system(**m)["graphics"] == [{"maker": "NVIDIA", "name": "Tesla T4", "usable": True}]


def test_nvidia_smi_failing_is_ignored(tmp_path):
    def hang(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 10)

    m = machine(tmp_path)
    m["run"] = hang
    assert read_system(**m)["graphics"] == []


def enc(i, codecs, speeds=SPEEDS, available=True):
    return Encoder(i, i, list(codecs), available, "", list(speeds) if available else [])


CPU = enc("cpu", ["h264", "hevc"])
SYSTEM = {"processor": "x", "threads": 8, "graphics": [], "graphics_checked": True}
WITH_CARD = dict(SYSTEM, graphics=[{"maker": "Intel", "name": None, "usable": True}])


def test_working_graphics_is_recommended():
    got = recommend([CPU, enc("qsv", ["h264", "hevc"])], WITH_CARD)
    assert (got["use_gpu"], got["codec"], got["speed"], got["quality"]) == (
        True, "hevc", "medium", "balanced")
    assert "test" in got["why"]


def test_graphics_that_failed_the_test_gives_processor_and_says_so():
    got = recommend([CPU, enc("qsv", [], available=False)], WITH_CARD)
    assert got["use_gpu"] is False and got["speed"] == "medium"
    assert "found" in got["why"] and "did not work" in got["why"]


def test_no_graphics_gives_processor():
    got = recommend([CPU], SYSTEM)
    assert got["use_gpu"] is False and "No working graphics" in got["why"]


def test_graphics_not_passed_to_the_app_says_so():
    blocked = dict(SYSTEM, graphics=[{"maker": "Intel", "name": None, "usable": False}])
    assert "not been given access" in recommend([CPU], blocked)["why"]


def test_unrecognised_graphics_such_as_a_virtual_screen_is_not_called_hardware():
    virtual = dict(SYSTEM, graphics=[{"maker": None, "name": None, "usable": False}])
    assert recommend([CPU], virtual)["why"].startswith("No working graphics")


def test_small_processor_gets_fast():
    assert recommend([CPU], dict(SYSTEM, threads=4))["speed"] == "fast"
    assert recommend([CPU], dict(SYSTEM, threads=None))["speed"] == "medium"


def test_graphics_without_h265_is_not_preferred():
    got = recommend([CPU, enc("vaapi", ["h264"], speeds=())], WITH_CARD)
    assert got["use_gpu"] is False and got["codec"] == "hevc"


def test_h264_only_processor():
    assert recommend([enc("cpu", ["h264"])], SYSTEM)["codec"] == "h264"


def test_nothing_usable_gives_no_recommendation():
    assert recommend([enc("cpu", [], available=False)], SYSTEM) is None
    assert recommend([], SYSTEM) is None
