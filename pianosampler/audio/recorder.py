"""Aufnahmekern: Pre-Roll-Ringpuffer, Pegelanzeige, Anschlag-/Stille-Erkennung.

Der Recorder ist unabhängig von der Audioquelle: Er bekommt Blöcke
(frames x kanäle, float32) über feed(). Er läuft im Worker-Thread der
AudioEngine, nie im Echtzeit-Callback (Dateizugriffe würden dort Aussetzer
verursachen).
"""
from __future__ import annotations

import collections
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from .analysis import FLOOR_DB, peak_db, rms_db, to_db

IDLE, WAIT_ONSET, SUSTAIN, TAIL, DONE = "idle", "wait_onset", "sustain", "tail", "done"


@dataclass
class TakeSpec:
    partial_paths: list[Path]  # eine Datei pro Kanal (Reihenfolge = Kanäle)
    max_length_s: float = 30.0  # ab Anschlag
    min_length_s: float = 0.5  # vor Ablauf keine Stille-Erkennung
    auto_stop: bool = True
    onset_threshold_db: float = -55.0
    stop_threshold_db: float = -70.0
    silence_hold_s: float = 1.0
    tail_s: float = 0.5
    onset_timeout_s: float = 30.0
    cue_after_onset_s: Optional[float] = None  # Release: Signal zum Loslassen
    fixed_length_s: Optional[float] = None  # Raumton: feste Länge, ohne Anschlag
    rms_window_s: float = 0.2
    onset_rise_db: float = 9.0  # Anschlag = Pegelsprung (klingt der vorige Ton noch, zählt nur ein neuer Anschlag)
    subtype: str = "PCM_24"


@dataclass
class TakeResult:
    frames: int
    duration_s: float
    onset_s: Optional[float]  # Position des Anschlags in der Datei
    stop_reason: str  # silence | max_length | manual | fixed | no_onset
    peak_db: list[float]
    rms_db: list[float]  # Gesamt-RMS
    attack_rms_db: list[float]  # RMS im Fenster ab Anschlag
    clipped: list[bool]
    partial_paths: list[Path]
    cue_s: Optional[float] = None


@dataclass
class MeterState:
    peak_db: list[float]
    hold_db: list[float]
    clip: list[bool]


class RecorderError(Exception):
    pass


