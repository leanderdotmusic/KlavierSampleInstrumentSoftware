"""Erzeugung des Aufnahmeplans aus der Konfiguration (reine Funktionen)."""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from .config import Config
from .notes import (
    midi_to_note,
    note_grid,
    note_to_midi,
    parse_step,
    velocity_ranges,
)

ART_LABEL = {"pedOff": "ohne Pedal", "pedOn": "MIT PEDAL", "release": "RELEASE"}


@dataclass(frozen=True)
class Slot:
    """Eine geplante Aufnahme (ein "Take-Platz" im Plan)."""

    id: str
    midi: int
    note: str
    articulation: str  # pedOff | pedOn | release
    layer: int  # 1-basiert, innerhalb der Artikulation
    layers_total: int
    dynamic: str  # Dynamikbezeichnung, die gespielt werden soll
    play_layer: int  # Haupt-Dynamiklayer, der gespielt wird (für Kalibrier-Ziel)
    vel_lo: int
    vel_hi: int
    rr: int
    rr_total: int
    max_length_s: float
    hold_s: float = 0.0  # nur release: so lange halten, dann loslassen

    @property
    def pedal(self) -> bool:
        return self.articulation == "pedOn"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["pedal"] = self.pedal
        return d


def slot_id(articulation: str, midi: int, layer: int, rr: int) -> str:
    return f"{articulation}_n{midi:03d}_v{layer:02d}_rr{rr}"


def sampled_notes(cfg: Config) -> list[int]:
    n = cfg.notes
    if n.explicit is not None:
        return sorted({note_to_midi(x) for x in n.explicit})
    return note_grid(note_to_midi(n.start), note_to_midi(n.end), parse_step(n.step), n.include_end)


def max_length_for(cfg: Config, midi: int) -> float:
    anchors = sorted((note_to_midi(k), v) for k, v in cfg.durations.max_length_s.items())
    xs = [a[0] for a in anchors]
    ys = [a[1] for a in anchors]
    return float(np.interp(midi, xs, ys))  # außerhalb: Randwerte


def build_plan(cfg: Config) -> list[Slot]:
    notes = sampled_notes(cfg)
    n_layers = cfg.dynamics.layers
    names = cfg.dynamics.names
    vranges = velocity_ranges(n_layers)
    lf = cfg.durations.layer_length_factor or [1.0] * n_layers
    arts = cfg.articulations

    slots: list[Slot] = []
    for midi in notes:
        base_len = max_length_for(cfg, midi)
        for art in ("pedOff", "pedOn"):
            a = getattr(arts, art)
            if not a.enabled:
                continue
            layers = sorted(set(a.layers)) if a.layers else list(range(1, n_layers + 1))
            factor = cfg.durations.pedal_length_factor if art == "pedOn" else 1.0
            for layer in layers:
                lo, hi = vranges[layer - 1]
                for rr in range(1, a.round_robins + 1):
                    slots.append(
                        Slot(
                            id=slot_id(art, midi, layer, rr),
                            midi=midi,
                            note=midi_to_note(midi),
                            articulation=art,
                            layer=layer,
                            layers_total=n_layers,
                            dynamic=names[layer - 1],
                            play_layer=layer,
                            vel_lo=lo,
                            vel_hi=hi,
                            rr=rr,
                            rr_total=a.round_robins,
                            max_length_s=round(base_len * lf[layer - 1] * factor, 2),
                        )
                    )
        rel = arts.release
        if rel.enabled:
            r_ranges = velocity_ranges(len(rel.play_layers))
            for i, play_layer in enumerate(rel.play_layers, start=1):
                lo, hi = r_ranges[i - 1]
                for rr in range(1, rel.round_robins + 1):
                    slots.append(
                        Slot(
                            id=slot_id("release", midi, i, rr),
                            midi=midi,
                            note=midi_to_note(midi),
                            articulation="release",
                            layer=i,
                            layers_total=len(rel.play_layers),
                            dynamic=names[play_layer - 1],
                            play_layer=play_layer,
                            vel_lo=lo,
                            vel_hi=hi,
                            rr=rr,
                            rr_total=rel.round_robins,
                            max_length_s=round(rel.hold_s + cfg.durations.release_max_length_s, 2),
                            hold_s=rel.hold_s,
                        )
                    )

    o = cfg.order
    note_sign = 1 if o.note_direction == "ascending" else -1
    layer_sign = 1 if o.layer_direction == "ascending" else -1
    art_idx = {a: i for i, a in enumerate(o.articulation_order)}

    def key(s: Slot):
        parts = {
            "note": note_sign * s.midi,
            "articulation": art_idx[s.articulation],
            "layer": layer_sign * s.play_layer,
            "rr": s.rr,
        }
        return tuple(parts[k] for k in o.nesting)

    slots.sort(key=key)
    ids = [s.id for s in slots]
    assert len(ids) == len(set(ids)), "Plan-IDs nicht eindeutig"
    return slots


def estimate_slot_seconds(cfg: Config, slot: Slot) -> float:
    d = cfg.durations
    return cfg.audio.preroll_s + slot.max_length_s * d.expected_fraction + d.handling_overhead_s


def estimate_total_seconds(cfg: Config, slots: list[Slot]) -> float:
    return sum(estimate_slot_seconds(cfg, s) for s in slots)


def format_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min {s:02d} s"
    return f"{s} s"


def plan_summary(cfg: Config, slots: list[Slot]) -> str:
    notes = sampled_notes(cfg)
    by_art: dict[str, int] = {}
    for s in slots:
        by_art[s.articulation] = by_art.get(s.articulation, 0) + 1
    total = estimate_total_seconds(cfg, slots)
    n_files = len(slots) * len(cfg.audio.mics)
    # 24 Bit mono: 3 Byte/Sample
    bytes_per_s = cfg.audio.samplerate * (cfg.audio.bit_depth // 8) * len(cfg.audio.mics)
    rec_seconds = sum(cfg.audio.preroll_s + s.max_length_s * cfg.durations.expected_fraction for s in slots)
    lines = [
        f"Projekt:        {cfg.project.name}  ->  {cfg.project.session_dir}",
        f"Noten:          {len(notes)}  ({midi_to_note(notes[0])} .. {midi_to_note(notes[-1])})",
        f"                {' '.join(midi_to_note(n) for n in notes)}",
        f"Dynamik:        {cfg.dynamics.layers} Layer: {' '.join(cfg.dynamics.names)}",
        "Takes:          " + ", ".join(f"{ART_LABEL[a]}: {c}" for a, c in by_art.items()) + f"  = {len(slots)} gesamt",
        f"Mikrofone:      {', '.join(cfg.audio.mics)}  -> {n_files} WAV-Dateien",
        f"Speicher (ca.): {rec_seconds * bytes_per_s / 1e9:.1f} GB",
        f"Zeit (Schätzung): {format_duration(total)}  (inkl. {cfg.durations.handling_overhead_s:.0f} s Handling/Take)",
        f"Reihenfolge:    {' > '.join(cfg.order.nesting)}",
    ]
    return "\n".join(lines)
