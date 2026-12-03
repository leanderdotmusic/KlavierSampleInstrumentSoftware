"""Sprachausgabe über macOS `say` (auf anderen Systemen stumm)."""
from __future__ import annotations

import shutil
import subprocess
from typing import Optional

from .notes import DYNAMIC_SPOKEN, midi_to_spoken
from .plan import Slot

ART_SPOKEN = {"pedOff": "ohne Pedal", "pedOn": "mit Pedal", "release": "Release", "calib": "Kalibrierung"}


class Speaker:
    def __init__(self, enabled: bool = True, voice: Optional[str] = None, rate: int = 190):
        self.exe = shutil.which("say")
        self.enabled = enabled and self.exe is not None
        self.voice = voice
        self.rate = rate
        self._proc: Optional[subprocess.Popen] = None
        self.last_text = ""

    def say(self, text: str) -> None:
        self.last_text = text
        if not self.enabled:
            return
        self.stop()
        cmd = [self.exe, "-r", str(self.rate)]
        if self.voice:
            cmd += ["-v", self.voice]
        cmd.append(text)
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.enabled = False

    @property
    def busy(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        if self.busy:
            self._proc.terminate()
        self._proc = None


def announcement(slot: Slot, previous: Optional[Slot]) -> str:
    """Volle Ansage bei neuer Note/Artikulation, sonst nur Dynamik + Runde."""
    dyn = DYNAMIC_SPOKEN.get(slot.dynamic, slot.dynamic)
    rr = f"{slot.rr} von {slot.rr_total}" if slot.rr_total > 1 else ""
    if previous is None or previous.midi != slot.midi or previous.articulation != slot.articulation:
        parts = [midi_to_spoken(slot.midi), dyn, ART_SPOKEN.get(slot.articulation, slot.articulation), rr]
    elif previous.play_layer != slot.play_layer:
        parts = [dyn, rr]
    else:
        parts = [rr or dyn]
    return ", ".join(p for p in parts if p)
