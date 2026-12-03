"""Automatischer Durchlauf ohne UI (Dry-Run, schneller als Echtzeit).

Wird von Tests und `pianosampler record --dry-run --auto` benutzt.
"""
from __future__ import annotations

from typing import Callable, Optional

from ..audio.backend import DryRunBackend
from ..config import Config
from ..speech import Speaker
from .session import (DONE, ERROR, READY, REVIEW, SETUP, Conductor)


def make_dry_backend(cfg: Config, seed: Optional[int] = 1, realtime: bool = False, speed: float = 1.0,
                     spread_db: float = 1.5) -> DryRunBackend:
    return DryRunBackend(cfg.audio.samplerate, len(cfg.audio.mics), cfg.audio.blocksize, speed=speed,
                         realtime=realtime, seed=seed, spread_db=spread_db, reaction_s=(0.35, 0.6))


def run_until(c: Conductor, pred: Callable[[], bool], max_blocks: int = 2_000_000) -> None:
    backend = c.backend
    for _ in range(max_blocks):
        c.poll()
        if pred():
            return
        backend.pump(1)
    raise RuntimeError("run_until: Zeitlimit")


def run_headless(cfg: Config, *, max_takes: Optional[int] = None, measure_noise: bool = True,
                 calibrate: bool = True, seed: int = 1, on_take: Optional[Callable[[Conductor], None]] = None,
                 conductor: Optional[Conductor] = None) -> Conductor:
    c = conductor or Conductor(cfg, make_dry_backend(cfg, seed=seed), threaded=False,
                               speaker=Speaker(enabled=False))
    c.start()
    run_until(c, lambda: True)
    c.backend.pump(int(cfg.audio.preroll_s * cfg.audio.samplerate / cfg.audio.blocksize) + 2)
    if measure_noise and not c.manifest.data["noise_floor_dbfs"]:
        c.measure_noise(2.0)
        run_until(c, lambda: c.phase in (READY, ERROR))
    if calibrate and c.calibration is None:
        c.start_calibration()
        while c.mode == "calibration":
            c.primary()
            run_until(c, lambda: c.phase in (REVIEW, ERROR, READY) or c.mode != "calibration")
            if c.phase == REVIEW:
                c.accept()
            if c.phase == ERROR:
                raise RuntimeError(c.warning)
    n = 0
    while c.phase != DONE and (max_takes is None or n < max_takes):
        if c.phase in (SETUP, READY):
            c.primary()
        run_until(c, lambda: c.phase in (REVIEW, DONE, ERROR, READY))
        if c.phase == ERROR:
            raise RuntimeError(c.warning)
        if c.phase == REVIEW:
            n += 1
            if on_take:
                on_take(c)
            if c.phase == REVIEW:
                c.accept()
    return c
