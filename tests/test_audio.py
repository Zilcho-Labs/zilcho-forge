"""Tests for Auto Audio Check & Boost, Quiet Audio scanner, and Multi-Restore."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from zilcho_forge import audio
from zilcho_forge.config import Settings
from zilcho_forge.convert import convert_file
from zilcho_forge.db import Database
from zilcho_forge.ffmpeg_cmd import build_command
from zilcho_forge.guard import level_for
from zilcho_forge.main import create_app
from zilcho_forge.options import ConvertOptions
from zilcho_forge.probe import MediaInfo, Track
from zilcho_forge.tracks import plan_tracks


def _audio_track(index=1, lang="eng", default=True, channels=6, forge=""):
    return Track(index=index, kind="audio", codec="ac3", language=lang,
                 title="", default=default, forced=False, channels=channels, forge=forge)


def _info(path: Path, duration_s=5400.0, tracks=None, size_bytes=1024):
    tracks = tuple(tracks) if tracks is not None else (_audio_track(),)
    return MediaInfo(
        path=path, size_bytes=size_bytes, duration_s=duration_s, video_codec="hevc",
        width=1920, height=1080, bit_depth=8,
        hdr=False, dolby_vision=False,
        audio_tracks=sum(1 for t in tracks if t.kind == "audio"),
        subtitle_tracks=sum(1 for t in tracks if t.kind == "subtitle"),
        nlink=1, tracks=tracks,
    )


def test_sample_spans_short_vs_long():
    assert audio.sample_spans(45.0) == [(0.0, 45.0)]
    spans = audio.sample_spans(6000.0)
    assert len(spans) == 9
    starts = [s for s, _ in spans]
    lengths = [l for _, l in spans]
    assert starts == [600.0, 1200.0, 1800.0, 2400.0, 3000.0, 3600.0, 4200.0, 4800.0, 5400.0]
    assert all(l == 15.0 for l in lengths)


def test_parse_loudnorm_json():
    stderr = """
    [Parsed_loudnorm_0 @ 0x1] {
        "input_i" : "-29.40",
        "input_tp" : "-4.20",
        "input_lra" : "12.50"
    }
    """
    assert audio.parse_loudnorm_json(stderr) == (-29.4, -4.2)
    assert audio.parse_loudnorm_json('{"input_i": "-inf", "input_tp": "-inf"}') == (None, None)
    assert audio.parse_loudnorm_json("no json here") == (None, None)


def test_recommend_gain_thresholds_and_cap():
    assert audio.recommend_gain(-16.5) == 0.0
    assert audio.recommend_gain(-20.0) == 0.0
    assert audio.recommend_gain(-20.5) == 4.5
    assert audio.recommend_gain(-26.5) == 10.5
    assert audio.recommend_gain(-38.0) == 16.0  # capped safely at MAX_GAIN_DB
    assert audio.recommend_gain(-70.0) == 0.0   # silence left alone


def test_analyze_loudness_median_ignores_loud_action_spike_and_silence():
    # Quiet movie with 1 loud action burst + 1 silent clip -> median stays quiet (-28.2 LUFS)
    # and wide spread triggers auto-leveling.
    readings = iter([
        (-29.0, -5.0), (-11.0, -0.5), (-28.5, -4.0), (-70.0, -70.0), (-28.0, -3.5),
        (-30.0, -6.0), (-27.5, -3.0), (-29.5, -5.5), (-26.0, -2.5),
    ])

    def fake_measure(path, track_index, start, length, threads, should_cancel=None):
        return next(readings)

    report = audio.analyze_loudness(Path("movie.mkv"), 6000.0, measure=fake_measure)
    assert report is not None
    assert report.clips_checked == 8  # -70.0 silence ignored
    assert report.lufs == -28.2       # median of 8 non-silent clips
    assert report.true_peak == -0.5
    assert report.quiet is True
    assert report.recommended_gain_db == 12.2
    assert report.spread_lu == 19.0
    assert report.needs_leveling is True


def test_analyze_loudness_even_quiet_mix_does_not_need_leveling():
    # Uniformly quiet mix with plenty of peak headroom -> flat gain, no leveling needed.
    readings = iter([(-24.0, -14.0)] * 9)
    report = audio.analyze_loudness(Path("even.mkv"), 6000.0,
                                    measure=lambda *a, **kw: next(readings))
    assert report is not None
    assert report.quiet is True
    assert report.recommended_gain_db == 8.0
    assert report.spread_lu == 0.0
    assert report.needs_leveling is False


def test_plan_tracks_and_ffmpeg_cmd_for_auto_boost():
    tracks = [_audio_track(index=1, channels=6)]
    opts = ConvertOptions(boost="auto")

    # Normal audio -> no effect track added
    plan_ok = plan_tracks(tracks, [], opts, auto_boost_db=0.0)
    assert plan_ok.effect is None
    assert plan_ok.boost_db == 0.0

    # Quiet even audio -> adds AAC auto-boosted track + peak limiter, keeps original untouched
    plan_q = plan_tracks(tracks, [], opts, auto_boost_db=8.5, auto_level=False)
    assert plan_q.effect == tracks[0]
    assert plan_q.boost_db == 8.5
    assert plan_q.auto_level is False
    cmd = build_command(Path("in.mkv"), Path("out.mkv"), "copy", "cpu", 2,
                        options=opts, plan=plan_q, duration_s=100.0)
    assert "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] == "copy"
    assert "-filter:a:1" in cmd
    assert cmd[cmd.index("-filter:a:1") + 1] == "volume=8.5dB,alimiter=limit=0.95"
    assert "title=Auto-boosted (+8.5 dB)" in cmd

    # Quiet wide-dynamic-range audio -> boost+limit FIRST, then smooth dynaudnorm
    plan_wide = plan_tracks(tracks, [], opts, auto_boost_db=16.0, auto_level=True)
    assert plan_wide.auto_level is True
    cmd_wide = build_command(Path("in.mkv"), Path("out.mkv"), "copy", "cpu", 2,
                             options=opts, plan=plan_wide, duration_s=100.0)
    assert cmd_wide[cmd_wide.index("-filter:a:1") + 1] == (
        "volume=16dB,alimiter=limit=0.95,dynaudnorm=f=250:g=15:p=0.9:m=6"
    )
    assert "title=Auto-boosted (+16 dB), evened out" in cmd_wide

    # Already Forge-adjusted with untouched original -> replaces old Forge track from original
    adjusted = [_audio_track(index=1, default=False), _audio_track(index=2, default=True, forge="adjusted")]
    plan_rep = plan_tracks(adjusted, [], opts, auto_boost_db=12.0, auto_level=True)
    assert plan_rep.audio == [adjusted[0]]
    assert plan_rep.effect == adjusted[0]
    assert plan_rep.expected_audio == 2
    assert any("Replaced the previous Forge audio track" in w for w in plan_rep.warnings)

    # Only Forge-adjusted track (no untouched original) -> refuses to stack
    forge_only = [_audio_track(index=1, forge="adjusted")]
    plan_dup = plan_tracks(forge_only, [], opts, auto_boost_db=8.5)
    assert plan_dup.effect is None
    assert any("no untouched original" in w for w in plan_dup.warnings)


def test_convert_file_auto_boost_smart_skips_when_already_ok(tmp_path, monkeypatch):
    src = tmp_path / "already_ok.mkv"
    src.write_bytes(b"0" * 1024)
    monkeypatch.setattr("zilcho_forge.convert.probe", lambda p: _info(Path(p)))

    called = []

    def fail_if_called(*args, **kwargs):
        called.append(True)
        raise AssertionError("ffmpeg encode should not run when no boost is needed")

    ok_report = audio.LoudnessReport(lufs=-17.2, true_peak=-1.5, clips_checked=9,
                                     quiet=False, recommended_gain_db=0.0)
    res = convert_file(
        src, "copy", "cpu", tmp_path / "tmp", False, 2,
        run_encode=fail_if_called,
        options=ConvertOptions(boost="auto"),
        analyze_audio=lambda *a, **kw: ok_report,
    )
    assert res.ok is True
    assert res.skipped is True
    assert not called
    assert "already fine" in res.audio_note
    assert res.audio_lufs == -17.2


def test_convert_file_skips_already_adjusted_file_when_forge_track_is_ok(tmp_path, monkeypatch):
    src = tmp_path / "good_forge.mkv"
    src.write_bytes(b"0" * 1024)
    tracks = (_audio_track(index=1, default=False), _audio_track(index=2, default=True, forge="adjusted"))
    monkeypatch.setattr("zilcho_forge.convert.probe", lambda p: _info(Path(p), tracks=tracks))

    measured_tracks = []

    def fake_analyze(path, dur, track_index=None, **kw):
        measured_tracks.append(track_index)
        return audio.LoudnessReport(lufs=-15.5, true_peak=-1.0, clips_checked=9,
                                    quiet=False, recommended_gain_db=0.0)

    res = convert_file(
        src, "copy", "cpu", tmp_path / "tmp", False, 2,
        run_encode=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not encode")),
        options=ConvertOptions(boost="auto"),
        analyze_audio=fake_analyze,
    )
    assert res.ok is True
    assert res.skipped is True
    assert measured_tracks == [2]  # checked active Forge track and stopped


def test_convert_file_reboosts_already_adjusted_file_from_original_when_still_quiet(tmp_path, monkeypatch):
    src = tmp_path / "still_quiet.mkv"
    src.write_bytes(b"0" * 1024)
    tracks = (_audio_track(index=1, default=False), _audio_track(index=2, default=True, forge="adjusted"))
    monkeypatch.setattr("zilcho_forge.convert.probe", lambda p: _info(Path(p), tracks=tracks))

    measured_tracks = []

    def fake_analyze(path, dur, track_index=None, **kw):
        measured_tracks.append(track_index)
        if track_index == 2:
            # Active Forge track is still too quiet
            return audio.LoudnessReport(lufs=-25.2, true_peak=-0.4, clips_checked=9,
                                        quiet=True, recommended_gain_db=9.2,
                                        spread_lu=25.0, needs_leveling=True)
        # Untouched original track
        return audio.LoudnessReport(lufs=-35.0, true_peak=-8.5, clips_checked=9,
                                    quiet=True, recommended_gain_db=16.0,
                                    spread_lu=25.0, needs_leveling=True)

    seen_cmd = []

    def fake_encode(cmd, *a, **kw):
        seen_cmd.extend(cmd)
        # Return cancel-like failure after capturing cmd so we don't need real ffmpeg media
        return SimpleNamespace(returncode=1, cancelled=True, timed_out=False, stderr="", frames=0)

    res = convert_file(
        src, "copy", "cpu", tmp_path / "tmp", False, 2,
        run_encode=fake_encode,
        options=ConvertOptions(boost="auto"),
        analyze_audio=fake_analyze,
    )
    assert measured_tracks == [2, 1]  # checked Forge track, saw quiet, then measured original
    assert "-map" in seen_cmd
    # Mapped original track 0:1 twice (original copy + fresh boosted copy), dropped old 0:2
    maps = [seen_cmd[i + 1] for i, a in enumerate(seen_cmd) if a == "-map"]
    assert maps == ["0:v", "0:1", "0:1", "0:t?"]
    assert seen_cmd[seen_cmd.index("-filter:a:1") + 1] == (
        "volume=16dB,alimiter=limit=0.95,dynaudnorm=f=250:g=15:p=0.9:m=6"
    )
    assert res.audio_leveled is True
    assert "+16 dB + evened out" in res.audio_note


def test_audio_scan_sorts_quietest_first_and_skips_unchanged(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    quiet_a = lib / "AvP.2004.mkv"
    quiet_b = lib / "Whisper.2008.mkv"
    normal = lib / "Loud.2024.mkv"
    for f in (quiet_a, quiet_b, normal):
        f.write_bytes(b"video")

    db = Database(tmp_path / "forge.db")
    for f in (quiet_a, quiet_b, normal):
        st = f.stat()
        info = _info(f, duration_s=5000.0, size_bytes=st.st_size)
        db.upsert_file(info, mtime=st.st_mtime)

    reports = {
        quiet_a.name: audio.LoudnessReport(-30.5, -4.0, 5, True, 12.0),
        quiet_b.name: audio.LoudnessReport(-25.0, -3.0, 5, True, 7.0),
        normal.name: audio.LoudnessReport(-16.5, -1.0, 5, False, 0.0),
    }
    seen = []

    def fake_analyze(path, duration_s, **kwargs):
        seen.append(Path(path).name)
        return reports[Path(path).name]

    settings = Settings(config_dir=tmp_path, temp_dir=tmp_path, library_roots=[lib])
    scanner = audio.AudioScan(db, settings, busy=lambda: False, analyze=fake_analyze, wait_s=0.01)
    assert scanner.start([lib])
    scanner.join(5)

    res = scanner.results()
    assert res["checked"] == 3
    assert res["quiet_count"] == 2
    assert [Path(x["path"]).name for x in res["quiet_files"]] == ["AvP.2004.mkv", "Whisper.2008.mkv"]
    assert res["quiet_files"][0]["recommended_gain"] == 12.0

    # Second run skips unchanged files
    seen.clear()
    assert scanner.start([lib], again=False)
    scanner.join(5)
    assert seen == []


def test_guard_levels_for_new_endpoints():
    assert level_for("GET", "/api/audio-check") == "user"
    assert level_for("POST", "/api/audio-check") == "admin"
    assert level_for("POST", "/api/audio-check/pause") == "admin"
    assert level_for("POST", "/api/review/restore") == "admin"


def test_review_restore_many_api(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    review_dir = tmp_path / "waiting"
    lib.mkdir()
    review_dir.mkdir()
    app = create_app(Settings(config_dir=tmp_path / "cfg", temp_dir=tmp_path / "tmp",
                              library_roots=[lib], review_dir=review_dir),
                     detect=lambda: [], system=lambda: {})

    # Sign in as super admin
    client = TestClient(app)
    code = app.state.accounts.setup_code()
    r = client.post("/api/auth/setup", json={
        "code": code, "username": "admin", "name": "Admin",
        "password": "StrongPassword!123",
    })
    assert r.status_code == 200

    # Stub restore_many to verify batch API routing and response format
    def fake_restore_many(ids):
        return [
            SimpleNamespace(ok=True, reason="The original is back.", code="") if i == 1
            else SimpleNamespace(ok=False, reason="That item was not found.", code="not_found")
            for i in ids
        ]

    monkeypatch.setattr(app.state.review, "restore_many", fake_restore_many)
    resp = client.post("/api/review/restore", json={"ids": [1, 2, 1]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["restored"] == 1
    assert [x["id"] for x in body["results"]] == [1, 2]
    assert body["results"][0]["ok"] is True
    assert body["results"][1]["ok"] is False
