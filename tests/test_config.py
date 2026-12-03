import pytest
from pydantic import ValidationError

from pianosampler.cli import EXAMPLE
from pianosampler.config import Config, load_config


def test_example_config_loads():
    cfg = load_config(EXAMPLE)
    assert cfg.audio.samplerate == 48000 and cfg.audio.bit_depth == 24
    assert cfg.dynamics.names[3] == "mp"


def test_defaults():
    cfg = Config()
    assert cfg.audio.reference_mics == ["closeL", "closeR"]
    assert len(cfg.dynamics.names) == 8


@pytest.mark.parametrize("bad", [
    {"audio": {"channels": [{"input": 1, "mic": "a"}, {"input": 1, "mic": "b"}]}},
    {"audio": {"channels": [{"input": 1, "mic": "a"}, {"input": 2, "mic": "a"}]}},
    {"audio": {"channels": [{"input": 1, "mic": "a"}], "reference_mics": ["zz"]}},
    {"notes": {"start": "C5", "end": "C4"}},
    {"dynamics": {"layers": 4, "names": ["p", "f"]}},
    {"order": {"nesting": ["note", "layer", "rr"]}},
    {"filename_template": "{project}_{note}_{mic}"},
    {"articulations": {"pedOn": {"layers": [9]}}},
    {"unknown_key": 1},
])
def test_invalid(bad):
    with pytest.raises(ValidationError):
        Config.model_validate(bad)


def test_mic_names_sanitized():
    cfg = Config.model_validate({"audio": {"channels": [{"input": 1, "mic": "U87 nah/L"}]}})
    assert cfg.audio.mics == ["U87-nah-L"]


def test_fingerprint_changes_with_mics():
    a = Config()
    b = Config.model_validate({"audio": {"channels": [{"input": 1, "mic": "x"}]}})
    assert a.fingerprint() != b.fingerprint()
