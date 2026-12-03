import pytest

from pianosampler.notes import (midi_to_file_note, midi_to_note, midi_to_spoken, note_grid, note_to_midi, parse_step,
                                velocity_ranges)


@pytest.mark.parametrize("name,midi", [("A0", 21), ("C4", 60), ("C8", 108), ("C#3", 49), ("Cs3", 49), ("Db3", 49),
                                       ("Bb1", 34), ("H2", 47), ("c4", 60), (60, 60), ("60", 60)])
def test_note_to_midi(name, midi):
    assert note_to_midi(name) == midi


def test_roundtrip():
    for m in range(0, 128):
        assert note_to_midi(midi_to_note(m)) == m
        assert note_to_midi(midi_to_file_note(m)) == m


def test_invalid():
    with pytest.raises(ValueError):
        note_to_midi("X4")
    with pytest.raises(ValueError):
        note_to_midi("C10")


def test_file_note_has_no_hash():
    assert midi_to_file_note(49) == "Cs3"
    assert midi_to_spoken(58) == "Ais 3"


def test_steps_and_grid():
    assert parse_step("minor_third") == 3
    assert parse_step(4) == 4
    assert note_grid(21, 108, 3) == list(range(21, 109, 3))  # 108 liegt auf dem Terzraster
    assert note_grid(21, 108, 4) == list(range(21, 106, 4)) + [108]
    assert note_grid(21, 108, 4, include_end=False)[-1] == 105
    assert len(note_grid(21, 108, 1)) == 88
    with pytest.raises(ValueError):
        parse_step("quarter_tone")


def test_velocity_ranges_linear_8():
    r = velocity_ranges(8)
    assert r[0] == (1, 15) and r[-1] == (112, 127)
    for (lo1, hi1), (lo2, hi2) in zip(r, r[1:]):
        assert lo2 == hi1 + 1  # lückenlos, ohne Überlappung
    assert sum(hi - lo + 1 for lo, hi in r) == 127
