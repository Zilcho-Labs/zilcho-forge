import pytest

from zilcho_forge.naming import new_stem

HD = (1920, 800)


@pytest.mark.parametrize("old, size, codec, want", [
    ("2.Guns.2013.1080p.BluRay.x264.YIFY", HD, "hevc", "2.Guns.2013.1080p.BluRay.H265-ZilchoForge"),
    ("2 Guns (2013) Bluray-1080p", HD, "hevc", "2.Guns.2013.1080p.BluRay.H265-ZilchoForge"),
    ("Dune (2021) WEB-DL 2160p HDR DDP5.1-GRP", (3840, 1600), "av1", "Dune.2021.2160p.WEB-DL.AV1-ZilchoForge"),
    ("Blade Runner 2049 (2017)", HD, "h264", "Blade.Runner.2049.2017.1080p.H264-ZilchoForge"),
    ("1917 (2019) WEBRip", (1280, 534), "hevc", "1917.2019.720p.WEBRip.H265-ZilchoForge"),
    ("Aliens.1986.Extended.1080p.BluRay.REMUX", HD, "hevc", "Aliens.1986.Extended.1080p.BluRay.H265-ZilchoForge"),
    ("Alien (1979) Director's Cut 1080p", HD, "hevc", "Alien.1979.Directors.Cut.1080p.H265-ZilchoForge"),
    ("Heat (1995) {tmdb-949} 720p HDTV", (1280, 720), "hevc", "Heat.1995.{tmdb-949}.720p.HDTV.H265-ZilchoForge"),
    ("Kill Bill (2003) - Part 2 DVDRip", (720, 480), "hevc", "Kill.Bill.2003.Part.2.480p.DVD.H265-ZilchoForge"),
    ("Show.Name.S01E02.The.Pilot.720p.HDTV.x264-GRP", (1280, 720), "hevc",
     "Show.Name.S01E02.The.Pilot.720p.HDTV.H265-ZilchoForge"),
    ("American Dad! - S06E01E02 - Bully for Steve WEBDL-1080p", HD, "hevc",
     "American.Dad!.S06E01E02.Bully.for.Steve.1080p.WEB-DL.H265-ZilchoForge"),
    ("Spider-Man.The.Series.s02e10", (720, 576), "h264", "Spider-Man.The.Series.S02E10.576p.H264-ZilchoForge"),
])
def test_names(old, size, codec, want):
    assert new_stem(old, *size, codec) == want


@pytest.mark.parametrize("old", [
    "Home video", "1917", "S01E01", "[Group] Anime - 012 [1080p]",
    "Daily.Show.2024.05.01.Guest.1080p", "Movie (2000) - Behind the Scenes",
    "x" * 240 + " (2000)",
])
def test_unclear_names_are_left_alone(old):
    assert new_stem(old, *HD, "hevc") is None


def test_unknown_codec_or_size_leaves_the_name_alone():
    assert new_stem("Heat (1995)", *HD, "mpeg2video") is None
    assert new_stem("Heat (1995)", 0, 0, "hevc") is None


def test_naming_twice_gives_the_same_name():
    once = new_stem("Heat (1995) BluRay", *HD, "hevc")
    assert new_stem(once, *HD, "hevc") == once
    episode = new_stem("Show S01E01 Pilot WEBRip", *HD, "hevc")
    assert new_stem(episode, *HD, "hevc") == episode
