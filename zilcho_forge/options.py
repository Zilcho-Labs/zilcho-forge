"""The choices one conversion is made with: speed, quality, languages and extras."""
import json
from dataclasses import asdict, dataclass, fields

SPEEDS = ("veryfast", "fast", "medium", "slow", "veryslow")
QUALITIES = ("smallest", "smaller", "balanced", "better", "best")
QUALITY_MIN, QUALITY_MAX = 14, 36
BOOSTS = {"off": 0, "auto": 0, "low": 3, "medium": 6, "high": 9}  # extra loudness in dB ("auto" measures first)
# subtitles from Zilcho Subs: not at all, after converting, or before (packed inside)
SUBS = ("off", "now", "first")

_FLAGS = ("pack_subtitles", "move_subtitles", "level_audio", "rename", "unmonitor")
_LANGS = ("audio_langs", "sub_langs")


@dataclass(frozen=True)
class ConvertOptions:
    speed: str = "medium"
    quality: str = "balanced"
    audio_langs: tuple[str, ...] | None = None  # None keeps every language
    sub_langs: tuple[str, ...] | None = None
    pack_subtitles: bool = False
    move_subtitles: bool = False
    level_audio: bool = False
    boost: str = "off"
    rename: bool = False      # give the new video a descriptive name afterwards
    unmonitor: bool = False   # stop Sonarr/Radarr monitoring it
    subs: str = "off"         # ask Zilcho Subs for missing subtitles
    quality_value: int | None = None  # exact encoder value; None uses the saved preset
    output_bit_depth: int | None = None  # None keeps the source-based selection

    def __post_init__(self):
        if self.output_bit_depth is not None and (type(self.output_bit_depth) is not int
                                                  or self.output_bit_depth not in (8, 10)):
            raise ValueError("Choose 8-bit, 10-bit, or Match Source.")
        value = self.quality_value
        if value is not None and (type(value) is not int or not QUALITY_MIN <= value <= QUALITY_MAX):
            raise ValueError(f"encoder quality must be between {QUALITY_MIN} and {QUALITY_MAX}")
        for name, allowed in (("speed", SPEEDS), ("quality", QUALITIES), ("boost", tuple(BOOSTS)),
                              ("subs", SUBS)):
            value = getattr(self, name)
            if value not in allowed:
                raise ValueError(f"unknown {name}: {value!r}")
        for name in _LANGS:
            value = getattr(self, name)
            if value is None:
                continue
            # a bare string would silently become a list of single letters
            if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"{name} must be a list of language codes")
            object.__setattr__(self, name, tuple(value))

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str | None) -> "ConvertOptions":
        """Read saved options. Empty or unusable text gives the defaults (which keep
        every track); unknown keys are ignored."""
        if not text:
            return cls()
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                return cls()
            known = {f.name: data[f.name] for f in fields(cls) if f.name in data}
            if any(not isinstance(known[n], bool) for n in _FLAGS if n in known):
                return cls()
            return cls(**known)
        except (ValueError, TypeError, RecursionError):
            return cls()
