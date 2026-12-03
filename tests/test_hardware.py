import subprocess
from types import SimpleNamespace

from zilcho_forge.hardware import av1_note, detect
from zilcho_forge.options import SPEEDS


def make_run(encoders="", fail=(), nvidia_ok=True, raises=None, timeout=()):
    """Fake subprocess.run. `fail`/`timeout` are encoder names whose test encode fails."""
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        if raises:
            raise raises
        if cmd[0] == "nvidia-smi":
            if not nvidia_ok:
                raise FileNotFoundError("nvidia-smi")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "-encoders" in cmd:
            return SimpleNamespace(returncode=0, stdout=encoders, stderr="")
        enc = cmd[cmd.index("-c:v") + 1]
        if enc in timeout:
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 20))
        return SimpleNamespace(returncode=1 if enc in fail else 0, stdout="", stderr="")

    run.calls = calls
    return run


CPU_LIST = " V..... libx264\n V..... libx265\n V..... libsvtav1\n"


def by_id(encs):
    return {e.id: e for e in encs}


def dri(tmp_path, name="renderD128"):
    d = tmp_path / "dri"
    d.mkdir()
    (d / name).touch()
    return d


def nv(tmp_path):
    return tmp_path / "nonexistent-nvidia0"


def test_cpu_always_available(tmp_path):
    encs = by_id(detect(run=make_run(CPU_LIST), dri_path=tmp_path / "none", nvidia_path=nv(tmp_path)))
    cpu = encs["cpu"]
    assert cpu.available is True
    assert cpu.codecs == ["h264", "hevc", "av1"]


def test_cpu_without_av1_encoder_drops_av1(tmp_path):
    encs = by_id(detect(run=make_run(" V libx264\n V libx265\n"), dri_path=tmp_path / "none", nvidia_path=nv(tmp_path)))
    assert encs["cpu"].codecs == ["h264", "hevc"]
    assert "AV1" in encs["cpu"].reason


def test_cpu_unreadable_encoder_list_assumes_h264_hevc(tmp_path):
    def run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="")
    encs = by_id(detect(run=run, dri_path=tmp_path / "none", nvidia_path=nv(tmp_path)))
    assert encs["cpu"].available is True
    assert encs["cpu"].codecs == ["h264", "hevc"]


def test_qsv_found_with_render_device(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n")
    encs = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))
    qsv = encs["qsv"]
    assert qsv.available is True
    assert qsv.codecs == ["h264", "hevc"]
    assert any(c[0][0] == "ffmpeg" and "h264_qsv" in c[0] for c in run.calls)


def test_av1_hardware_unavailable_has_plain_reason(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n")
    encoders = detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path))
    assert "cannot encode AV1" in av1_note(encoders)
    assert "cannot encode AV1" in by_id(encoders)["qsv"].reason


def test_av1_note_empty_when_hardware_offers_av1(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n V av1_qsv\n")
    encoders = detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path))
    assert by_id(encoders)["qsv"].codecs == ["h264", "hevc", "av1"]
    assert av1_note(encoders) == ""


def test_qsv_av1_test_encode_failure_drops_only_av1(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n V av1_qsv\n", fail={"av1_qsv"})
    qsv = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))["qsv"]
    assert qsv.available is True
    assert qsv.codecs == ["h264", "hevc"]


def test_no_dri_qsv_unavailable_plain_reason(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n")
    encs = by_id(detect(run=run, dri_path=tmp_path / "none", nvidia_path=nv(tmp_path)))
    assert encs["qsv"].available is False
    assert encs["qsv"].codecs == []
    assert "Add /dev/dri" in encs["qsv"].reason
    assert encs["vaapi"].available is False


def test_encoder_missing_from_ffmpeg_unavailable(tmp_path):
    encs = by_id(detect(run=make_run(CPU_LIST), dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))
    assert encs["qsv"].available is False
    assert encs["qsv"].reason


def test_nvenc_found_via_fake_nvidia_path(tmp_path):
    nvidia = tmp_path / "nvidia0"
    nvidia.touch()
    run = make_run(CPU_LIST + " V h264_nvenc\n V hevc_nvenc\n V av1_nvenc\n", nvidia_ok=False)
    encs = by_id(detect(run=run, dri_path=tmp_path / "none", nvidia_path=nvidia))
    assert encs["nvenc"].available is True
    assert encs["nvenc"].codecs == ["h264", "hevc", "av1"]


def test_vaapi_for_render_device(tmp_path):
    run = make_run(CPU_LIST + " V h264_vaapi\n V hevc_vaapi\n")
    encs = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))
    assert encs["vaapi"].available is True
    assert encs["vaapi"].label == "Graphics chip (VAAPI)"
    assert encs["vaapi"].codecs == ["h264", "hevc"]


def test_ffmpeg_missing_nothing_crashes(tmp_path):
    encs = by_id(detect(run=make_run(raises=FileNotFoundError("ffmpeg")), dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))
    assert encs["cpu"].available is False
    assert "ffmpeg" in encs["cpu"].reason
    assert encs["qsv"].available is False


def test_timeout_is_failure(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n", timeout={"hevc_qsv"})
    qsv = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))["qsv"]
    assert qsv.codecs == ["h264"]
    assert all(c[1].get("timeout") == 20 for c in run.calls if "-c:v" in c[0])


def _enc_cmds(run):
    return [c[0] for c in run.calls if "-c:v" in c[0]]


