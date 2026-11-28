import pytest

from zilcho_forge.db import FileRow
from zilcho_forge.savings import Savings, estimate_size, savings_for_folder


def row(size=1000, codec="h264", state="pending", path="a.mkv"):
    return FileRow(
        path=path, size_bytes=size, mtime=0.0, video_codec=codec, duration_s=60.0,
        width=1920, height=1080, bit_depth=8, hdr=False, dolby_vision=False,
        audio_tracks=1, subtitle_tracks=0, nlink=1, state=state, fail_reason="",
    )


def test_h264_to_h265_smallest_is_55_percent():
    assert estimate_size(row(1000, "h264"), "hevc", "smallest") == 550


def test_already_h265_saves_nothing():
    r = row(1000, "hevc")
    assert estimate_size(r, "hevc", "smallest") == 1000
    s = savings_for_folder([r], "hevc", "smallest")
    assert s.saved_bytes == 0 and s.estimated_bytes == 1000


def test_folder_sum_matches_files():
    rows = [row(1000, "h264", path="a"), row(2000, "mpeg2video", path="b"), row(500, "hevc", path="c")]
    s = savings_for_folder(rows, "hevc", "smallest")
    est = sum(estimate_size(r, "hevc", "smallest") for r in rows)
    assert s == Savings(3500, est, 3500 - est, low_saved=3500 - est, high_saved=3500 - est)
    assert est == 550 + 800 + 500


def test_failed_row_zero_savings():
    s = savings_for_folder([row(1000, "h264", state="failed")], "hevc", "smallest")
    assert (s.current_bytes, s.estimated_bytes, s.saved_bytes) == (1000, 1000, 0)


def test_never_larger_than_current():
    assert estimate_size(row(1000, "hevc"), "h264", "smallest") == 1000


def test_unknown_codec_uses_other_ratio():
    assert estimate_size(row(1000, "somethingweird"), "hevc", "smallest") == 400
    assert estimate_size(row(1000, "vc1"), "hevc", "fast") == 500


def test_fast_vs_smallest_differ_for_h264_to_hevc():
    assert estimate_size(row(1000), "hevc", "fast") == 700
    assert estimate_size(row(1000), "hevc", "smallest") == 550


def test_copy_and_av1_targets():
    assert estimate_size(row(1000), "copy", "smallest") == 1000
    assert estimate_size(row(1000, "h264"), "av1", "fast") == 450


def test_zero_and_negative_size_do_not_crash():
    assert estimate_size(row(0), "hevc", "smallest") == 0
    assert estimate_size(row(-5), "hevc", "smallest") == 0
    s = savings_for_folder([row(0), row(-5)], "hevc", "fast")
    assert s.saved_bytes == 0


def test_quality_scales_a_converted_estimate():
    got = [estimate_size(row(1000), "hevc", "smallest", q)
           for q in ("smallest", "smaller", "balanced", "better", "best")]
    assert got == pytest.approx([412.5, 478.5, 550, 632.5, 715], abs=0.6)


def test_quality_never_goes_above_current_size_or_touches_skipped_files():
    assert estimate_size(row(1000, "hevc"), "h264", "smallest", "best") == 1000
    assert estimate_size(row(1000, "hevc"), "hevc", "smallest", "smallest") == 1000
    assert estimate_size(row(1000), "copy", "smallest", "smallest") == 1000
    assert savings_for_folder([row(1000)], "hevc", "smallest", "smaller").saved_bytes > 450