class Recorder:
    def __init__(self, samplerate: int, n_channels: int, ref_channels: list[int], preroll_s: float = 1.0,
                 clip_dbfs: float = -0.3):
        self.sr = samplerate
        self.nch = n_channels
        self.ref = ref_channels
        self.preroll_frames = int(preroll_s * samplerate)
        self.clip_lin = 10 ** (clip_dbfs / 20)
        self._ring: collections.deque[np.ndarray] = collections.deque()
        self._ring_frames = 0
        self._lock = threading.RLock()
        self._pending_preroll: list[np.ndarray] = []
        self.state = IDLE
        self.spec: Optional[TakeSpec] = None
        self._writers: list[sf.SoundFile] = []
        # Meter
        self._meter_peak = [FLOOR_DB] * n_channels
        self._meter_hold = [FLOOR_DB] * n_channels
        self._meter_hold_t = [0.0] * n_channels
        self._clip_until = [0.0] * n_channels
        # Callbacks (aus dem Worker-Thread aufgerufen)
        self.on_onset: Optional[Callable[[float], None]] = None
        self.on_cue: Optional[Callable[[], None]] = None
        self.on_done: Optional[Callable[[TakeResult], None]] = None
        self.on_error: Optional[Callable[[Exception], None]] = None

    # ------------------------------------------------------------------ Meter
    def meters(self) -> MeterState:
        now = time.monotonic()
        with self._lock:
            return MeterState(list(self._meter_peak), list(self._meter_hold),
                              [now < t for t in self._clip_until])

    def reset_clip(self) -> None:
        with self._lock:
            self._clip_until = [0.0] * self.nch

    def _update_meters(self, block: np.ndarray) -> None:
        now = time.monotonic()
        peaks = np.max(np.abs(block), axis=0) if block.size else np.zeros(self.nch)
        with self._lock:
            for i in range(self.nch):
                p = float(peaks[i])
                db = to_db(p)
                self._meter_peak[i] = db
                if db >= self._meter_hold[i] or now - self._meter_hold_t[i] > 1.5:
                    self._meter_hold[i] = db
                    self._meter_hold_t[i] = now
                if p >= self.clip_lin:
                    self._clip_until[i] = now + 3.0

    # ------------------------------------------------------------- Steuerung
    @property
    def busy(self) -> bool:
        return self.state in (WAIT_ONSET, SUSTAIN, TAIL)

    def arm(self, spec: TakeSpec) -> None:
        with self._lock:
            if self.busy:
                raise RecorderError("Recorder nimmt bereits auf")
            if len(spec.partial_paths) != self.nch:
                raise RecorderError("Anzahl Dateien != Kanäle")
            writers = []
            try:
                for p in spec.partial_paths:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    writers.append(sf.SoundFile(p, "w", samplerate=self.sr, channels=1, subtype=spec.subtype,
                                                format="WAV"))
            except Exception:
                for w in writers:
                    w.close()
                raise
            self._writers = writers
            self.spec = spec
            self._frames = 0
            self._onset_frame: Optional[int] = None
            self._cue_frame: Optional[int] = None
            self._silence_frames = 0
            self._tail_left = 0
            self._stop_reason = ""
            self._peak = np.zeros(self.nch)  # ab Anschlag
            self._peak_all = np.zeros(self.nch)
            self._hist: collections.deque[float] = collections.deque(maxlen=2)
            self._skip_detect = 1 if self._ring else 0  # erster Pre-Roll-Block dient nur als Vorgeschichte
            self._sumsq = np.zeros(self.nch)
            self._attack: list[np.ndarray] = []
            self._attack_frames = 0
            self._clipped = np.zeros(self.nch, dtype=bool)
            # Pre-Roll wird beim nächsten feed() im Worker-Thread geschrieben
            self._pending_preroll = list(self._ring)
            self.state = WAIT_ONSET if spec.fixed_length_s is None else SUSTAIN
            if spec.fixed_length_s is not None:
                self._onset_frame = 0

    def request_stop(self) -> None:
        """Manuelles Ende: noch tail_s aufnehmen, dann fertig."""
        with self._lock:
            if self.state in (WAIT_ONSET, SUSTAIN):
                self._stop_reason = "manual" if self._onset_frame is not None else "no_onset"
                self._tail_left = int(self.spec.tail_s * self.sr)
                self.state = TAIL

    def abort(self) -> list[Path]:
        """Take sofort abbrechen; gibt die (unvollständigen) Teil-Dateien zurück."""
        with self._lock:
            paths = list(self.spec.partial_paths) if self.spec else []
            self._close_writers()
            self._pending_preroll = []
            self.state = IDLE
            self.spec = None
        return paths

    # ----------------------------------------------------------- Verarbeitung
    def feed(self, block: np.ndarray) -> None:
        if block.ndim != 2 or block.shape[1] != self.nch:
            raise RecorderError(f"Block hat Form {block.shape}, erwartet (n, {self.nch})")
        self._update_meters(block)
        with self._lock:
            if self._pending_preroll:
                pre, self._pending_preroll = self._pending_preroll, []
                for b in pre:
                    if self.busy:
                        self._process_take_block(b)
            # Ringpuffer für Pre-Roll
            self._ring.append(block)
            self._ring_frames += len(block)
            while self._ring and self._ring_frames - len(self._ring[0]) >= self.preroll_frames:
                self._ring_frames -= len(self._ring.popleft())
            if self.busy:
                self._process_take_block(block)

    def _process_take_block(self, block: np.ndarray) -> None:
        spec = self.spec
        if spec is None:
            return
        try:
            for i, w in enumerate(self._writers):
                w.write(block[:, i])
        except Exception as e:  # z. B. Festplatte voll
            self._fail(e)
            return
        n = len(block)
        start = self._frames
        self._frames += n
        absb = np.abs(block)
        bpeak = absb.max(axis=0)
        self._peak_all = np.maximum(self._peak_all, bpeak)
        self._clipped |= bpeak >= self.clip_lin
        self._sumsq += np.sum(np.square(block, dtype=np.float64), axis=0)
        ref = block[:, self.ref]
        ref_rms = rms_db(ref)
        ref_peak = peak_db(ref)
        sr = self.sr

        if self.state == WAIT_ONSET:
            env = max(self._hist) if self._hist else -200.0
            thr = spec.onset_threshold_db
            if self._skip_detect > 0:
                self._skip_detect -= 1
            elif ref_peak >= thr and (env < thr - 3.0 or ref_peak >= env + spec.onset_rise_db):
                lin = np.max(np.abs(ref), axis=1)
                level = max(10 ** (thr / 20), 10 ** ((env + spec.onset_rise_db / 2) / 20))
                hits = np.nonzero(lin >= level)[0]
                idx = int(hits[0]) if len(hits) else 0
                self._onset_frame = start + idx
                self.state = SUSTAIN
                if self.on_onset:
                    self.on_onset(self._onset_frame / sr)
            elif self._frames > spec.onset_timeout_s * sr + self.preroll_frames:
                self._stop_reason = "no_onset"
                self._tail_left = 0
                self.state = TAIL
            self._hist.append(ref_peak)

        if self._onset_frame is not None:
            from_idx = max(0, self._onset_frame - start)
            if from_idx < n:
                self._peak = np.maximum(self._peak, absb[from_idx:].max(axis=0))

        if self._onset_frame is not None and self._attack_frames < spec.rms_window_s * sr:
            from_idx = max(0, self._onset_frame - start)
            seg = block[from_idx:]
            if len(seg):
                self._attack.append(seg)
                self._attack_frames += len(seg)

        if self.state == SUSTAIN:
            since_onset = (self._frames - self._onset_frame) / sr
            if spec.fixed_length_s is not None:
                if self._frames >= spec.fixed_length_s * sr:
                    self._stop_reason = "fixed"
                    self._finish()
                return
            if spec.cue_after_onset_s is not None and self._cue_frame is None and since_onset >= spec.cue_after_onset_s:
                self._cue_frame = self._frames
                if self.on_cue:
                    self.on_cue()
            if since_onset >= spec.max_length_s:
                self._stop_reason = "max_length"
                self._tail_left = int(spec.tail_s * sr)
                self.state = TAIL
            elif spec.auto_stop and since_onset >= spec.min_length_s:
                if ref_rms < spec.stop_threshold_db:
                    self._silence_frames += n
                    if self._silence_frames >= spec.silence_hold_s * sr:
                        self._stop_reason = "silence"
                        self._tail_left = int(spec.tail_s * sr)
                        self.state = TAIL
                else:
                    self._silence_frames = 0
            return

        if self.state == TAIL:
            self._tail_left -= n
            if self._tail_left <= 0:
                self._finish()

    def _fail(self, e: Exception) -> None:
        self._close_writers()
        self.state = IDLE
        self.spec = None
        if self.on_error:
            self.on_error(e)

    def _close_writers(self) -> None:
        for w in self._writers:
            try:
                w.close()
            except Exception:
                pass
        self._writers = []

    def _finish(self) -> None:
        spec = self.spec
        self._close_writers()
        sr = self.sr
        frames = self._frames
        attack = np.concatenate(self._attack)[: int(spec.rms_window_s * sr)] if self._attack else np.zeros((0, self.nch))
        result = TakeResult(
            frames=frames,
            duration_s=frames / sr,
            onset_s=None if self._onset_frame is None or spec.fixed_length_s is not None else self._onset_frame / sr,
            stop_reason=self._stop_reason or "manual",
            peak_db=[to_db(float(p)) for p in self._peak],
            rms_db=[to_db(float(np.sqrt(s / max(frames, 1)))) for s in self._sumsq],
            attack_rms_db=[rms_db(attack[:, i]) for i in range(self.nch)],
            clipped=[bool(c) for c in self._clipped],
            partial_paths=list(spec.partial_paths),
            cue_s=None if self._cue_frame is None else self._cue_frame / sr,
        )
        self.state = DONE
        self.spec = None
        if self.on_done:
            self.on_done(result)
        if self.state == DONE:
            self.state = IDLE
