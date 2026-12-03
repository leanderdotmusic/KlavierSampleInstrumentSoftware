"""Sprachausgabe über macOS `say` (auf anderen Systemen stumm).

Für lange Sessions gibt es abgestufte Modi, damit die Stimme nicht nervt:

  off      – nichts
  chime    – nur ein leiser Ton, sobald der nächste Take bereit ist
  minimal  – nur neue Note ("Cis 3") bzw. Pedalwechsel
  normal   – zusätzlich die Dynamik, wenn der Layer wechselt ("mezzopiano")  [Standard]
  full     – alles, inklusive Runde ("2 von 3")

Gibt es nichts anzusagen (z. B. nächste Runde im selben Layer), kommt mit
chime_when_silent ein leiser Ton, damit man hört, dass es weitergeht.

Es wird nur VOR dem Scharfschalten gesprochen, nie während einer Aufnahme.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from .notes import DYNAMIC_SPOKEN, midi_to_spoken
from .plan import Slot

MODES = ("off", "chime", "minimal", "normal", "full")
ART_SPOKEN = {"pedOff": "ohne Pedal", "pedOn": "mit Pedal", "release": "Release", "calib": "Kalibrierung"}
CHIME_SOUNDS = ("/System/Library/Sounds/Tink.aiff", "/System/Library/Sounds/Pop.aiff")
_VOICE_LINE = re.compile(r"^(?P<name>.+?)\s{2,}(?P<lang>[a-z]{2}_[A-Z]{2})\s+#")


def list_voices() -> List[Tuple[str, str]]:
    """[(name, sprache)] aller installierten macOS-Stimmen."""
    exe = shutil.which("say")
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "-v", "?"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    voices = []
    for line in out.splitlines():
        m = _VOICE_LINE.match(line)
        if m:
            voices.append((m.group("name").strip(), m.group("lang")))
    return voices


def resolve_voice(wanted: Optional[str], installed: List[Tuple[str, str]]) -> Optional[str]:
    """Bevorzugt Premium-/Enhanced-Varianten; None, wenn die Stimme fehlt (-> Systemstimme)."""
    if not wanted or not installed:
        return wanted if not installed else None
    names = [n for n, _ in installed]
    for candidate in (f"{wanted} (Premium)", f"{wanted} (Enhanced)", f"{wanted} (Erweitert)", wanted):
        if candidate in names:
            return candidate
    return None


class Speaker:
    def __init__(self, enabled: bool = True, voice: Optional[str] = None, rate: int = 170, mode: str = "normal",
                 volume: float = 0.6, speak_warnings: bool = False, chime_when_silent: bool = True):
        self.exe = shutil.which("say")
        self.afplay = shutil.which("afplay")
        self.mode = mode if mode in MODES else "normal"
        self.chime_when_silent = chime_when_silent
        self.enabled = enabled and self.mode != "off" and (self.exe is not None or self.mode == "chime")
        self.voice = resolve_voice(voice, list_voices()) if self.exe else voice
        self.rate = rate
        self.volume = max(0.0, min(1.0, volume))
        self.speak_warnings = speak_warnings
        self._proc: Optional[subprocess.Popen] = None
        self.last_text = ""

    # --------------------------------------------------------------- Basis
    def say(self, text: str) -> None:
        """Sprechen (unabhängig vom Modus, solange nicht aus)."""
        self.last_text = text
        if not self.enabled or not text or self.exe is None or self.mode == "chime":
            return
        self.stop()
        cmd = [self.exe, "-r", str(self.rate)]
        if self.voice:
            cmd += ["-v", self.voice]
        cmd.append(f"[[volm {self.volume:.2f}]] {text}")
        self._spawn(cmd)

    def chime(self) -> None:
        self.last_text = "<chime>"
        if not self.enabled or self.afplay is None:
            return
        for snd in CHIME_SOUNDS:
            if Path(snd).exists():
                self.stop()
                self._spawn([self.afplay, "-v", f"{self.volume * 0.5:.2f}", snd])
                return

    def _spawn(self, cmd: list) -> None:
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

    # --------------------------------------------------------------- Ansagen
    def announce(self, slot: Slot, previous: Optional[Slot]) -> None:
        if not self.enabled:
            return
        if self.mode == "chime":
            self.chime()
            return
        text = announcement(slot, previous, self.mode)
        if text:
            self.say(text)
        elif self.chime_when_silent:
            self.chime()

    def alert(self, text: str) -> None:
        """Warnungen (zu laut, Fehler …) nur, wenn ausdrücklich gewünscht."""
        if self.speak_warnings:
            self.say(text)


def announcement(slot: Slot, previous: Optional[Slot], mode: str = "full") -> str:
    """Text der Ansage – nur das, was sich gegenüber dem vorigen Slot ändert."""
    if mode in ("off", "chime"):
        return ""
    dyn = DYNAMIC_SPOKEN.get(slot.dynamic, slot.dynamic)
    new_note = previous is None or previous.midi != slot.midi
    new_art = previous is None or previous.articulation != slot.articulation
    new_layer = previous is None or previous.play_layer != slot.play_layer
    parts = []
    if new_note:
        parts.append(midi_to_spoken(slot.midi))
    say_art = new_art or (new_note and mode != "minimal")
    if mode == "minimal" and new_note and slot.articulation == "pedOff":
        say_art = False  # "ohne Pedal" ist der Normalfall – bei neuer Note nicht extra ansagen
    if say_art:
        parts.append(ART_SPOKEN.get(slot.articulation, slot.articulation))
    if mode in ("normal", "full") and (new_layer or new_note or new_art):
        parts.append(dyn)
    if mode == "full" and slot.rr_total > 1:
        parts.append(f"{slot.rr} von {slot.rr_total}")
    return ", ".join(parts)
