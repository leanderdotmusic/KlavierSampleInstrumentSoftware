"""Konfigurationsschema (YAML) mit Validierung.

Alle Felder haben sinnvolle Defaults; siehe config/example.yaml für eine
kommentierte Vorlage.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import List, Literal, Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .notes import DEFAULT_DYNAMICS, note_to_midi, parse_step

ARTICULATIONS = ("pedOff", "pedOn", "release")
ORDER_KEYS = ("note", "articulation", "layer", "rr")
_SAFE = re.compile(r"[^A-Za-z0-9_\-]")


def safe_name(s: str) -> str:
    """Nur Buchstaben, Ziffern, '-' und '_' – für Dateinamen."""
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("Ä", "Ae"), ("Ö", "Oe"), ("Ü", "Ue"), ("ß", "ss")):
        s = s.replace(a, b)
    out = _SAFE.sub("-", s.strip())
    if not out:
        raise ValueError(f"Name {s!r} ergibt einen leeren Dateinamen")
    return out


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCfg(_Base):
    name: str = "Piano"
    output_dir: str = "~/PianoSamples"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return safe_name(v)

    @property
    def session_dir(self) -> Path:
        return Path(self.output_dir).expanduser() / self.name


class ChannelCfg(_Base):
    input: int = Field(ge=1, le=32, description="Eingang am Interface (1-basiert)")
    mic: str

    @field_validator("mic")
    @classmethod
    def _mic(cls, v: str) -> str:
        return safe_name(v)


class AudioCfg(_Base):
    mode: Literal["usb", "sd_log", "dry_run"] = "usb"
    device: str = "F8n"  # Teilstring des Gerätenamens
    samplerate: int = 48000
    bit_depth: Literal[16, 24] = 24
    blocksize: int = 1024
    channels: list[ChannelCfg] = Field(
        default_factory=lambda: [ChannelCfg(input=1, mic="closeL"), ChannelCfg(input=2, mic="closeR")]
    )
    reference_mics: list[str] = Field(default_factory=list, description="Mics für Pegel/Kalibrierung; leer = erste zwei")
    preroll_s: float = Field(1.0, ge=0.1, le=10)
    clip_dbfs: float = -0.3
    min_free_disk_gb: float = 2.0

    @model_validator(mode="after")
    def _check(self):
        mics = [c.mic for c in self.channels]
        if not mics:
            raise ValueError("audio.channels darf nicht leer sein")
        if len(set(mics)) != len(mics):
            raise ValueError(f"Mic-Namen müssen eindeutig sein: {mics}")
        inputs = [c.input for c in self.channels]
        if len(set(inputs)) != len(inputs):
            raise ValueError(f"Eingänge doppelt belegt: {inputs}")
        if not self.reference_mics:
            self.reference_mics = mics[:2]
        for m in self.reference_mics:
            if m not in mics:
                raise ValueError(f"reference_mics: {m!r} ist keinem Kanal zugeordnet")
        if self.samplerate not in (44100, 48000, 88200, 96000, 176400, 192000):
            raise ValueError(f"Ungewöhnliche Samplerate {self.samplerate}")
        return self

    @property
    def mics(self) -> list[str]:
        return [c.mic for c in self.channels]


class NotesCfg(_Base):
    start: Union[str, int] = "A0"
    end: Union[str, int] = "C8"
    step: Union[int, str] = "minor_third"
    include_end: bool = True
    explicit: Optional[List[Union[str, int]]] = Field(None, description="Explizite Notenliste, überschreibt start/end/step")

    @model_validator(mode="after")
    def _check(self):
        if note_to_midi(self.end) < note_to_midi(self.start):
            raise ValueError("notes.end liegt unter notes.start")
        parse_step(self.step)
        if self.explicit is not None:
            [note_to_midi(n) for n in self.explicit]
        return self


class DynamicsCfg(_Base):
    layers: int = Field(8, ge=1, le=16)
    names: Optional[list[str]] = None
    velocity_split: Literal["linear"] = "linear"

    @model_validator(mode="after")
    def _check(self):
        if self.names is None:
            self.names = DEFAULT_DYNAMICS.get(self.layers) or [f"L{i+1}" for i in range(self.layers)]
        if len(self.names) != self.layers:
            raise ValueError(f"dynamics.names hat {len(self.names)} Einträge, erwartet {self.layers}")
        return self


class ArticulationCfg(_Base):
    enabled: bool = True
    round_robins: int = Field(1, ge=1, le=16)
    # Welche Dynamik-Layer (1-basiert) aufgenommen werden; None = alle
    layers: Optional[list[int]] = None


class ReleaseCfg(_Base):
    enabled: bool = False
    round_robins: int = Field(1, ge=1, le=8)
    # Die Release-Layer werden nach diesen Haupt-Layern gespielt (1-basiert).
    # [2, 5, 7] = nach pp, mf, ff anschlagen, dann auf Signal loslassen.
    play_layers: list[int] = Field(default_factory=lambda: [2, 5, 7])
    hold_s: float = Field(1.5, ge=0.2, le=10, description="So lange halten, dann Signal zum Loslassen")


class ArticulationsCfg(_Base):
    pedOff: ArticulationCfg = Field(default_factory=lambda: ArticulationCfg(round_robins=3))
    pedOn: ArticulationCfg = Field(default_factory=lambda: ArticulationCfg(round_robins=2))
    release: ReleaseCfg = Field(default_factory=ReleaseCfg)


class SilenceCfg(_Base):
    auto_stop: bool = True
    # Stopp, wenn der Pegel (Referenzmics) für hold_s unter Rauschboden + margin_db fällt
    margin_db: float = 6.0
    absolute_floor_dbfs: float = -70.0  # untere Grenze, falls Raum sehr leise ist
    hold_s: float = 1.0
    onset_margin_db: float = 20.0  # Anschlag erkannt bei Rauschboden + onset_margin_db
    onset_timeout_s: float = 30.0
    tail_s: float = 0.5  # nach Stopp-Bedingung noch so lange weiter aufnehmen


class DurationsCfg(_Base):
    # Maximale Notenlänge (ab Anschlag) – Stützstellen, linear interpoliert über MIDI
    max_length_s: dict[str, float] = Field(default_factory=lambda: {"A0": 40.0, "C4": 25.0, "C6": 12.0, "C8": 6.0})
    # Optional pro Layer ein Faktor (leise Töne klingen schneller ins Rauschen)
    layer_length_factor: Optional[list[float]] = None
    pedal_length_factor: float = 1.3
    release_max_length_s: float = 6.0
    # Für die Restzeit-Schätzung
    handling_overhead_s: float = 5.0
    expected_fraction: float = 0.7  # Stille-Stopp greift typischerweise vor dem Maximum

    @field_validator("max_length_s")
    @classmethod
    def _anchors(cls, v: dict[str, float]) -> dict[str, float]:
        if not v:
            raise ValueError("durations.max_length_s braucht mindestens eine Stützstelle")
        for k, s in v.items():
            note_to_midi(k)
            if s <= 0:
                raise ValueError("Notenlängen müssen > 0 sein")
        return v


class OrderCfg(_Base):
    nesting: list[str] = Field(default_factory=lambda: ["note", "articulation", "layer", "rr"])
    note_direction: Literal["ascending", "descending"] = "ascending"
    layer_direction: Literal["ascending", "descending"] = "ascending"
    articulation_order: list[str] = Field(default_factory=lambda: ["pedOff", "pedOn", "release"])

    @model_validator(mode="after")
    def _check(self):
        if sorted(self.nesting) != sorted(ORDER_KEYS):
            raise ValueError(f"order.nesting muss genau {list(ORDER_KEYS)} in beliebiger Reihenfolge enthalten")
        if sorted(self.articulation_order) != sorted(ARTICULATIONS):
            raise ValueError(f"order.articulation_order muss {list(ARTICULATIONS)} enthalten")
        return self


class CalibrationCfg(_Base):
    anchor_notes: List[Union[str, int]] = Field(default_factory=lambda: ["A1", "C4", "C6"])
    takes_per_layer: int = Field(3, ge=1, le=10)
    metric: Literal["peak", "rms"] = "peak"
    rms_window_s: float = 0.2
    tolerance_db: float = 0.0  # Zielbereiche zusätzlich aufweiten


class SpeechCfg(_Base):
    enabled: bool = True
    # off | chime (nur leiser Ton) | minimal | normal | full – siehe config/example.yaml
    mode: Literal["off", "chime", "minimal", "normal", "full"] = "normal"
    voice: Optional[str] = "Petra"  # macOS-Stimme; Premium-Variante wird bevorzugt, falls installiert
    chime_when_silent: bool = True  # leiser Ton, wenn es nichts anzusagen gibt (nächster Take bereit)
    rate: int = Field(170, ge=90, le=360)  # Wörter pro Minute
    volume: float = Field(0.6, ge=0.0, le=1.0)
    speak_warnings: bool = False  # "zu laut" etc. auch sprechen (sonst nur Anzeige)


class UICfg(_Base):
    auto_advance: bool = True  # nach gutem Take automatisch zum nächsten
    auto_start: bool = False  # nächsten Take direkt scharf schalten (nur mit Fußschalter sinnvoll)
    review_s: float = 1.5


class MidiCfg(_Base):
    enabled: bool = False
    port: str = ""  # Teilstring des MIDI-Eingangs
    # Belegung: CC-Nummer oder Note -> Aktion
    next_cc: Optional[int] = 64
    repeat_cc: Optional[int] = 67
    next_note: Optional[int] = None
    repeat_note: Optional[int] = None


class Config(_Base):
    project: ProjectCfg = Field(default_factory=ProjectCfg)
    audio: AudioCfg = Field(default_factory=AudioCfg)
    notes: NotesCfg = Field(default_factory=NotesCfg)
    dynamics: DynamicsCfg = Field(default_factory=DynamicsCfg)
    articulations: ArticulationsCfg = Field(default_factory=ArticulationsCfg)
    durations: DurationsCfg = Field(default_factory=DurationsCfg)
    silence: SilenceCfg = Field(default_factory=SilenceCfg)
    order: OrderCfg = Field(default_factory=OrderCfg)
    calibration: CalibrationCfg = Field(default_factory=CalibrationCfg)
    speech: SpeechCfg = Field(default_factory=SpeechCfg)
    ui: UICfg = Field(default_factory=UICfg)
    midi: MidiCfg = Field(default_factory=MidiCfg)
    filename_template: str = "{project}_{note}_n{midi:03d}_v{layer:02d}_rr{rr}_{art}_{mic}"

    @model_validator(mode="after")
    def _check(self):
        n = self.dynamics.layers
        for art in ("pedOff", "pedOn"):
            a: ArticulationCfg = getattr(self.articulations, art)
            if a.layers is not None:
                bad = [x for x in a.layers if not 1 <= x <= n]
                if bad:
                    raise ValueError(f"articulations.{art}.layers außerhalb 1..{n}: {bad}")
        bad = [x for x in self.articulations.release.play_layers if not 1 <= x <= n]
        if bad:
            raise ValueError(f"articulations.release.play_layers außerhalb 1..{n}: {bad}")
        lf = self.durations.layer_length_factor
        if lf is not None and len(lf) != n:
            raise ValueError(f"durations.layer_length_factor braucht {n} Einträge")
        for field in ("project", "note", "midi", "layer", "rr", "art", "mic"):
            if "{" + field not in self.filename_template:
                raise ValueError(f"filename_template muss {{{field}}} enthalten (Eindeutigkeit)")
        return self

    def fingerprint(self) -> str:
        """Hash über die Felder, die Dateien/Plan-IDs beeinflussen."""
        relevant = {
            "project": self.project.name,
            "samplerate": self.audio.samplerate,
            "bit_depth": self.audio.bit_depth,
            "mics": self.audio.mics,
            "template": self.filename_template,
            "layers": self.dynamics.layers,
        }
        return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode()).hexdigest()[:16]


def load_config(path: str | Path) -> Config:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"YAML-Fehler in {path}: {e}") from e
    return Config.model_validate(data)


def dump_config(cfg: Config) -> str:
    return yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
