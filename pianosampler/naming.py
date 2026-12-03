"""Dateinamen und Ordnerstruktur einer Session.

<output_dir>/<project>/
    session_config.yaml        eingefrorene Konfiguration der Session
    manifest.json              Takes + Status (atomar geschrieben)
    manifest.json.bak          vorige Version
    calibration.json           Kalibrierergebnis
    noise/                     Raumton-Messungen
    calibration/<mic>/         Kalibrier-Takes
    raw/<mic>/<art>/           gültige Takes (Mono-WAV pro Mic)
    rejected/<mic>/<art>/      verworfene/schlechte Takes (nie gelöscht)
    rejected/incomplete/       Teil-Dateien abgebrochener Takes
    sd_log/                    Zeitstempel-Protokoll im SD-Modus
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .notes import midi_to_file_note
from .plan import Slot

PARTIAL_SUFFIX = ".partial.wav"


def take_stem(cfg: Config, slot: Slot, mic: str) -> str:
    return cfg.filename_template.format(
        project=cfg.project.name,
        note=midi_to_file_note(slot.midi),
        midi=slot.midi,
        layer=slot.layer,
        layers=slot.layers_total,
        rr=slot.rr,
        art=slot.articulation,
        mic=mic,
        dynamic=slot.dynamic,
    )


@dataclass(frozen=True)
class SessionPaths:
    root: Path

    @classmethod
    def for_config(cls, cfg: Config) -> "SessionPaths":
        return cls(cfg.project.session_dir)

    @property
    def manifest(self) -> Path:
        return self.root / "manifest.json"

    @property
    def config_snapshot(self) -> Path:
        return self.root / "session_config.yaml"

    @property
    def calibration_file(self) -> Path:
        return self.root / "calibration.json"

    @property
    def noise_dir(self) -> Path:
        return self.root / "noise"

    @property
    def calibration_dir(self) -> Path:
        return self.root / "calibration"

    @property
    def incomplete_dir(self) -> Path:
        return self.root / "rejected" / "incomplete"

    @property
    def sd_log_dir(self) -> Path:
        return self.root / "sd_log"

    def take_file(self, cfg: Config, slot: Slot, mic: str) -> Path:
        return self.root / "raw" / mic / slot.articulation / f"{take_stem(cfg, slot, mic)}.wav"

    def rejected_file(self, take_file: Path, attempt_id: str) -> Path:
        """raw/<mic>/<art>/X.wav -> rejected/<mic>/<art>/X__<attempt>.wav"""
        rel = take_file.relative_to(self.root / "raw")
        return self.root / "rejected" / rel.parent / f"{take_file.stem}__{attempt_id}.wav"

    def calibration_take_file(self, cfg: Config, midi: int, layer: int, idx: int, mic: str, attempt_id: str) -> Path:
        name = f"{cfg.project.name}_calib_{midi_to_file_note(midi)}_n{midi:03d}_v{layer:02d}_{idx}_{attempt_id}_{mic}.wav"
        return self.calibration_dir / mic / name

    def rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    def abs(self, rel: str) -> Path:
        return self.root / rel

    @staticmethod
    def partial(p: Path) -> Path:
        return p.with_name(p.stem + PARTIAL_SUFFIX)
