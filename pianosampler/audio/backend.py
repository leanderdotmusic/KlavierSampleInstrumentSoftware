"""Audioquellen und AudioEngine.

- DryRunBackend: simuliert Klavier + Raum, ohne Hardware (Schritt 2)
- SoundDeviceBackend: echtes Interface über CoreAudio (Schritt 3, audio/sd_backend.py)

Ablauf: Backend-Callback -> Queue -> Worker-Thread -> Recorder.feed()
"""
from __future__ import annotations

import queue
import threading
import time
from abc import ABC, abstractmethod
from typing import Callable, Optional

import numpy as np

from ..notes import frequency
from .recorder import Recorder

BlockCallback = Callable[[np.ndarray], None]


class AudioBackend(ABC):
    samplerate: int
    n_channels: int
    blocksize: int
    name: str = "?"

    @abstractmethod
    def start(self, callback: BlockCallback) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @property
    def alive(self) -> bool:
        return True

    @property
    def is_simulated(self) -> bool:
        return False

    # Dry-Run-Hooks (echte Backends ignorieren sie)
    def simulate_play(self, midi: int, layer: int, layers: int, pedal: bool, hold_s: Optional[float]) -> None:
        pass

    def simulate_release(self) -> None:
        pass


class AudioEngine:
    """Entkoppelt den Echtzeit-Callback vom Recorder (Dateizugriffe)."""

    def __init__(self, backend: AudioBackend, recorder: Recorder, threaded: bool = True, max_queue: int = 2000):
        self.backend = backend
        self.recorder = recorder
        self.threaded = threaded
        self.q: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queue)
        self.overflows = 0
        self.last_block_time = time.monotonic()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.error: Optional[Exception] = None

    def _on_block(self, block: np.ndarray) -> None:
        self.last_block_time = time.monotonic()
        try:
            self.q.put_nowait(np.array(block, dtype=np.float32, copy=True))
        except queue.Full:
            self.overflows += 1

    def start(self) -> None:
        self._stop.clear()
        self.backend.start(self._on_block)
        if self.threaded:
            self._thread = threading.Thread(target=self._worker, name="recorder-worker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.backend.stop()
        finally:
            if self._thread:
                self._thread.join(timeout=2)

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                block = self.q.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self.recorder.feed(block)
            except Exception as e:  # nie den Worker sterben lassen
                self.error = e

    def process_pending(self) -> int:
        """Für den nicht-threaded Betrieb (Tests/Headless)."""
        n = 0
        while True:
            try:
                block = self.q.get_nowait()
            except queue.Empty:
                return n
            self.recorder.feed(block)
            n += 1

    def seconds_since_last_block(self) -> float:
        return time.monotonic() - self.last_block_time


# --------------------------------------------------------------------- Dry-Run
class _Voice:
    def __init__(self, sr: int, midi: int, amp: float, pedal: bool, start_frame: int, hold_s: Optional[float],
                 rng: np.random.Generator):
        self.sr = sr
        self.f0 = frequency(midi)
        self.amp = amp
        self.start = start_frame
        # tiefe Töne klingen länger; Pedal verlängert
        t60 = float(np.interp(midi, [21, 60, 108], [30.0, 14.0, 3.0])) * (1.4 if pedal else 1.0)
        self.decay = 6.9 / t60  # exp(-decay*t) -> -60 dB nach t60
        self.release_frame: Optional[int] = None
        self.release_after = int(hold_s * sr) if hold_s else None
        n_harm = max(1, min(12, int(8000 / self.f0)))
        self.harm = [(k, (0.6 ** (k - 1)) * rng.uniform(0.7, 1.0), rng.uniform(0, 2 * np.pi)) for k in range(1, n_harm + 1)]
        norm = sum(h[1] for h in self.harm)
        self.harm = [(k, a / norm, ph) for k, a, ph in self.harm]

    def render(self, frame0: int, n: int) -> np.ndarray:
        idx = np.arange(frame0, frame0 + n) - self.start
        out = np.zeros(n)
        mask = idx >= 0
        if not mask.any():
            return out
        t = idx[mask] / self.sr
        env = np.exp(-self.decay * t) * np.minimum(1.0, t / 0.002)
        if self.release_after is not None and self.release_frame is None:
            self.release_frame = self.start + self.release_after
        if self.release_frame is not None:
            rel_t = (idx[mask] + self.start - self.release_frame) / self.sr
            env = env * np.where(rel_t > 0, np.exp(-25 * np.clip(rel_t, 0, None)), 1.0)
        sig = np.zeros_like(t)
        for k, a, ph in self.harm:
            sig += a * np.sin(2 * np.pi * self.f0 * k * (1 + 0.0004 * k * k) * t + ph)
        out[mask] = self.amp * env * sig
        return out

    def finished(self, frame: int) -> bool:
        t = (frame - self.start) / self.sr
        if self.release_frame is not None and frame > self.release_frame + self.sr:
            return True
        return t > 6.9 / self.decay * 1.3


class DryRunBackend(AudioBackend):
    """Simuliert ein Klavier mit mehreren Mikrofonen und einen Spieler.

    Der simulierte Spieler trifft die gewünschte Dynamik nicht immer exakt
    (Streuung ±sigma dB), damit man die Kalibrier-Warnungen sieht.
    """

    name = "Dry-Run (simuliert)"

    def __init__(self, samplerate: int, n_channels: int, blocksize: int = 1024, speed: float = 1.0,
                 realtime: bool = True, seed: Optional[int] = None, noise_dbfs: float = -78.0,
                 spread_db: float = 1.5, reaction_s: tuple[float, float] = (0.4, 1.0)):
        self.samplerate = samplerate
        self.n_channels = n_channels
        self.blocksize = blocksize
        self.speed = speed
        self.realtime = realtime
        self.rng = np.random.default_rng(seed)
        self.noise_amp = 10 ** (noise_dbfs / 20)
        self.spread_db = spread_db
        self.reaction_s = reaction_s
        self.frame = 0
        self.voices: list[_Voice] = []
        self._cb: Optional[BlockCallback] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # Mikrofon-Positionen: nah laut + direkt, weiter weg leiser + verzögert
        self.mic_gain = [10 ** (-(i // 2) * 7 / 20) for i in range(n_channels)]
        self.mic_delay = [int((i // 2) * 0.012 * samplerate) for i in range(n_channels)]

    @property
    def is_simulated(self) -> bool:
        return True

    def start(self, callback: BlockCallback) -> None:
        self._cb = callback
        if self.realtime:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="dryrun-audio", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        dt = self.blocksize / self.samplerate / max(self.speed, 0.01)
        nxt = time.monotonic()
        while not self._stop.is_set():
            self.pump(1)
            nxt += dt
            delay = nxt - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.monotonic()

    def pump(self, n_blocks: int = 1) -> None:
        for _ in range(n_blocks):
            block = self._render_block()
            if self._cb:
                self._cb(block)

    def _render_block(self) -> np.ndarray:
        n = self.blocksize
        out = self.rng.normal(0, self.noise_amp, size=(n, self.n_channels)).astype(np.float32)
        with self._lock:
            voices = list(self.voices)
        for ch in range(self.n_channels):
            d = self.mic_delay[ch]
            mix = np.zeros(n)
            for v in voices:
                mix += v.render(self.frame - d, n)
            out[:, ch] += (mix * self.mic_gain[ch]).astype(np.float32)
        self.frame += n
        with self._lock:
            self.voices = [v for v in self.voices if not v.finished(self.frame - max(self.mic_delay))]
        return out

    # --- simulierter Spieler
    @staticmethod
    def nominal_peak_db(layer: int, layers: int, midi: int) -> float:
        """Ziel-Peak des simulierten Spielers: ppp ~ -42 dBFS ... fff ~ -6 dBFS."""
        frac = (layer - 1) / max(layers - 1, 1)
        return -42.0 + 36.0 * frac + (60 - midi) * 0.04

    def simulate_play(self, midi: int, layer: int, layers: int, pedal: bool, hold_s: Optional[float]) -> None:
        target = self.nominal_peak_db(layer, layers, midi) + self.rng.normal(0, self.spread_db)
        amp = 10 ** (target / 20)
        delay = int(self.rng.uniform(*self.reaction_s) * self.samplerate)
        with self._lock:
            # neuer Anschlag dämpft die vorherige Note (wie beim echten Spieler)
            for v in self.voices:
                if v.release_frame is None:
                    v.release_frame = self.frame + delay
            self.voices.append(_Voice(self.samplerate, midi, amp, pedal, self.frame + delay, hold_s, self.rng))

    def simulate_release(self) -> None:
        with self._lock:
            for v in self.voices:
                if v.release_frame is None:
                    v.release_frame = self.frame