def test_qsv_command_uses_render_path_and_qsv_chain(tmp_path):
    d = dri(tmp_path)
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n")
    detect(run=run, dri_path=d, nvidia_path=nv(tmp_path))
    cmd = next(c for c in _enc_cmds(run) if "h264_qsv" in c)
    assert f"vaapi=va:{d / 'renderD128'}" in cmd
    assert "qsv=hw@va" in cmd
    assert cmd[-3:] == ["-f", "null", "-"]
    assert cmd[cmd.index("-vf") + 1].endswith("format=qsv")


def test_vaapi_command_uses_render_path(tmp_path):
    d = dri(tmp_path)
    run = make_run(CPU_LIST + " V h264_vaapi\n")
    detect(run=run, dri_path=d, nvidia_path=nv(tmp_path))
    cmd = next(c for c in _enc_cmds(run) if "h264_vaapi" in c)
    assert f"vaapi=va:{d / 'renderD128'}" in cmd
    assert cmd[-3:] == ["-f", "null", "-"]


def test_no_shell_true(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n")
    detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path))
    assert run.calls
    assert all(not kw.get("shell") for _, kw in run.calls)
    assert all(isinstance(c, list) for c, _ in run.calls)


def test_hw_helpers():
    from zilcho_forge.hardware import hw_filter, hw_init_args
    assert hw_filter("cpu") is None and hw_filter("nvenc") is None
    assert hw_filter("vaapi") == "format=nv12,hwupload"
    assert hw_init_args("nvenc", None) == [] and hw_init_args("cpu", None) == []


def test_nvenc_found_via_nvidia_smi(tmp_path):
    run = make_run(CPU_LIST + " V h264_nvenc\n", nvidia_ok=True)
    encs = by_id(detect(run=run, dri_path=tmp_path / "none", nvidia_path=nv(tmp_path)))
    assert encs["nvenc"].available is True
    assert any(c[0][0] == "nvidia-smi" for c in run.calls)


def test_nvenc_missing_reason(tmp_path):
    run = make_run(CPU_LIST, nvidia_ok=False)
    r = by_id(detect(run=run, dri_path=tmp_path / "none", nvidia_path=nv(tmp_path)))["nvenc"]
    assert r.available is False
    assert r.reason == "No NVIDIA graphics card found. Add the NVIDIA runtime to the container to use NVENC."


def test_encoder_missing_from_ffmpeg_wording(tmp_path):
    r = by_id(detect(run=make_run(CPU_LIST), dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))["qsv"]
    assert "no h264_qsv encoder" in r.reason
    assert "test encode failed" not in r.reason


def test_failed_test_encode_wording(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n", fail={"h264_qsv"})
    r = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))["qsv"]
    assert r.available is False
    assert "test encode failed" in r.reason


def test_libaom_alone_not_cpu_av1(tmp_path):
    encs = by_id(detect(run=make_run(" V libx264\n V libaom-av1\n"), dri_path=tmp_path / "none", nvidia_path=nv(tmp_path)))
    assert "av1" not in encs["cpu"].codecs


# ---- speeds -------------------------------------------------------------

def test_cpu_and_nvenc_report_all_speeds_vaapi_none(tmp_path):
    run = make_run(CPU_LIST + " V h264_nvenc\n V h264_vaapi\n")
    encs = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))
    assert encs["cpu"].speeds == list(SPEEDS)
    assert encs["nvenc"].speeds == list(SPEEDS)
    assert encs["vaapi"].available and encs["vaapi"].speeds == []
    assert encs["qsv"].speeds == []  # not available here


def test_qsv_speeds_leave_out_rejected_preset(tmp_path):
    base = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n")

    def run(cmd, **kw):
        if "-preset" in cmd and cmd[cmd.index("-preset") + 1] == "veryfast":
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        return base(cmd, **kw)

    qsv = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))["qsv"]
    assert qsv.speeds == ["fast", "medium", "slow", "veryslow"]


def test_qsv_speeds_tested_on_an_available_codec(tmp_path):
    run = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n", fail={"hevc_qsv"})
    qsv = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))["qsv"]
    assert qsv.speeds == list(SPEEDS)
    presets = [c for c in _enc_cmds(run) if "-preset" in c and any(a.endswith("_qsv") for a in c)]
    assert presets and all("h264_qsv" in c and c[-3:] == ["-f", "null", "-"] for c in presets)
    assert all(c[1].get("timeout") == 20 for c in run.calls if "-c:v" in c[0])


def test_ten_bit_is_probed_separately(tmp_path):
    base = make_run(CPU_LIST + " V h264_qsv\n V hevc_qsv\n")

    def run(cmd, **kwargs):
        if "hevc_qsv" in cmd and "main10" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        return base(cmd, **kwargs)

    encs = by_id(detect(run=run, dri_path=dri(tmp_path), nvidia_path=nv(tmp_path)))
    assert "hevc" in encs["qsv"].codecs and encs["qsv"].ten_bit_codecs == []
    assert "hevc" in encs["cpu"].ten_bit_codecs


def test_ffmpeg_missing_has_no_speeds(tmp_path):
    encs = detect(run=make_run(raises=FileNotFoundError("ffmpeg")), dri_path=dri(tmp_path),
                  nvidia_path=nv(tmp_path))
    assert all(e.speeds == [] for e in encs)
