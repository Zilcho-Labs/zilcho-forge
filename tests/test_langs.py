import pytest

from zilcho_forge.langs import norm_lang


@pytest.mark.parametrize("code,want", [
    ("eng", "eng"), ("en", "eng"), ("EN", "eng"), (" english ", "eng"), ("English", "eng"),
    ("en-US", "eng"), ("pt_BR", "por"), ("ja", "jpn"), ("jpn", "jpn"), ("Japanese", "jpn"),
    ("fr", "fre"), ("fra", "fre"), ("fre", "fre"), ("de", "ger"), ("deu", "ger"),
    ("zh", "chi"), ("zho", "chi"), ("zh-Hans", "chi"), ("es", "spa"), ("it", "ita"),
    ("ko", "kor"), ("ru", "rus"), ("pt", "por"), ("nl", "dut"), ("nld", "dut"),
    ("ces", "cze"), ("el", "gre"), ("ell", "gre"), ("fa", "per"), ("ron", "rum"),
    ("hi", "hin"), ("ar", "ara"), ("sv", "swe"), ("pl", "pol"), ("fil", "fil"),
    ("yue", "yue"), ("mul", "mul"), ("zxx", "zxx"), ("spanish", "spa"),
])
def test_known_codes(code, want):
    assert norm_lang(code) == want


@pytest.mark.parametrize("code", [None, "", "  ", "und", "unknown", "xx", "sdh", "dub",
                                  "gibberish", "-", "123"])
def test_empty_or_unknown_is_und(code):
    assert norm_lang(code) == "und"
