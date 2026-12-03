import pytest

from pianosampler.config import Config


@pytest.fixture
def small_cfg(tmp_path):
    def make(**over):
        data = {
            "project": {"name": "T", "output_dir": str(tmp_path)},
            "audio": {"mode": "dry_run", "channels": [{"input": 1, "mic": "closeL"}, {"input": 2, "mic": "closeR"},
                                                      {"input": 3, "mic": "room"}]},
            "notes": {"start": "C4", "end": "E4", "step": "major_third"},
            "dynamics": {"layers": 3},
            "articulations": {"pedOff": {"round_robins": 2}, "pedOn": {"round_robins": 1},
                              "release": {"enabled": True, "play_layers": [1, 3], "hold_s": 0.5}},
            "durations": {"max_length_s": {"C4": 3.0}},
            "calibration": {"anchor_notes": ["C4"], "takes_per_layer": 2},
            "speech": {"enabled": False},
        }
        for k, v in over.items():
            data[k] = {**data.get(k, {}), **v} if isinstance(v, dict) else v
        return Config.model_validate(data)
    return make
