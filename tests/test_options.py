import pytest

from zilcho_forge.options import BOOSTS, QUALITIES, SPEEDS, ConvertOptions


def test_values():
    assert SPEEDS == ("veryfast", "fast", "medium", "slow", "veryslow")
    assert QUALITIES == ("smallest", "smaller", "balanced", "better", "best")
    assert BOOSTS == {"off": 0, "auto": 0, "low": 3, "medium": 6, "high": 9}


def test_defaults():
    o = ConvertOptions()
    assert (o.speed, o.quality, o.boost) == ("medium", "balanced", "off")
    assert o.audio_langs is None and o.sub_langs is None
    assert not (o.pack_subtitles or o.move_subtitles or o.level_audio)


def test_json_round_trip():
    o = ConvertOptions("slow", "best", ("eng", "jpn"), (), True, True, True, "high")
    back = ConvertOptions.from_json(o.to_json())
    assert back == o
    assert isinstance(back.audio_langs, tuple) and back.sub_langs == ()
    assert ConvertOptions.from_json(ConvertOptions().to_json()) == ConvertOptions()


def test_lists_become_tuples():
    assert ConvertOptions(audio_langs=["eng"]).audio_langs == ("eng",)


@pytest.mark.parametrize("text", [
    None, "", "garbage", "null", "[1]", "3", '{"speed": "warp"}', '{"quality": 1}',
    '{"boost": []}', '{"audio_langs": "eng"}', '{"sub_langs": [1]}',
    '{"pack_subtitles": "false"}', "[" * 100000,
])
def test_bad_or_empty_json_gives_defaults(text):
    assert ConvertOptions.from_json(text) == ConvertOptions()


def test_unknown_keys_ignored():
    o = ConvertOptions.from_json('{"speed": "fast", "colour": "red"}')
    assert o == ConvertOptions(speed="fast")


@pytest.mark.parametrize("kw", [{"speed": "x"}, {"quality": "x"}, {"boost": "x"},
                                {"boost": []}, {"audio_langs": "eng"}])
def test_constructor_rejects_unknown_values(kw):
    with pytest.raises(ValueError):
        ConvertOptions(**kw)
