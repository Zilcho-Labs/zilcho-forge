"""Conversions use every processor core the container is allowed, unless told otherwise."""
import pytest

from zilcho_forge import config
from zilcho_forge.config import available_cpus, load_settings
from zilcho_forge.ffmpeg_cmd import build_command


def cpus(tmp_path, files=None, affinity=8):
    for name, text in (files or {}).items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return available_cpus(tmp_path, lambda: affinity)


def test_no_limit_means_every_core(tmp_path):
    assert cpus(tmp_path) == 8
    assert cpus(tmp_path, {"cpu.max": "max 100000\n"}) == 8


@pytest.mark.parametrize("text, want", [("300000 100000", 3), ("250000 100000", 3),
                                        ("50000 100000", 1), ("1600000 100000", 8),
                                        ("rubbish", 8)])
def test_the_docker_cpu_limit_is_honoured(tmp_path, text, want):
    assert cpus(tmp_path, {"cpu.max": text}) == want


def test_older_docker_limit_files(tmp_path):
    files = {"cpu/cpu.cfs_quota_us": "200000", "cpu/cpu.cfs_period_us": "100000"}
    assert cpus(tmp_path, files) == 2
    assert cpus(tmp_path, {"cpu/cpu.cfs_quota_us": "-1"}) == 8


def test_pinned_cores_are_honoured(tmp_path):
    assert cpus(tmp_path, affinity=4) == 4
    assert cpus(tmp_path, affinity=0) == 1


@pytest.mark.parametrize("env", [{}, {"THREADS": "0"}, {"THREADS": ""}, {"THREADS": " auto "}])
def test_threads_are_automatic_unless_set(monkeypatch, env):
    monkeypatch.setattr(config, "available_cpus", lambda: 8)
    assert load_settings(env).threads == 8


def test_automatic_threads_are_shared_between_jobs(monkeypatch):
    monkeypatch.setattr(config, "available_cpus", lambda: 8)
    assert load_settings({"MAX_JOBS": "3"}).threads == 2
    assert load_settings({"MAX_JOBS": "20"}).threads == 1


def test_a_number_is_used_as_given(monkeypatch):
    monkeypatch.setattr(config, "available_cpus", lambda: 8)
    assert load_settings({"THREADS": "3"}).threads == 3


@pytest.mark.parametrize("threads, frames", [(1, 1), (2, 2), (4, 2), (8, 3), (32, 3)])
def test_h265_on_the_processor_can_fill_the_cores(tmp_path, threads, frames):
    cmd = build_command(tmp_path / "a.mp4", tmp_path / "b.mkv", "hevc", "cpu", threads)
    assert f"pools={threads}:frame-threads={frames}" in " ".join(cmd)
