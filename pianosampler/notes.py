"""Notennamen, MIDI-Nummern und Dynamikbezeichnungen.

Konvention: wissenschaftliche Notation, C4 = MIDI 60 (eingestrichenes c).
Damit gilt: A0 = 21 (tiefste Klaviertaste), C8 = 108 (höchste).
"""
from __future__ import annotations

import re

NOTE_NAMES_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_PITCH_CLASS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11, "H": 11}
_NOTE_RE = re.compile(r"^\s*([A-Ha-h])\s*(#|s|b|es|is)?\s*((?:-|m)?\d+)\s*$")

# Benannte Notenabstände -> Halbtöne
STEP_NAMES = {
    "every_key": 1,
    "semitone": 1,
    "minor_second": 1,
    "whole_tone": 2,
    "major_second": 2,
    "minor_third": 3,
    "major_third": 4,
    "fourth": 5,
    "perfect_fourth": 5,
    "tritone": 6,
    "fifth": 7,
    "octave": 12,
}

DEFAULT_DYNAMICS = {
    1: ["mf"],
    2: ["p", "f"],
    3: ["p", "mf", "f"],
    4: ["pp", "mp", "mf", "ff"],
    5: ["pp", "p", "mf", "f", "ff"],
    6: ["pp", "p", "mp", "mf", "f", "ff"],
    7: ["ppp", "pp", "p", "mf", "f", "ff", "fff"],
    8: ["ppp", "pp", "p", "mp", "mf", "f", "ff", "fff"],
}

DYNAMIC_SPOKEN = {
    "pppp": "pianopianissimo",
    "ppp": "pianissimo piano",
    "pp": "pianissimo",
    "p": "piano",
    "mp": "mezzopiano",
    "mf": "mezzoforte",
    "f": "forte",
    "ff": "fortissimo",
    "fff": "forte fortissimo",
    "ffff": "fortefortissimo",
}


def note_to_midi(name: str | int) -> int:
    """'C4' -> 60, 'C#3'/'Cs3'/'Db3' -> 49, 'A0' -> 21. Ganze Zahlen werden durchgereicht."""
    if isinstance(name, int):
        midi = name
    else:
        s = str(name).strip()
        if s.isdigit():
            midi = int(s)
        else:
            m = _NOTE_RE.match(s)
            if not m:
                raise ValueError(f"Ungültiger Notenname: {name!r} (erwartet z. B. 'C4', 'F#2', 'Bb1')")
            letter, acc, octave = m.group(1).upper(), m.group(2) or "", int(m.group(3).replace("m", "-"))
            pc = _PITCH_CLASS[letter]
            if acc in ("#", "s", "is"):
                pc += 1
            elif acc in ("b", "es"):
                pc -= 1
            midi = (octave + 1) * 12 + pc
    if not 0 <= midi <= 127:
        raise ValueError(f"MIDI-Nummer außerhalb 0..127: {name!r} -> {midi}")
    return midi


def midi_to_note(midi: int) -> str:
    """60 -> 'C4', 49 -> 'C#3' (Anzeige-Schreibweise)."""
    return f"{NOTE_NAMES_SHARP[midi % 12]}{midi // 12 - 1}"


def midi_to_file_note(midi: int) -> str:
    """Dateinamen-sichere Schreibweise: 49 -> 'Cs3' ('#' macht in SFZ/Shells Ärger)."""
    return midi_to_note(midi).replace("#", "s").replace("-", "m")


def midi_to_spoken(midi: int) -> str:
    """Für die Sprachausgabe (deutsch): 49 -> 'Cis 3', 58 -> 'Ais 3', 59 -> 'H 3'."""
    names = ["C", "Cis", "D", "Dis", "E", "F", "Fis", "G", "Gis", "A", "Ais", "H"]
    return f"{names[midi % 12]} {midi // 12 - 1}"


def parse_step(step: int | str) -> int:
    if isinstance(step, int):
        semis = step
    else:
        key = str(step).strip().lower().replace(" ", "_").replace("-", "_")
        if key.isdigit():
            semis = int(key)
        elif key in STEP_NAMES:
            semis = STEP_NAMES[key]
        else:
            raise ValueError(f"Unbekannter Notenabstand {step!r}. Erlaubt: Zahl (Halbtöne) oder {sorted(STEP_NAMES)}")
    if semis < 1:
        raise ValueError("Notenabstand muss >= 1 Halbton sein")
    return semis


def note_grid(start: int, end: int, step: int, include_end: bool = True) -> list[int]:
    """Gesampelte Noten von start bis end im Abstand step (Halbtöne)."""
    if end < start:
        raise ValueError("Endnote liegt unter der Startnote")
    notes = list(range(start, end + 1, step))
    if include_end and notes[-1] != end:
        notes.append(end)
    return notes


def frequency(midi: int) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def velocity_ranges(layers: int) -> list[tuple[int, int]]:
    """Lineare Aufteilung 1..127 auf n Layer. 8 Layer -> (1,15),(16,31),...,(112,127)."""
    if layers < 1 or layers > 127:
        raise ValueError("Layeranzahl muss 1..127 sein")
    out = []
    for i in range(layers):
        lo = (i * 127) // layers + 1
        hi = ((i + 1) * 127) // layers
        out.append((lo, hi))
    return out
