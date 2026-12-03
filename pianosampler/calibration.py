"""Dynamik-Kalibrierung: aus Beispiel-Anschlägen Zielbereiche pro Layer ableiten.

Für jede Stütznote (z. B. A1, C4, C6) und jeden Layer werden ein paar Töne
gespielt. Pro (Stütznote, Layer) bildet der Median den Mittelwert. Die Grenzen
zwischen zwei Layern liegen in der Mitte zwischen ihren Mittelwerten (in dB).
Für Noten zwischen den Stütznoten werden die Mittelwerte linear über die
MIDI-Nummer interpoliert.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Optional

import numpy as np

from .manifest import atomic_write_json, now_iso
from .notes import midi_to_note, note_to_midi
from .plan import Slot, slot_id

IN, SOFT, LOUD = "in", "soft", "loud"


@dataclass
class Calibration:
    metric: str  # peak | rms
    layers: int
    anchors: list[int]
    # centers[anchor_midi][layer-1] = dBFS
    centers: dict[int, list[float]]
    tolerance_db: float = 0.0
    created: str = field(default_factory=now_iso)
    warnings: list[str] = field(default_factory=list)

    # -------------------------------------------------------- Ableitung
    @classmethod
    def from_measurements(cls, measurements: list[tuple[int, int, float]], layers: int, metric: str,
                          tolerance_db: float = 0.0) -> "Calibration":
        """measurements: (midi, layer, wert_db)."""
        by: dict[tuple[int, int], list[float]] = {}
        for midi, layer, v in measurements:
            by.setdefault((midi, layer), []).append(v)
        anchors = sorted({m for m, _ in by})
        if not anchors:
            raise ValueError("Keine Kalibrierdaten")
        centers: dict[int, list[float]] = {}
        warnings: list[str] = []
        for a in anchors:
            row = []
            for layer in range(1, layers + 1):
                vals = by.get((a, layer))
                if not vals:
                    raise ValueError(f"Kalibrierung unvollständig: {midi_to_note(a)} Layer {layer} fehlt")
                row.append(float(median(vals)))
            for i in range(1, layers):
                if row[i] <= row[i - 1]:
                    warnings.append(
                        f"{midi_to_note(a)}: Layer {i + 1} ({row[i]:.1f} dB) nicht lauter als Layer {i} "
                        f"({row[i - 1]:.1f} dB) – diese Layer bitte neu kalibrieren"
                    )
            centers[a] = row
        return cls(metric=metric, layers=layers, anchors=anchors, centers=centers, tolerance_db=tolerance_db,
                   warnings=warnings)

    def centers_for(self, midi: int) -> list[float]:
        xs = self.anchors
        return [float(np.interp(midi, xs, [self.centers[a][i] for a in xs])) for i in range(self.layers)]

    def range_for(self, midi: int, layer: int) -> tuple[float, float]:
        """Zielbereich (lo, hi) in dBFS für Layer (1-basiert) an dieser Note."""
        c = self.centers_for(midi)
        i = layer - 1
        if self.layers == 1:
            lo, hi = c[0] - 3.0, c[0] + 3.0
        else:
            below = (c[i] + c[i - 1]) / 2 if i > 0 else c[i] - (c[i + 1] - c[i]) / 2
            above = (c[i] + c[i + 1]) / 2 if i < self.layers - 1 else c[i] + (c[i] - c[i - 1]) / 2
            lo, hi = below, above
        lo, hi = min(lo, hi), max(lo, hi)
        return lo - self.tolerance_db, min(0.0, hi + self.tolerance_db)

    def evaluate(self, midi: int, layer: int, value_db: float) -> tuple[str, float, tuple[float, float]]:
        """-> (in|soft|loud, abweichung_db, (lo, hi))."""
        lo, hi = self.range_for(midi, layer)
        if value_db < lo:
            return SOFT, value_db - lo, (lo, hi)
        if value_db > hi:
            return LOUD, value_db - hi, (lo, hi)
        return IN, 0.0, (lo, hi)

    # -------------------------------------------------------- Persistenz
    def to_dict(self) -> dict:
        return {
            "metric": self.metric,
            "layers": self.layers,
            "anchors": self.anchors,
            "anchor_names": [midi_to_note(a) for a in self.anchors],
            "centers": {str(k): v for k, v in self.centers.items()},
            "tolerance_db": self.tolerance_db,
            "created": self.created,
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Calibration":
        return cls(
            metric=d["metric"],
            layers=d["layers"],
            anchors=[int(a) for a in d["anchors"]],
            centers={int(k): [float(x) for x in v] for k, v in d["centers"].items()},
            tolerance_db=d.get("tolerance_db", 0.0),
            created=d.get("created", now_iso()),
            warnings=d.get("warnings", []),
        )

    def save(self, path: Path) -> None:
        atomic_write_json(path, self.to_dict())

    @classmethod
    def load(cls, path: Path) -> Optional["Calibration"]:
        path = Path(path)
        if not path.exists():
            return None
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


def build_calibration_plan(anchor_notes: list, layers: int, names: list[str], takes_per_layer: int,
                           max_length_s: float = 3.0) -> list[Slot]:
    """Plan für den Kalibriermodus: pro Stütznote alle Layer, je n Anschläge."""
    slots = []
    for a in anchor_notes:
        midi = note_to_midi(a)
        for layer in range(1, layers + 1):
            for k in range(1, takes_per_layer + 1):
                slots.append(Slot(
                    id=slot_id("calib", midi, layer, k), midi=midi, note=midi_to_note(midi),
                    articulation="calib", layer=layer, layers_total=layers, dynamic=names[layer - 1],
                    play_layer=layer, vel_lo=0, vel_hi=0, rr=k, rr_total=takes_per_layer,
                    max_length_s=max_length_s,
                ))
    return slots
